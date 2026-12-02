#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
py="${PYTHON:-python3.13}"
"$py" -c 'import platform,sys; assert sys.version_info[:2]==(3,13) and platform.machine()=="x86_64" and sys.platform=="linux", "Нужен Linux x86_64, CPython 3.13"'
(cd vendor && sha256sum --quiet -c SHA256SUMS)
"$py" -m venv .venv
.venv/bin/python -m pip install --no-index --find-links vendor/wheels -r requirements.txt
