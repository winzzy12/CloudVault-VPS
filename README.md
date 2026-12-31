# CloudVault

Private cloud storage for your VPS — **upload, download, browse and edit files** from a clean web UI, reachable **only over your Tailscale network**.

The UI brands itself with the machine's hostname — e.g. **CloudVault-luma-lightvela-120127** — so several VPS installs are easy to tell apart in the browser. Override it with `CV_HOSTNAME` or the `"name"` key in `config.json`.

Pure Python standard library. No pip packages, no database, no build step.

![CloudVault UI](docs/screenshot.png)

---

## Features

| Feature | Detail |
|---|---|
| Upload | Drag & drop anywhere, or the *Upload files* button. Multi-file, per-file progress, duplicate names auto-renamed `file (1).ext` |
| Download | Per-row streaming download (tested with 200 MB, checksum verified) |
| Edit | Inline text editor (Ctrl/⌘+S to save, Tab = 2 spaces). Files > 2 MB download instead |
| Preview | Click an image name → lightbox preview |
| Organise | New folder, new text file, rename, delete, breadcrumbs, search, hidden-files toggle |
| Path tools | "Path" per row / "Copy path" in the toolbar copies the absolute VPS path (e.g. `/root/project/report.pdf`) |
| Deep links | `?dir=root/project` opens straight into that folder — share it inside your tailnet |
| Security | Password login (HttpOnly cookie), path-traversal blocked, bind address = Tailscale IP only, change-password from the UI |
| Stats | Header pill **Disk Use : N%** (green / amber ≥75% / red ≥90%) with used + free space |

---

## Quick install

On the VPS (as root):

```bash
git clone https://github.com/winzzy12/CloudVault-VPS.git
cd CloudVault-VPS
sudo bash setup.sh
```

`setup.sh` does everything:

1. detects the **Tailscale IP** (`tailscale ip -4`, falls back to `tailscale0` interface)
2. installs to `/opt/cloudvault`
3. writes `config.json` bound to that IP + a **random password** (printed at the end)
4. creates + enables the `cloudvault.service` systemd unit
5. health-checks `http://<tailscale-ip>:8090/` and prints the URL + password

One-liner without cloning first (setup.sh clones itself):

```bash
curl -fsSL https://raw.githubusercontent.com/winzzy12/CloudVault-VPS/main/setup.sh | sudo bash
```

### Options

```bash
sudo CV_PASSWORD='MySecret123' bash setup.sh     # pick the password yourself
sudo CV_PORT=9000 bash setup.sh                  # different port
sudo CV_ROOT=/root bash setup.sh                 # expose /root instead of /
sudo CV_BIND=0.0.0.0 bash setup.sh               # no Tailscale, listen everywhere
sudo CV_FORCE_CONFIG=1 bash setup.sh             # regenerate config.json (new password)
```

| Env var | Default | Meaning |
|---|---|---|
| `CV_BIND` | auto-detected Tailscale IP | listen address |
| `CV_PORT` | `8090` | HTTP port |
| `CV_ROOT` | `/` | folder exposed in the UI |
| `CV_PASSWORD` | random | login password |
| `CV_INSTALL_DIR` | `/opt/cloudvault` | install path |
| `CV_HOSTNAME` | system hostname | brand suffix: `CloudVault-<name>` |

> Because the default root is `/`, the UI can browse and edit the **whole VPS filesystem** (`/etc`, `/root`, `/var`, …). `/proc`, `/sys`, `/dev`, `/run` are hidden. Set `CV_ROOT=/root` (or any folder) to limit scope, then `systemctl restart cloudvault`.

---

## Usage

Open `http://<tailscale-ip>:8090` from any device in your tailnet, log in with the password.

* **Upload** — drop files onto the page (they land in the folder you're viewing)
* **Edit** — *Edit* on a text/code/config file, `Ctrl/⌘+S` saves, `Esc` closes
* **Path** — copies the real path, e.g. `/root/workflow_bugbounty/Pentest-Workflow-Diagrams.pdf`
* **Hidden files** — toolbar toggle shows dotfiles (`.ssh`, `.hermes`, …), state remembered per browser
* **Change password** — header button; rotates salt + session secret, so other sessions are logged out

### Management

```bash
systemctl status cloudvault
systemctl restart cloudvault
tail -f /var/log/cloudvault.log
/opt/cloudvault/set-password.sh 'NewPassword'     # CLI alternative to the UI button
```

### Files on disk

```
/opt/cloudvault/
├── server.py          # stdlib HTTP server + JSON API  (no dependencies)
├── static/index.html  # single-page UI (vanilla JS, no build)
├── config.json        # bind / port / root / salt / password hash  (mode 600)
├── PASSWORD.txt       # plaintext copy of the current password     (mode 600)
└── set-password.sh    # CLI password reset
```

---

## API (cookie-authenticated)

| Method | Endpoint | Purpose |
|---|---|---|
| POST | `/api/login` | `{password}` → sets session cookie |
| POST | `/api/logout` | clear cookie |
| POST | `/api/changepw` | `{current, new}` → rotate password + invalidate other sessions |
| GET | `/api/list?path=` | list a folder |
| GET | `/api/search?q=` | filename search (4 s deadline) |
| POST | `/api/upload?path=&name=` | raw body upload (streamed to disk) |
| GET | `/api/download?path=` | attachment download |
| GET | `/api/raw?path=` | inline preview (images) |
| GET | `/api/text?path=` | read text file (≤ 2 MB) |
| POST | `/api/save` | `{path, content}` → overwrite/create text file |
| POST | `/api/newfile` | `{path, name, content}` |
| POST | `/api/mkdir` | `{path, name}` |
| POST | `/api/rename` | `{path, name}` |
| POST | `/api/delete` | `{paths: [...]}` |
| GET | `/api/stats` | disk + storage usage, storage root |

---

## Security notes

* Binds to the **Tailscale IP only** — not exposed to the public internet.
* Login cookie is `HttpOnly; SameSite=Strict`, valid 30 days; password is stored as `sha256(salt + password)` in a `600` file.
* Path traversal (`../`) is rejected; delete refuses the storage root.
* Changing the password rotates the salt **and** the session secret → every other session is logged out.
* Clipboard copy falls back to `execCommand` because the panel runs over plain HTTP (no secure-context Clipboard API). Add HTTPS with `tailscale serve https / http://127.0.0.1:8090` if you want the full API.
* Runs as `root` so it can manage the filesystem — keep the password strong, or set `CV_ROOT` to a narrower folder.

---

## License

MIT — see [LICENSE](LICENSE).
