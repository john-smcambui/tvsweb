#!/usr/bin/env bash
# Empacota o app em out/tvsweb.zip (manifest na raiz do zip, como a Roku exige).
# Só entra o que roda na TV: manifest, source/, components/, images/, fonts/.
set -euo pipefail
cd "$(dirname "$0")"

mkdir -p out
rm -f out/tvsweb.zip
python3 - <<'PY'
import zipfile
from pathlib import Path

parts = [Path("manifest")] + [p for d in ("source", "components", "images", "fonts") for p in sorted(Path(d).rglob("*")) if p.is_file()]
with zipfile.ZipFile("out/tvsweb.zip", "w", zipfile.ZIP_DEFLATED) as z:
    for p in parts:
        z.write(p, p.as_posix())
print(f"out/tvsweb.zip: {len(parts)} arquivos")
PY
