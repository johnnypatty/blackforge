#!/usr/bin/env bash
set -euo pipefail

if [[ "$(uname -s)" != "Linux" ]]; then
    printf 'BlackForge uninstallation requires Linux.\n' >&2
    exit 1
fi

umask 022
project_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
python3 -I -B - "$project_dir" <<'PY'
import sys
from pathlib import Path
source = Path(sys.argv[1])
sys.path.insert(0, str(source / "src"))
from blackforge.app_install import main
raise SystemExit(main(["uninstall", str(source)]))
PY
