#!/usr/bin/env bash
# Create the local venv and install ADRA (editable) with dev deps. Offline-ready.
#
# --notebooks builds the notebook environment instead: its own venv with the pins of
# notebooks/requirements.txt (the published adra package, never this checkout), which
# scripts/run_notebooks.py runs from .venv-notebooks. --notebooks-venv PATH builds the venv at
# PATH (outside the repository) and links .venv-notebooks to it; --python EXE names the
# interpreter that creates the venv (default: python3).
set -euo pipefail
cd "$(dirname "$0")/.."
notebooks=0
notebooks_venv=""
python_exe="python3"
while [ "$#" -gt 0 ]; do
  case "$1" in
    --notebooks) notebooks=1 ;;
    --notebooks-venv) notebooks_venv="$2"; shift ;;
    --python) python_exe="$2"; shift ;;
    *) echo "unknown option: $1" >&2; exit 2 ;;
  esac
  shift
done
if [ "$notebooks" -eq 1 ]; then
  target="${notebooks_venv:-.venv-notebooks}"
  if [ ! -x "$target/bin/python" ]; then
    "$python_exe" -m venv "$target"
  fi
  if [ -n "$notebooks_venv" ] && [ ! -e .venv-notebooks ]; then
    ln -s "$notebooks_venv" .venv-notebooks
  fi
  "$target/bin/python" -m pip install --upgrade pip
  "$target/bin/python" -m pip install -r notebooks/requirements.txt
  echo "Notebook environment ready. Run: python3 scripts/run_notebooks.py"
  exit 0
fi
python3 -m venv .venv
./.venv/bin/python -m pip install --upgrade pip
./.venv/bin/python -m pip install -e ".[dev]"
echo "ADRA ready (offline, no key needed). Run: ./scripts/test.sh  or  ./scripts/demo.sh"
