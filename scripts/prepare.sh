#!/usr/bin/env bash
# Один раз с сетью на Linux с Python 3.13 x86-64.
set -euo pipefail
cd "$(dirname "$0")/.."
py="${PYTHON:-python3.13}"
"$py" -c 'import platform,sys; assert sys.version_info[:2]==(3,13) and platform.machine()=="x86_64" and sys.platform=="linux", "Нужен Linux x86_64, CPython 3.13"'
mkdir -p vendor/wheels
"$py" -m pip download --only-binary=:all: -r requirements.txt -d vendor/wheels
"$py" scripts/fetch_model.py
(cd vendor && sha256sum wheels/*.whl model/* ner/* > SHA256SUMS)
