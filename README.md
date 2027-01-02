# fitslog — turn a folder of FITS files into one night-log CSV

[![Ask DeepWiki](https://deepwiki.com/badge.svg)](https://deepwiki.com/RakTikoo/fitslog)

**Point fitslog at a folder tree of telescope FITS files and get one clean night-log CSV — header keywords normalised across instruments — plus an audit of the problem files. A second mode checks whether darks, flats, flat-darks and bias frames really match the lights they will calibrate. A third adds up integration time per target.**

Every observatory, instrument, and capture program spells the same header keywords differently: exposure time is `EXPTIME` here, `EXPOSURE` there, `EXPT` somewhere else; the target is `OBJECT`, `TARGET`, or `OBJNAME`. Building a night log by hand means re-learning those spellings for every folder. fitslog knows the spellings, reads **headers only** (image data is never loaded), recurses the whole tree, and writes one spreadsheet with the same columns for every file — and flags the files that would have silently corrupted your log: corrupt files, missing fields, duplicated keywords, headers with no WCS.

Free and open source (MIT). No account, no uploads, everything runs on your machine.


![fitslog terminal demo](docs/demo.gif)

**Web page:** https://raktikoo.github.io/tools/fitslog/

## Install

```console
$ pip install fitslog
```

From source: `pip install git+https://github.com/RakTikoo/fitslog`

Requires Python 3.10+ and Astropy.

Or install the wheel straight from this repo's release assets (no package
registry involved):

```sh
pip install https://github.com/RakTikoo/fitslog/releases/download/v0.3.0/fitslog-0.3.0-py3-none-any.whl
```

Or install from the git repo with pipx or uv:

```sh
pipx install git+https://github.com/RakTikoo/fitslog.git@v0.3.0
uv tool install --from git+https://github.com/RakTikoo/fitslog.git@v0.3.0 fitslog
```

With Homebrew (macOS/Linux):

```sh
brew tap RakTikoo/tools
brew install RakTikoo/tools/fitslog
```

With Scoop (Windows):

```powershell
scoop bucket add RakTikoo https://github.com/RakTikoo/scoop-bucket
scoop install fitslog
```

**For agent users:** this repository ships a `SKILL.md` for AI agents. Install it with `npx skills add RakTikoo/fitslog`.

## Demo

The sample tree below is synthetic — regenerate it any time with
`python3 examples/generate_sample_tree.py demo_data`. It mixes three
"instruments'" keyword spellings and includes a corrupt file, a duplicated
keyword, and files with missing fields on purpose:

```console
$ fitslog scan demo_data --out nightlog.csv --audit audit.csv
Files scanned: 7
Rows written: 7
Flagged files: 5
Top flags:
  no_wcs: 2
  unreadable: 1
  duplicate_keyword: 1
  missing_object: 1
  missing_date: 1
Night log: nightlog.csv
Audit: audit.csv

Flagged files:
  night1/flat_r.fits: no_wcs
  raw/bias_001.fits: no_wcs
  raw/broken.fits: unreadable
  raw/dup.fits: duplicate_keyword
  raw/mystery.fits: missing_object, missing_date
```

`nightlog.csv` — note how `EXPTIME`/`EXPOSURE`/`EXPT` and
`OBJECT`/`TARGET`/`OBJNAME` all land in the same columns, and the
sexagesimal RA/Dec in `bias_001.fits` came out as degrees:

```csv
file,folder,date_obs,date_obs_iso,object,filter,exptime_s,instrument,telescope,ra_deg,dec_deg,airmass,observer,image_type
flat_r.fits,night1,2026-01-01T21:00:00,2026-01-01T21:00:00,flat,R,5,CamA,ScopeA,,,,,flat
m42_ha.fits,night1,2026-01-01T22:05:00,2026-01-01T22:05:00,M42,Ha,300,CamA,ScopeA,83.8221,-5.3911,1.19,Jo,science
m42_r.fits,night1,2026-01-01T22:00:00,2026-01-01T22:00:00,M42,R,30,CamA,ScopeA,83.8221,-5.3911,1.21,Jo,science
bias_001.fits,raw,2026-01-01T20:00:00,2026-01-01T20:00:00,bias,none,0,CamB,ScopeA,83.8221,-5.3911,,Jo,bias
broken.fits,raw,,,,,,,,,,,,
dup.fits,raw,2026-01-01T23:00:00,2026-01-01T23:00:00,M42,,45,,,,,,,
mystery.fits,raw,,,,V,60,CamB,ScopeA,,,,,science
```

`audit.csv` has one row per flag (a file can have several), with a detail
column — the duplicated keyword's name, or the read error for a corrupt file:

```csv
file,folder,flag,detail
flat_r.fits,night1,no_wcs,
bias_001.fits,raw,no_wcs,
broken.fits,raw,unreadable,"OSError: No SIMPLE card found, this file does not appear to be a valid FITS file. ..."
dup.fits,raw,duplicate_keyword,OBJECT
mystery.fits,raw,missing_object,
mystery.fits,raw,missing_date,
```

## Usage

```console
$ fitslog scan /data/night1 --out nightlog.csv [--audit audit.csv]
```

- Recurses all subfolders. Files ending in `.fits`, `.fit`, or `.fts` (any case) are scanned, in sorted order — including the common compressed forms `.fits.gz` / `.fit.gz` / `.fts.gz` (also `.bz2`, `.xz`, and fpack `.fits.fz`), which Astropy reads transparently.
- If a subfolder cannot be read, the rest of the tree is still scanned and that subfolder is named in the printed summary (and, with `--audit`, in the audit file as an `unreadable_folder` row), so a partial log is never presented as a complete one.
- One row per file in the night log — including corrupt files, which appear as a mostly-empty row and are explained in the audit. A corrupt file never stops the scan.
- `folder` is the file's directory relative to the folder you scanned (empty for files at the top level).
- `--audit` is optional; the summary and the flagged-file list are always printed either way.

### Check calibration frames against the lights

```console
$ fitslog match /data/lights --dark /data/darks --flat /data/flats --bias /data/bias
```

Each calibration option may be repeated for split folders (for example,
one dark folder per exposure). Every folder is recursed. The report
names the light value and the calibration value for each field:

```text
Calibration match report
Lights: /data/lights (12 files)
Temperature tolerance: ±1 °C

DARKS /data/darks (12 files): MISMATCH
  Gain: MATCH — lights 100; darks 100
  Offset: MISMATCH — lights 10; darks 25
  Temperature: MATCH — lights -10 °C; darks -10.4 °C (within ±1 °C)
  Binning: MATCH — lights 1x1; darks 1x1
  Dimensions: MATCH — lights 4096x4096; darks 4096x4096
  Exposure: MATCH — lights 300 s; darks 300 s

Summary: 1 calibration set checked: 0 match, 1 mismatch
```

What is compared depends on the kind of calibration frame:

- **Darks** — gain (`GAIN`, falling back to `EGAIN`), offset (`OFFSET`), exposure, temperature, binning and image dimensions must match the lights.
- **Flats** — gain, offset, temperature, binning and dimensions must match the lights, and every flat's filter must be one of the light filters. Flat exposure is *not* compared with the lights: flats normally need a different exposure.
- **Flat-darks** — when one or more flat folders are supplied, flat-darks are compared with the flats for gain, offset, exposure, temperature, binning and dimensions. Without flats, the camera fields are compared with the lights and exposure is reported as `NOT CHECKED`; the verdict is `INCOMPLETE`, not `MATCH`.
- **Bias frames** — gain, offset, temperature, binning and dimensions must match the lights, and bias exposure must be 0 seconds.

Temperature reads `CCD-TEMP` first and falls back to `SET-TEMP`, so an
actual sensor reading can be compared with a set point. The default
tolerance is ±1 °C; change it with `--temperature-tolerance`.

A missing or non-numeric field is reported as missing — never silently
passed. The same applies to unreadable files and to a field that is
missing from some, but not all, frames in a set. A set is `MATCH` only
when there are no issues. Exit code `0` means every supplied set
matched; `1` means the check completed with a mismatch or an incomplete
set; `2` means the check itself could not run (for example, a folder
does not exist).

### Add up integration time per target

```console
$ fitslog tally /data/night1
$ fitslog tally /data/night1 --out tally.csv
```

The tally recurses the folder and sums the exposure time of the light
frames, grouped by target (`OBJECT`, or its `TARGET`/`OBJNAME`
spellings), with a per-filter breakdown and a grand total — the
"how many usable hours do I have on this target?" bookkeeping, done
from the headers instead of by hand:

```text
Integration tally
Folder: /data/night1 (9 files)

M42: 5 frames, 0.28 h (1020 s)
  Ha: 3 frames, 0.25 h (900 s)
  R: 2 frames, 0.03 h (120 s)
NGC 7000: 1 frame, 0.17 h (600 s)
  Ha: 1 frame, 0.17 h (600 s)

Grand total: 6 frames, 0.45 h (1620 s)
Excluded (no usable exposure time): 1 frame: m42_short.fits
Excluded calibration frames (IMAGETYP flat, dark or bias): 2
```

With `--out tally.csv`, the same report prints and fitslog also writes
a CSV with columns `target,filter,frames,exposure_s`. Each target has
one row per filter followed by a total row with an empty filter.
Frames without a filter appear under `(no filter)`, even if none of
the target's frames name a filter. Without `--out`, no file is written.

The rules are deliberately plain, and nothing is dropped silently:

- Frames are grouped by the target name exactly as written; frames
  whose header names no target are totalled under
  `(no target in header)`, never merged into a named target. A
  target's per-filter subtotals appear when any of its frames names a
  filter; frames without one are subtotalled as `(no filter)` so the
  parts still add up to the whole.
- Frames whose `IMAGETYP` marks them as flat, dark or bias are
  excluded from the sums and counted in the report. If no file in the
  tree has an `IMAGETYP` at all, everything is tallied as lights and
  the report says so; if only some files carry one, the tallied frames
  without one are counted as lights and the report says how many.
  Tallied frames with an `IMAGETYP` the classifier does not recognise
  as a calibration or science value are counted as lights and the
  report lists each distinct value with its frame count.
- Frames with no usable exposure time (missing, not a number, or
  negative) are excluded from the sums and named in the report.
  Unreadable files are named too.
- Exit code `0` means the tally completed (exclusions are reported,
  not failures). Exit code `2` means the folder does not exist, holds
  no FITS files, or the requested CSV could not be written.

### Which header is used

The primary header, whenever it carries any recognised keyword. If the primary header carries none (a bare primary in front of the real header), the first extension header that carries any recognised keyword is used instead. If no header carries anything, the primary is used and the file is flagged for its missing fields.

Calibration matching follows the same idea, using the first header that carries calibration fields; image dimensions are looked up across all headers, preferring that header.

### Output columns

`file, folder, date_obs, date_obs_iso, object, filter, exptime_s, instrument, telescope, ra_deg, dec_deg, airmass, observer, image_type`

- `date_obs` is copied as written in the header. `date_obs_iso` next to it is the same moment in one standard ISO format (`YYYY-MM-DDTHH:MM:SS`): the common FITS forms (with a `T` or a space, with or without fractional seconds, date-only) are normalised, fractional seconds are dropped and a date-only value is taken as midnight. A value that cannot be parsed leaves `date_obs_iso` empty and is flagged `invalid_date` in the audit.
- `ra_deg` / `dec_deg` are decimal degrees. Sexagesimal strings (`05:35:17.304`, `05 35 17.3`, `5h35m17s`, `-05d23m27s`, `-05 23' 27"`) are converted; for RA the sexagesimal value is read as hours and multiplied by 15.
- `image_type` comes from `IMAGETYP`, normalised to `science` / `flat` / `dark` / `bias` when recognisable (values containing "object", "science", "light", "sky", or "target" count as science; "zero" counts as bias); anything else is passed through lower-cased.

### Audit flags

| Flag | Meaning |
|---|---|
| `unreadable` | The file could not be opened as FITS at all. The error is in the audit's detail column. |
| `unreadable_folder` | A subfolder could not be read during the scan, so files inside it are missing from the log. The folder is named in the `folder` column and the error in the detail column. |
| `missing_object` | No object/target keyword found. |
| `missing_date` | No `DATE-OBS`/`DATE_OBS` found. |
| `invalid_date` | A `DATE-OBS`/`DATE_OBS` value was present but could not be parsed as a common FITS date form (detail gives the raw value); `date_obs_iso` is left empty. |
| `missing_exptime` | No exposure-time keyword found (or it wasn't a number). |
| `duplicate_keyword` | A keyword appears more than once in the header (detail names it). `COMMENT`, `HISTORY`, and `HIERARCH` cards are exempt — they repeat legitimately. The first value is the one logged. |
| `no_wcs` | No WCS in the header: no CD matrix, no PC matrix, and no `CDELT`. |
| `invalid_wcs` | Zero `CDELT1` or `CDELT2`, or a singular or near-singular 2×2 CD or PC matrix. The detail names the problem. |
| `impossible_value` | Negative exposure time, zero or negative airmass, RA outside 0 to 360 degrees or Dec outside -90 to 90 degrees. The audit names each affected field and the log retains the numeric values. |
| `invalid_coordinate` | An RA or Dec value was present but could not be parsed as a number or sexagesimal (detail names the axis and the raw value). The `ra_deg`/`dec_deg` column is left empty for that axis rather than carrying raw text. |

## The alias table

Lookup is case-insensitive; the first spelling present (and non-empty) wins. This table is the single place spellings are defined — in the code it is `ALIASES` in `fitslog/core.py`.

| Column | Keywords tried, in order |
|---|---|
| `date_obs` | `DATE-OBS`, `DATE_OBS` |
| `object` | `OBJECT`, `TARGET`, `OBJNAME` |
| `filter` | `FILTER`, `FILTER1`, `FILTER2`, `FILTNAME` |
| `exptime_s` | `EXPTIME`, `EXPOSURE`, `EXPT` |
| `instrument` | `INSTRUME`, `INSTRUMENT` |
| `telescope` | `TELESCOP`, `TELESCOPE` |
| `ra_deg` | `RA`, `OBJRA`, `RA_OBJ` |
| `dec_deg` | `DEC`, `OBJDEC`, `DEC_OBJ` |
| `airmass` | `AIRMASS` |
| `observer` | `OBSERVER`, `OBSERV` |
| `image_type` | `IMAGETYP` |

Missing a spelling your instrument uses? It's a one-line addition to `ALIASES` — pull requests welcome.

## Tests

```console
$ python3 run_tests.py
```

66 tests, all on synthetic FITS files generated with Astropy: three keyword spellings normalising identically, corrupt-file handling, duplicate-keyword and WCS flags, sexagesimal conversion, table-only files, empty directories, and very long paths — plus calibration-match tests for a fully matching set and for gain, offset, dark-exposure, temperature, binning, flat-filter, image-size and missing-header mismatches, integration-tally tests for CSV output, per-target and per-filter totals, missing targets, unusable exposure times and calibration frames mixed into the tree (with and without `IMAGETYP`), and regression tests from an independent adversarial review (gzipped files, HIERARCH duplicates, invalid coordinates, DMS-style sexagesimal, non-numeric exposure values).

## Honest limits

- Headers only: fitslog never looks at image data, so it cannot tell you a frame is clouded out or out of focus — only that its header is complete or not. For the same reason a file whose *data* section is truncated or corrupt but whose header is intact will scan cleanly; only files that cannot be opened as FITS at all are flagged `unreadable`.
- Range checks cover exposure time (zero or above), airmass (strictly greater than zero), RA (0 to 360 degrees) and Dec (-90 to 90 degrees). RA and Dec endpoints are inclusive, as is zero exposure. The audit never clamps or wraps a value, and retains flagged values in the log.
- `date_obs` itself is copied as written; use `date_obs_iso` for the normalised form. Only the common FITS date forms are recognised (see Output columns) — anything else is flagged `invalid_date` rather than guessed.
- One row per file, from one header (see "Which header is used" above). Multi-extension mosaics logged per-extension are out of scope.
- A subfolder that cannot be read is reported as `unreadable_folder` rather than silently skipped, but the files inside it are not logged — their headers cannot be recovered. Such a scan is a useful partial log, not a complete night.
- The alias table covers common spellings, not every observatory that ever existed. If your instrument's spelling is missing, the file shows up with empty columns — the audit's missing-field flags make that visible rather than silent.
- The WCS audit flags zero axis scales and singular or near-singular 2×2 CD or PC matrices. It flags a matrix when the absolute determinant is at most one millionth of the product of the two row lengths. It does not check larger matrices or sky accuracy.
- Calibration matching is header-truth only. It can find disagreement between sets, but it cannot detect a wrong value that was written consistently into every header, and it does not judge the image data itself.
- The ±1 °C temperature tolerance is a practical default, not a camera specification. Tighten or loosen it with `--temperature-tolerance` for your sensor and cooling behaviour.
- Calibration matching compares the distinct header values found in each folder. It does not decide whether you have *enough* darks, flats or bias frames, and a field missing from part of a set prevents that set from being called a match.
- The tally sums what the headers claim. It cannot judge whether a frame is usable — a clouded-out or out-of-focus sub counts its full exposure time. It is bookkeeping, not quality culling.
- The tally's calibration exclusion relies on `IMAGETYP`. Frames with no `IMAGETYP` are counted as lights (the report says how many), and an `IMAGETYP` value the classifier does not recognise as flat, dark or bias or as a science spelling is treated as a light frame (the report lists each distinct unrecognised value with its frame count).

## Use with an AI agent

This repo ships a [SKILL.md](SKILL.md) written to the Agent Skills open
standard. If your coding agent supports skills, point it at this repo and
it can install fitslog, run it on your FITS folders, and read the results
for you. The skill works as documented when the repo is cloned under its
real name (`fitslog`) — the standard matches a skill to its folder name.

## License

MIT — see `LICENSE`.

## Shareable HTML report

`fitslog scan ... --report-html report.html` also writes one self-contained HTML report page — the verdict, every flagged file in plain words, and the night-log summary, with the date and tool version. It has no scripts and no external resources, so it can be saved or shared as-is.
