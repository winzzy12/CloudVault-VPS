#!/usr/bin/env python3
"""
CloudVault — self-hosted cloud storage over Tailscale.
Pure stdlib (no pip deps). Upload, download, browse, edit text files.

Run:  /usr/bin/python3 /opt/cloudvault/server.py
"""
import hashlib
import hmac
import json
import mimetypes
import os
import secrets
import shutil
import socket
import sys
import time
import urllib.parse
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(os.environ.get("CV_BASE") or Path(__file__).resolve().parent)
STATIC = BASE / "static"
CONFIG_PATH = BASE / "config.json"
PSEUDO_FS = {"/proc", "/sys", "/dev", "/run"}  # never walk these

TEXT_EXT = {
    ".txt", ".md", ".markdown", ".log", ".csv", ".tsv", ".json", ".yaml", ".yml",
    ".toml", ".ini", ".cfg", ".conf", ".env", ".sh", ".bash", ".py", ".js", ".ts",
    ".tsx", ".jsx", ".html", ".htm", ".css", ".scss", ".sql", ".xml", ".svg", ".go",
    ".rs", ".java", ".c", ".h", ".cpp", ".rb", ".php", ".lua", ".dockerfile", ".gitignore",
}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".avif"}

MAX_EDIT_BYTES = 2 * 1024 * 1024  # 2 MB inline editor ceiling


# ---------------------------------------------------------------- config ----
def load_config():
    if CONFIG_PATH.exists():
        return json.loads(CONFIG_PATH.read_text())
    pw = os.environ.get("CV_PASSWORD") or secrets.token_urlsafe(12)
    salt = secrets.token_hex(16)
    cfg = {
        "bind": os.environ.get("CV_BIND", "100.118.94.117"),
        "port": int(os.environ.get("CV_PORT", "8090")),
        "salt": salt,
        "pw_hash": hashlib.sha256((salt + pw).encode()).hexdigest(),
        "session_secret": secrets.token_hex(32),
        "root": os.environ.get("CV_ROOT", "/"),
        "created": int(time.time()),
    }
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2))
    os.chmod(CONFIG_PATH, 0o600)
    (BASE / "PASSWORD.txt").write_text(pw + "\n")
    os.chmod(BASE / "PASSWORD.txt", 0o600)
    return cfg


CFG = load_config()
HOSTNAME = CFG.get("name") or os.environ.get("CV_HOSTNAME") or socket.gethostname()
APP_NAME = f"CloudVault-{HOSTNAME}"
ROOT = Path(os.environ.get("CV_ROOT") or CFG.get("root") or "/").resolve()
if str(ROOT) != "/":
    ROOT.mkdir(parents=True, exist_ok=True)

SESSION_TOKEN = hmac.new(CFG["session_secret"].encode(), b"cv-sid-v1", hashlib.sha256).hexdigest()


def save_password(new_pw: str):
    """Rotate salt + session secret, persist hash, rewrite PASSWORD.txt."""
    global SESSION_TOKEN
    CFG["salt"] = secrets.token_hex(16)
    CFG["pw_hash"] = hashlib.sha256((CFG["salt"] + new_pw).encode()).hexdigest()
    CFG["session_secret"] = secrets.token_hex(32)
    CONFIG_PATH.write_text(json.dumps(CFG, indent=2))
    os.chmod(CONFIG_PATH, 0o600)
    pwfile = BASE / "PASSWORD.txt"
    pwfile.write_text(new_pw + "\n")
    os.chmod(pwfile, 0o600)
    SESSION_TOKEN = hmac.new(CFG["session_secret"].encode(), b"cv-sid-v1", hashlib.sha256).hexdigest()


def verify_password(pw: str) -> bool:
    h = hashlib.sha256((CFG["salt"] + pw).encode()).hexdigest()
    return hmac.compare_digest(h, CFG["pw_hash"])


# ------------------------------------------------------------------ paths ----
def clean_rel(rel: str) -> str:
    rel = urllib.parse.unquote(rel or "")
    rel = rel.replace("\\", "/").strip()
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("invalid path")
    return "/".join(parts)


def resolve(rel: str) -> Path:
    rel = clean_rel(rel)
    p = (ROOT / rel).resolve() if rel else ROOT
    if p != ROOT and ROOT not in p.parents:
        raise ValueError("path escapes storage root")
    return p


def rel_of(p: Path) -> str:
    return p.resolve().relative_to(ROOT).as_posix() if p.resolve() != ROOT else ""


def safe_name(name: str) -> str:
    name = urllib.parse.unquote(name or "").replace("\\", "/").split("/")[-1].strip()
    if not name or name in (".", "..") or "\x00" in name:
        raise ValueError("invalid name")
    if len(name.encode()) > 240:
        raise ValueError("name too long")
    return name


def kind_of(p: Path) -> str:
    if p.is_dir():
        return "dir"
    ext = p.suffix.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in TEXT_EXT:
        return "text"
    return "file"


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0


def dir_usage(p: Path) -> int:
    total = 0
    for dirpath, dirs, files in os.walk(p):
        if str(p) == "/":
            dirs[:] = [d for d in dirs if os.path.join(dirpath, d) not in PSEUDO_FS]
        for f in files:
            try:
                total += os.path.getsize(os.path.join(dirpath, f))
            except OSError:
                pass
    return total


# ---------------------------------------------------------------- handler ----
class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "CloudVault/1.0"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s %s\n" % (
            time.strftime("%Y-%m-%d %H:%M:%S"), self.address_string(), fmt % args))

    # ---- low level helpers
    def _send(self, code: int, body: bytes = b"", ctype: str = "application/json",
              extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD" and body:
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass
        self.close_connection = True

    def json(self, obj, code=200):
        self._send(code, json.dumps(obj).encode(), "application/json")

    def err(self, code, msg):
        self.json({"ok": False, "error": msg}, code)

    def read_json(self) -> dict:
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0:
            return {}
        if n > 8 * 1024 * 1024:
            raise ValueError("json body too large")
        raw = self.rfile.read(n)
        return json.loads(raw.decode("utf-8") or "{}")

    def q(self, key: str, default: str = "") -> str:
        qs = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        return (qs.get(key) or [default])[0]

    def authed(self) -> bool:
        c = SimpleCookie()
        try:
            c.load(self.headers.get("Cookie", ""))
        except Exception:
            return False
        m = c.get("cv_sid")
        return bool(m) and hmac.compare_digest(m.value, SESSION_TOKEN)

    # ---- routing
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path in ("/", "/index.html"):
                return self.serve_index()
            if path == "/api/login":
                return self.json({"ok": True, "authed": self.authed()})
            if not path.startswith("/api/"):
                return self.serve_static(path)
            if not self.authed():
                return self.err(401, "login required")
            if path == "/api/list":
                return self.api_list()
            if path == "/api/download":
                return self.api_download(inline=False)
            if path == "/api/raw":
                return self.api_download(inline=True)
            if path == "/api/text":
                return self.api_text()
            if path == "/api/stats":
                return self.api_stats()
            if path == "/api/search":
                return self.api_search()
            return self.err(404, "not found")
        except ValueError as e:
            self.err(400, str(e))
        except FileNotFoundError:
            self.err(404, "not found")
        except IsADirectoryError:
            self.err(400, "is a directory")
        except Exception as e:  # noqa: BLE001
            sys.stderr.write(f"ERR GET {path}: {e!r}\n")
            self.err(500, "server error")

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/login":
                return self.api_login()
            if path == "/api/logout":
                return self._send(200, b'{"ok":true}', extra={
                    "Set-Cookie": "cv_sid=; Path=/; Max-Age=0; SameSite=Strict"})
            if not self.authed():
                return self.err(401, "login required")
            if path == "/api/changepw":
                return self.api_changepw()
            if path == "/api/upload":
                return self.api_upload()
            if path == "/api/save":
                return self.api_save()
            if path == "/api/mkdir":
                return self.api_mkdir()
            if path == "/api/newfile":
                return self.api_newfile()
            if path == "/api/rename":
                return self.api_rename()
            if path == "/api/delete":
                return self.api_delete()
            return self.err(404, "not found")
        except ValueError as e:
            self.err(400, str(e))
        except FileExistsError as e:
            self.err(409, str(e))
        except FileNotFoundError:
            self.err(404, "not found")
        except Exception as e:  # noqa: BLE001
            sys.stderr.write(f"ERR POST {path}: {e!r}\n")
            self.err(500, "server error")

    # ---- static
    def serve_index(self):
        f = STATIC / "index.html"
        data = f.read_bytes() if f.exists() else b"<h1>CloudVault</h1>"
        data = data.replace(b"{{CV_NAME}}", APP_NAME.encode("utf-8"))
        self._send(200, data, "text/html; charset=utf-8")

    def serve_static(self, path: str):
        rel = path.lstrip("/")
        if rel.startswith("static/"):
            rel = rel[len("static/"):]
        p = (STATIC / rel).resolve()
        if not (p == STATIC or STATIC in p.parents) or not p.is_file():
            return self.err(404, "not found")
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        self._send(200, p.read_bytes(), ctype)

    # ---- auth
    def api_login(self):
        body = self.read_json()
        pw = str(body.get("password", ""))
        if not verify_password(pw):
            time.sleep(0.6)
            return self.err(401, "wrong password")
        self._send(200, b'{"ok":true}', extra={
            "Set-Cookie": f"cv_sid={SESSION_TOKEN}; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000"})

    def api_changepw(self):
        body = self.read_json()
        cur = str(body.get("current", ""))
        new = str(body.get("new", ""))
        if not verify_password(cur):
            time.sleep(0.5)
            return self.err(403, "current password is wrong")
        if len(new) < 6:
            return self.err(400, "new password must be at least 6 characters")
        if len(new) > 200:
            return self.err(400, "new password too long")
        if new == cur:
            return self.err(400, "new password must be different")
        save_password(new)
        self._send(200, b'{"ok":true,"relogin":false}', extra={
            "Set-Cookie": f"cv_sid={SESSION_TOKEN}; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000"})

    # ---- listing
    def api_list(self):
        rel = self.q("path")
        d = resolve(rel)
        if not d.exists():
            raise FileNotFoundError("dir not found")
        if not d.is_dir():
            raise ValueError("not a directory")
        items = []
        for entry in d.iterdir():
            if str(ROOT) == "/" and str(entry) in PSEUDO_FS:
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            items.append({
                "name": entry.name,
                "path": (rel_of(entry) if entry != ROOT else ""),
                "dir": entry.is_dir(),
                "kind": kind_of(entry),
                "size": 0 if entry.is_dir() else st.st_size,
                "mtime": int(st.st_mtime),
                "ext": entry.suffix.lower().lstrip("."),
            })
        items.sort(key=lambda x: (not x["dir"], x["name"].lower()))
        parent = ""
        crel = rel_of(d)
        if crel:
            parent = crel.rsplit("/", 1)[0] if "/" in crel else ""
        self.json({"ok": True, "path": crel, "parent": parent, "items": items})

    def api_search(self):
        term = self.q("q").lower().strip()
        if len(term) < 2:
            return self.json({"ok": True, "items": []})
        hits = []
        deadline = time.time() + 4
        for dirpath, dirs, files in os.walk(ROOT):
            dirs[:] = [x for x in dirs if not x.startswith(".cvupload-")]
            if str(ROOT) == "/":
                dirs[:] = [d for d in dirs if os.path.join(dirpath, d) not in PSEUDO_FS]
            if time.time() > deadline:
                break
            for name in files:
                if term in name.lower():
                    p = Path(dirpath) / name
                    try:
                        st = p.stat()
                    except OSError:
                        continue
                    hits.append({"name": name, "path": rel_of(p), "dir": False,
                                 "kind": kind_of(p), "size": st.st_size,
                                 "mtime": int(st.st_mtime),
                                 "ext": p.suffix.lower().lstrip(".")})
                    if len(hits) >= 200:
                        break
            if len(hits) >= 200:
                break
        self.json({"ok": True, "items": hits})

    # ---- transfer out
    def api_download(self, inline: bool):
        p = resolve(self.q("path"))
        if not p.exists():
            raise FileNotFoundError("file not found")
        if p.is_dir():
            raise ValueError("is a directory")
        size = p.stat().st_size
        ctype = mimetypes.guess_type(p.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/json", "application/xml"):
            ctype += "; charset=utf-8"
        disp = "inline" if inline else "attachment"
        fname = urllib.parse.quote(p.name)
        ascii_name = p.name.replace('"', "").replace("\r", "").replace("\n", "")
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(size))
        self.send_header("Content-Disposition",
                         f'{disp}; filename="{ascii_name}"; filename*=UTF-8\'\'{fname}')
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        if self.command == "HEAD":
            return
        with p.open("rb") as fh:
            while True:
                chunk = fh.read(1024 * 256)
                if not chunk:
                    break
                try:
                    self.wfile.write(chunk)
                except (BrokenPipeError, ConnectionResetError):
                    break
        self.close_connection = True

    def api_text(self):
        p = resolve(self.q("path"))
        if not p.is_file():
            raise FileNotFoundError("file not found")
        size = p.stat().st_size
        if size > MAX_EDIT_BYTES:
            return self.err(413, f"file too large to edit inline ({human(size)} > 2 MB)")
        raw = p.read_bytes()
        try:
            content = raw.decode("utf-8")
            encoding = "utf-8"
        except UnicodeDecodeError:
            content = raw.decode("latin-1")
            encoding = "latin-1"
        self.json({"ok": True, "path": rel_of(p), "content": content,
                   "size": size, "encoding": encoding})

    def api_stats(self):
        total, used, free = shutil.disk_usage(ROOT)
        storage_used = used if str(ROOT) == "/" else dir_usage(ROOT)
        self.json({"ok": True, "disk_total": total, "disk_used": used, "disk_free": free,
                   "storage_used": storage_used, "root": str(ROOT)})

    # ---- mutations
    def api_upload(self):
        d = resolve(self.q("path"))
        if not d.is_dir():
            raise ValueError("target dir not found")
        name = safe_name(self.q("name"))
        overwrite = self.q("overwrite") in ("1", "true")
        dest = (d / name).resolve()
        if ROOT not in dest.parents:
            raise ValueError("invalid target")
        if dest.is_dir():
            raise ValueError("a folder with that name exists")
        if dest.exists() and not overwrite:
            stem, suf = dest.stem, dest.suffix
            i = 1
            while True:
                cand = d / f"{stem} ({i}){suf}"
                if not cand.exists():
                    dest = cand
                    break
                i += 1
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            length = 0
        tmp = d / f".cvupload-{secrets.token_hex(6)}.part"
        got = 0
        try:
            with tmp.open("wb") as fh:
                remaining = length
                while remaining > 0:
                    chunk = self.rfile.read(min(1024 * 1024, remaining))
                    if not chunk:
                        break
                    fh.write(chunk)
                    remaining -= len(chunk)
                    got += len(chunk)
            if length and got != length:
                raise ValueError(f"incomplete upload ({got}/{length} bytes)")
            os.replace(tmp, dest)
        finally:
            if tmp.exists():
                tmp.unlink(missing_ok=True)
        self.json({"ok": True, "path": rel_of(dest), "size": got, "saved_as": dest.name})

    def api_save(self):
        body = self.read_json()
        p = resolve(body.get("path", ""))
        if p.exists() and p.is_dir():
            raise ValueError("is a directory")
        content = body.get("content", "")
        if not isinstance(content, str):
            raise ValueError("content must be string")
        if len(content.encode("utf-8")) > MAX_EDIT_BYTES * 4:
            raise ValueError("content too large")
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.parent / f".cvupload-{secrets.token_hex(6)}.part"
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, p)
        self.json({"ok": True, "path": rel_of(p), "size": p.stat().st_size})

    def api_newfile(self):
        body = self.read_json()
        d = resolve(body.get("path", ""))
        if not d.is_dir():
            raise ValueError("dir not found")
        name = safe_name(body.get("name", ""))
        p = (d / name).resolve()
        if ROOT not in p.parents:
            raise ValueError("invalid target")
        if p.exists():
            raise FileExistsError("file already exists")
        p.write_text(body.get("content", ""), encoding="utf-8")
        self.json({"ok": True, "path": rel_of(p)})

    def api_mkdir(self):
        body = self.read_json()
        d = resolve(body.get("path", ""))
        if not d.is_dir():
            raise ValueError("dir not found")
        name = safe_name(body.get("name", ""))
        p = (d / name).resolve()
        if ROOT not in p.parents:
            raise ValueError("invalid target")
        if p.exists():
            raise FileExistsError("already exists")
        p.mkdir()
        self.json({"ok": True, "path": rel_of(p)})

    def api_rename(self):
        body = self.read_json()
        src = resolve(body.get("path", ""))
        if src == ROOT or not src.exists():
            raise FileNotFoundError("not found")
        name = safe_name(body.get("name", ""))
        dest = (src.parent / name).resolve()
        if ROOT not in dest.parents:
            raise ValueError("invalid target")
        if dest.exists() and dest != src:
            raise FileExistsError("target already exists")
        os.rename(src, dest)
        self.json({"ok": True, "path": rel_of(dest)})

    def api_delete(self):
        body = self.read_json()
        paths = body.get("paths") or ([body["path"]] if body.get("path") else [])
        if not isinstance(paths, list) or not paths:
            raise ValueError("no paths given")
        deleted = []
        for rel in paths:
            p = resolve(rel)
            if p == ROOT:
                raise ValueError("cannot delete storage root")
            if not p.exists():
                continue
            if p.is_dir():
                shutil.rmtree(p)
            else:
                p.unlink()
            deleted.append(rel)
        self.json({"ok": True, "deleted": deleted})


class Server(ThreadingHTTPServer):
    daemon_threads = True
    request_queue_size = 128
    allow_reuse_address = True


def main():
    host = CFG.get("bind", "0.0.0.0")
    port = int(CFG.get("port", 8090))
    srv = Server((host, port), Handler)
    srv.daemon_threads = True
    sys.stderr.write(f"CloudVault listening on http://{host}:{port} (root={ROOT})\n")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()


if __name__ == "__main__":
    main()
