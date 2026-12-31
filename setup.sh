#!/usr/bin/env bash
# =============================================================================
#  CloudVault — quick installer
#  Private cloud storage (upload / download / edit) reachable over Tailscale.
#
#  Usage:
#     sudo bash setup.sh                                # auto-detect Tailscale IP
#     sudo CV_PASSWORD='MySecret123' bash setup.sh      # choose the password
#     sudo CV_PORT=8090 CV_ROOT=/ bash setup.sh         # custom port / managed folder
#     sudo CV_BIND=0.0.0.0 bash setup.sh                # skip Tailscale, bind all
#
#  Env vars:
#     CV_BIND       Tailscale IP to bind (default: auto-detected)
#     CV_PORT       HTTP port (default: 8090)
#     CV_ROOT       folder exposed in the UI (default: / = whole filesystem)
#     CV_PASSWORD   login password (default: random, printed at the end)
#     CV_INSTALL_DIR install path (default: /opt/cloudvault)
#     CV_FORCE_CONFIG=1  regenerate config.json even if it already exists
# =============================================================================
set -euo pipefail

INSTALL_DIR="${CV_INSTALL_DIR:-/opt/cloudvault}"
PORT="${CV_PORT:-8090}"
ROOT_DIR="${CV_ROOT:-/}"
SERVICE_NAME="${CV_SERVICE:-cloudvault}"
REPO_URL="${CV_REPO_URL:-https://github.com/winzzy12/CloudVault-VPS.git}"

info(){ printf '\033[1;36m==> %s\033[0m\n' "$*"; }
ok(){   printf '  \033[1;32m✓\033[0m %s\n' "$*"; }
warn(){ printf '  \033[1;33m!\033[0m %s\n' "$*"; }
die(){  printf '  \033[1;31m✗ %s\033[0m\n' "$*"; exit 1; }

# ----------------------------------------------------------------- 1. checks
[ "$(id -u)" -eq 0 ] || die "run as root:  sudo bash setup.sh"
command -v python3 >/dev/null 2>&1 || die "python3 not found (apt install -y python3)"
python3 - <<'PY' || die "python3 >= 3.9 is required"
import sys; sys.exit(0 if sys.version_info >= (3, 9) else 1)
PY
PY_BIN="$(command -v python3)"
[ -x /usr/bin/python3 ] && PY_BIN="/usr/bin/python3"   # prefer the system python
ok "python: $PY_BIN ($($PY_BIN -V 2>&1))"

# --------------------------------------------------------- 2. tailscale ip
detect_ip() {
  if command -v tailscale >/dev/null 2>&1; then
    local ip
    ip="$(tailscale ip -4 2>/dev/null | head -n1 || true)"
    [ -n "$ip" ] && { echo "$ip"; return 0; }
  fi
  if ip -4 addr show tailscale0 >/dev/null 2>&1; then
    local ip
    ip="$(ip -4 addr show tailscale0 2>/dev/null | awk '/inet /{print $2}' | cut -d/ -f1 | head -n1 || true)"
    [ -n "$ip" ] && { echo "$ip"; return 0; }
  fi
  return 1
}

BIND_IP="${CV_BIND:-}"
if [ -z "$BIND_IP" ]; then
  BIND_IP="$(detect_ip || true)"
fi
if [ -z "$BIND_IP" ]; then
  warn "Tailscale IP not detected (is tailscale installed and logged in?)"
  echo "    fix:  curl -fsSL https://tailscale.com/install.sh | sh && tailscale up"
  echo "    or bind manually:  CV_BIND=0.0.0.0 sudo bash setup.sh"
  exit 1
fi
if [ "$BIND_IP" = "0.0.0.0" ]; then
  warn "binding 0.0.0.0 — the panel is reachable from every network interface"
else
  ok "tailscale bind ip: $BIND_IP"
fi

# ------------------------------------------------------------- 3. source files
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [ ! -f "$SRC_DIR/server.py" ]; then
  info "server.py not found next to setup.sh — cloning $REPO_URL"
  command -v git >/dev/null 2>&1 || die "git not found (apt install -y git)"
  TMP_CLONE="$(mktemp -d)"
  git clone --depth 1 "$REPO_URL" "$TMP_CLONE/CloudVault-VPS" >/dev/null 2>&1 || die "git clone failed"
  SRC_DIR="$TMP_CLONE/CloudVault-VPS"
fi

info "installing to $INSTALL_DIR"
mkdir -p "$INSTALL_DIR/static"
install -m 755 "$SRC_DIR/server.py" "$INSTALL_DIR/server.py"
install -m 644 "$SRC_DIR/static/index.html" "$INSTALL_DIR/static/index.html"
[ -f "$SRC_DIR/set-password.sh" ] && install -m 700 "$SRC_DIR/set-password.sh" "$INSTALL_DIR/set-password.sh"
ok "files installed"

# ----------------------------------------------------------------- 4. config
NEWPW=""
if [ -f "$INSTALL_DIR/config.json" ] && [ "${CV_FORCE_CONFIG:-0}" != "1" ]; then
  "$PY_BIN" - "$INSTALL_DIR/config.json" "$BIND_IP" "$PORT" "$ROOT_DIR" <<'PY'
import json, sys
p, bind, port, root = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4]
cfg = json.load(open(p))
cfg["bind"], cfg["port"], cfg["root"] = bind, port, root
json.dump(cfg, open(p, "w"), indent=2)
print("  \033[1;32m✓\033[0m config.json updated (existing password kept)")
PY
else
  NEWPW="${CV_PASSWORD:-$("$PY_BIN" -c 'import secrets; print(secrets.token_urlsafe(9))')}"
  "$PY_BIN" - "$INSTALL_DIR/config.json" "$BIND_IP" "$PORT" "$ROOT_DIR" "$NEWPW" <<'PY'
import hashlib, json, os, secrets, sys, time
path, bind, port, root, pw = sys.argv[1], sys.argv[2], int(sys.argv[3]), sys.argv[4], sys.argv[5]
salt = secrets.token_hex(16)
cfg = {
    "bind": bind, "port": port, "root": root,
    "salt": salt,
    "pw_hash": hashlib.sha256((salt + pw).encode()).hexdigest(),
    "session_secret": secrets.token_hex(32),
    "created": int(time.time()),
}
open(path, "w").write(json.dumps(cfg, indent=2))
os.chmod(path, 0o600)
pwfile = os.path.join(os.path.dirname(path), "PASSWORD.txt")
open(pwfile, "w").write(pw + "\n")
os.chmod(pwfile, 0o600)
print("  \033[1;32m✓\033[0m config.json created (mode 600)")
PY
fi

# ----------------------------------------------------------- 5. systemd unit
info "systemd service"
cat > "/etc/systemd/system/${SERVICE_NAME}.service" <<EOF
[Unit]
Description=CloudVault — Tailscale file storage (upload/download/edit)
After=network-online.target tailscaled.service
Wants=network-online.target

[Service]
Type=simple
User=root
WorkingDirectory=${INSTALL_DIR}
ExecStart=${PY_BIN} ${INSTALL_DIR}/server.py
Restart=always
RestartSec=3
StandardOutput=append:/var/log/cloudvault.log
StandardError=append:/var/log/cloudvault.log
LimitNOFILE=65535

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable "$SERVICE_NAME" >/dev/null 2>&1 || true
systemctl restart "$SERVICE_NAME"
ok "service enabled + started"

# ------------------------------------------------------------ 6. health check
HEALTH_URL="http://${BIND_IP}:${PORT}/"
UP=0
for _ in $(seq 1 25); do
  CODE="$("$PY_BIN" - "$HEALTH_URL" <<'PY' || true
import sys, urllib.request
try:
    with urllib.request.urlopen(sys.argv[1], timeout=2) as r:
        print(r.status)
except Exception:
    print(0)
PY
)"
  [ "$CODE" = "200" ] && { UP=1; break; }
  sleep 0.4
done
[ "$UP" = "1" ] && ok "health check OK ($HEALTH_URL -> 200)" || {
  warn "health check failed — see: journalctl -u $SERVICE_NAME -n 50 --no-pager"
}

# ufw hint
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  if [ "$BIND_IP" != "0.0.0.0" ]; then
    ufw allow in on tailscale0 to any port "$PORT" proto tcp >/dev/null 2>&1 || true
    ok "ufw: allowed port $PORT on tailscale0"
  else
    ufw allow "$PORT"/tcp >/dev/null 2>&1 || true
    ok "ufw: allowed port $PORT"
  fi
fi

# ------------------------------------------------------------------ 7. summary
echo
printf '\033[1;32m' ; echo "  CloudVault is up"; printf '\033[0m'
echo "  ----------------------------------------------------------------"
echo "  URL        : $HEALTH_URL"
if [ -n "$NEWPW" ]; then
  echo "  Password   : $NEWPW"
else
  echo "  Password   : $(cat "$INSTALL_DIR/PASSWORD.txt" 2>/dev/null || echo '(unchanged)')"
fi
echo "  Files root : $ROOT_DIR"
echo "  Install    : $INSTALL_DIR"
echo "  Password   : $INSTALL_DIR/PASSWORD.txt  (mode 600)"
echo "  Change pw  : $INSTALL_DIR/set-password.sh 'NewPassword'  or the UI button"
echo "  Logs       : tail -f /var/log/cloudvault.log"
echo "  Restart    : systemctl restart $SERVICE_NAME"
echo "  ----------------------------------------------------------------"
echo "  Open $HEALTH_URL from any device in your tailnet, then log in."
echo
