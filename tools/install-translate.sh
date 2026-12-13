#!/usr/bin/env bash
# Sets up the English view's local translation model (cuntrol/translate.py) on this machine:
#   ~/.local/share/cuntrol/translate-venv   ctranslate2 + sentencepiece (what the worker needs)
#   ~/.local/share/cuntrol/models/opus-mt-de-en   Helsinki-NLP/opus-mt-de-en, converted to CTranslate2 int8
# Run it as the user cuntrol.service runs as, then check with: python3 -m cuntrol.translate --check
# The conversion needs torch + transformers once; they live in a temporary venv that is deleted afterwards.
set -euo pipefail

HOME_DIR="${CUNTROL_HOME:-$HOME/.local/share/cuntrol}"
VENV="$HOME_DIR/translate-venv"
MODEL="$HOME_DIR/models/opus-mt-de-en"
SOURCE="${CUNTROL_TRANSLATE_SOURCE:-Helsinki-NLP/opus-mt-de-en}"
PY="${PYTHON:-python3}"

mkdir -p "$HOME_DIR/models"

if [ ! -x "$VENV/bin/python" ]; then
  echo "== venv $VENV"
  "$PY" -m venv "$VENV"
fi
"$VENV/bin/pip" install --quiet --upgrade pip
"$VENV/bin/pip" install --quiet 'ctranslate2>=4,<5' 'sentencepiece>=0.2'

if [ -f "$MODEL/model.bin" ] && [ -f "$MODEL/source.spm" ] && [ -f "$MODEL/target.spm" ]; then
  echo "== model already in $MODEL"
else
  CONVERT="$(mktemp -d)"
  trap 'rm -rf "$CONVERT"' EXIT
  echo "== converting $SOURCE (one-off, downloads torch CPU + transformers into $CONVERT)"
  "$PY" -m venv "$CONVERT/venv"
  "$CONVERT/venv/bin/pip" install --quiet --upgrade pip
  "$CONVERT/venv/bin/pip" install --quiet --index-url https://download.pytorch.org/whl/cpu torch
  "$CONVERT/venv/bin/pip" install --quiet 'ctranslate2>=4,<5' 'transformers>=4.40,<5' sentencepiece sacremoses
  rm -rf "$MODEL.tmp"
  "$CONVERT/venv/bin/ct2-transformers-converter" --model "$SOURCE" --output_dir "$MODEL.tmp" \
    --quantization int8 --copy_files source.spm target.spm
  rm -rf "$MODEL"
  mv "$MODEL.tmp" "$MODEL"
fi

echo "== check"
cd "$(dirname "$0")/.."
"$PY" -m cuntrol.translate --check "$MODEL" "$VENV/bin/python"
echo "Fertig. Kein Neustart nötig: das Cockpit findet das Modell beim nächsten EN-Aufruf."
