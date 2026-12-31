#!/usr/bin/env bash
# Usage: /opt/cloudvault/set-password.sh 'NewPasswordHere'
set -euo pipefail
[ $# -eq 1 ] || { echo "usage: $0 '<new-password>'"; exit 1; }
/usr/bin/python3 - "$1" <<'PY'
import hashlib, json, sys
from pathlib import Path
p = Path("/opt/cloudvault/config.json")
cfg = json.loads(p.read_text())
cfg["pw_hash"] = hashlib.sha256((cfg["salt"] + sys.argv[1]).encode()).hexdigest()
p.write_text(json.dumps(cfg, indent=2))
Path("/opt/cloudvault/PASSWORD.txt").write_text(sys.argv[1] + "\n")
print("password updated")
PY
systemctl restart cloudvault
