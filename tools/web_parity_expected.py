"""Generate expected checker results (CPython) for the web parity run.

Usage: python3 tools/web_parity_expected.py > /tmp/fitslog-expected.json
The Node script tools/web_parity.mjs runs the same files through the
browser package (docs/py/, via Pyodide) and compares exactly.

Corpus: FITS has no committed fixture files — the suite generates its
files, and so does this script. It builds the repo's own sample tree
(examples/generate_sample_tree.py: 7 files, including a corrupt file, a
duplicate keyword and missing-field cases) plus extra generated files
(an impossible DATE-OBS, sexagesimal coordinates, a bare header, and a
gzip-compressed FITS) under /tmp/fitslog-parity/. Each file is scanned
on its own with scan_directory — the same code path the web checker
uses for its one-file check.
"""
import gzip
import json
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "examples"))
import numpy as np  # noqa: E402
from astropy.io import fits  # noqa: E402

import generate_sample_tree  # noqa: E402
from fitslog.core import scan_directory  # noqa: E402

GEN = Path("/tmp/fitslog-parity")
if GEN.exists():
    shutil.rmtree(GEN)
GEN.mkdir(parents=True)
tree = generate_sample_tree.build_tree(GEN / "tree")

extra = GEN / "extra"
extra.mkdir()


def write(name, header_dict):
    header = fits.Header()
    for key, value in header_dict.items():
        header[key] = value
    path = extra / name
    fits.PrimaryHDU(header=header,
                    data=np.zeros((8, 8), dtype=np.uint8)).writeto(path)
    return path


WCS = {"CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN", "CRVAL1": 83.8221,
       "CRVAL2": -5.3911, "CRPIX1": 32.0, "CRPIX2": 32.0,
       "CD1_1": -0.001, "CD1_2": 0.0, "CD2_1": 0.0, "CD2_2": 0.001}
write("bad_date.fits", {"OBJECT": "M42", "DATE-OBS": "2026-02-30T22:00:00",
                        "EXPTIME": 30.0, **WCS})
write("sexagesimal.fits", {"OBJECT": "M42", "DATE-OBS": "2026-01-01",
                           "EXPTIME": 30.0, "RA": "05:35:17.304",
                           "DEC": "-05:23:27.96", **WCS})
write("bare.fits", {})
plain = write("plain.fits", {"OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
                             "EXPTIME": 30.0, **WCS})
gz = extra / "plain.fits.gz"
with open(plain, "rb") as fh, gzip.open(gz, "wb") as out:
    shutil.copyfileobj(fh, out)

files = sorted(str(p) for p in GEN.rglob("*") if p.is_file())
out = []
stage = GEN / "stage"
for name in files:
    if stage.exists():
        shutil.rmtree(stage)
    stage.mkdir()
    target = stage / Path(name).name
    shutil.copyfile(name, target)
    rows, audits, _unreadable = scan_directory(stage)
    out.append({"file": name, "rows": rows, "audits": audits})
print(json.dumps(out))
