---
name: fitslog
description: Turn a folder tree of telescope FITS files into one night-log CSV with header keywords normalised across instruments (EXPTIME/EXPOSURE/EXPT, OBJECT/TARGET/OBJNAME and more), plus an audit flagging corrupt files, missing fields, duplicated keywords and headers with no WCS. Also check whether dark, flat, flat-dark and bias frames match the lights they will calibrate, and add up integration time per target. Use when asked to build a night log, catalogue or inventory a folder of FITS files, summarise an observing night, check FITS headers for problems, verify calibration-frame compatibility, or total the exposure time collected on each target. Not for rendering FITS files as contact-sheet images (use fitspeek), converting observation times to BJD_TDB (use bjd), or cross-matching catalogues (use epochmatch).
license: MIT
compatibility: Requires Python 3.10+ and Astropy. Installing needs network access to GitHub; the tool itself runs fully offline and reads headers only.
---

# fitslog

## What this tool does

fitslog scans a folder tree of FITS files — headers only, image data is
never loaded — and writes one night-log CSV with the same columns for
every file, normalising the keyword spellings different instruments use
for the same thing. A second, optional audit CSV flags the problem
files: corrupt files, missing fields, duplicated keywords, no WCS.

Its `match` mode compares a folder of lights with folders of darks,
flats, flat-darks and bias frames, and reports field-by-field whether
the calibration frames match the frames they will calibrate.

Its `tally` mode sums the exposure time of the light frames in a
folder tree per target, with a per-filter breakdown — the integration
bookkeeping observers otherwise keep by hand.

## Install

```bash
pip install fitslog
```

From source: `pip install git+https://github.com/RakTikoo/fitslog`

This provides the `fitslog` command.

## Run

```bash
fitslog scan /data/night1 --out nightlog.csv --audit audit.csv
```

- The scan recurses all subfolders. Files ending in `.fits`, `.fit` or
  `.fts` (any case) are scanned, including compressed forms (`.fits.gz`,
  `.bz2`, `.xz`, fpack `.fits.fz`).
- `--audit` is optional; the printed summary and flagged-file list appear either way.
- One row per file appears in the night log — including corrupt files,
  which get a mostly-empty row and an audit entry. A corrupt file never
  stops the scan.

To check calibration frames:

```bash
fitslog match /data/lights --dark /data/darks --flat /data/flats --bias /data/bias
```

Each of `--dark`, `--flat`, `--flat-dark` and `--bias` may be repeated
for split folders. Every folder is recursed.

To add up integration time per target:

```bash
fitslog tally /data/night1
fitslog tally /data/night1 --out tally.csv
```

The command searches subfolders and prints the report. Optionally add
`--out tally.csv` to also write `target,filter,frames,exposure_s`.
Each target's filter subtotals precede its total row, which has a blank
filter. A missing filter is labelled `(no filter)`.

## Reading the results

The night log's columns are `file, folder, date_obs, date_obs_iso, object, filter,
exptime_s, instrument, telescope, ra_deg, dec_deg, airmass, observer,
image_type`. `folder` is relative to the folder scanned. `date_obs` is
copied as written in the header, and `date_obs_iso` beside it is the
same moment normalised to `YYYY-MM-DDTHH:MM:SS` (common FITS forms;
unparseable values leave it empty and are flagged `invalid_date`); RA/Dec come out as
decimal degrees, with sexagesimal strings converted.

For `match`, the report gives one verdict per calibration folder and
names the reference and calibration values field by field. Darks are
compared with the lights on gain (`GAIN` or `EGAIN`), offset, exposure,
temperature, binning and dimensions. Flats use the same camera fields
plus filter — every flat filter must occur among the lights — but flat
exposure is not compared with light exposure. Flat-darks are compared
with the supplied flats, including exposure; without flats, their
exposure is `NOT CHECKED` and the verdict is `INCOMPLETE`. Bias frames
use the lights' camera fields and must have 0-second exposure.
Temperature prefers `CCD-TEMP` and falls back to `SET-TEMP`; the default
tolerance is ±1 °C (`--temperature-tolerance` changes it). Missing or
non-numeric fields are reported as missing, never silently passed.
For `match`, exit code `0` means every set matched, `1` means a
mismatch or incomplete set, and `2` means the check could not run.

For `tally`, the report lists each target with its frame count and
total exposure (hours and seconds), per-filter subtotals when any
frame for the target names a filter, and a grand total. Targets are
grouped by the name exactly as written; frames naming no target are
totalled under `(no target in header)`. Frames whose `IMAGETYP` marks
them as flat, dark or bias are excluded and counted; frames with no
usable exposure time (missing, not a number, or negative) are excluded
and named; unreadable files are named. If no file carries an
`IMAGETYP`, everything is tallied as lights and the report says so.
For `tally`, exit code `0` means the tally completed (exclusions are
reported, not failures) and `2` means it could not run or write the CSV.

For `scan`, exit code `0` means the scan completed — it does **not**
mean the files were clean. The verdict is in the printed summary (`Files scanned`,
`Rows written`, `Flagged files`, top flags, then the flagged-file list)
and in the audit CSV, which has one row per flag with a `detail` column.
The flags are: `unreadable` (not openable as FITS at all), `unreadable_folder`
(a subfolder could not be read during the scan, so files inside it are
missing from the log; the folder is named in the printed summary and, with
`--audit`, as an audit row with the folder in the `folder` column and the
error in the detail column), `missing_object`,
`missing_date`, `invalid_date` (a date value
present but unparseable; `date_obs_iso` left empty), `missing_exptime`, `duplicate_keyword` (detail names the
keyword; the first value is the one logged), `no_wcs`,
`invalid_wcs` (zero axis scale or singular or near-singular 2×2 CD or PC matrix),
`impossible_value` (negative exposure, zero or negative airmass, or out-of-range RA or Dec), and
`invalid_coordinate` (that axis is left empty in the log, never filled
with raw text).

Exit code `2` means the scan itself failed — for example the path is not
a directory. The error is printed as one clean line and no output should
be trusted.

## Limits

- Headers only: fitslog cannot tell you a frame is clouded out or out of
  focus. A file whose data section is corrupt but whose header is intact
  scans cleanly; only files unopenable as FITS are flagged `unreadable`.
- The audit checks exposure time (zero or more), airmass (strictly
  greater than zero), RA (0 to 360 degrees) and Dec (-90 to 90
  degrees). RA, Dec and zero-exposure endpoints are included. Values
  outside these ranges remain in the log.
- `date_obs` is copied as written; `date_obs_iso` carries the
  normalised form, and only common FITS date forms are recognised —
  anything else is flagged `invalid_date`, never guessed.
- One row per file, from one header (the primary header, or the first
  extension header carrying a recognised keyword if the primary carries
  none). Per-extension logging of multi-extension mosaics is out of scope.
- The alias table covers common spellings, not every observatory. A
  missing spelling shows up as empty columns, made visible by the
  missing-field flags rather than silently.
- The WCS audit flags zero axis scales and singular or near-singular 2×2 CD or PC matrices. It flags a matrix when the absolute determinant is at most one millionth of the product of the two row lengths. It does not check larger matrices or sky accuracy.
- Calibration matching is header-truth only: it cannot detect a wrong
  value written consistently into every header, judge image quality, or
  decide whether enough calibration frames were taken. The ±1 °C
  temperature tolerance is a practical default, not a camera spec.
- The tally is header-truth only too: it sums the exposure times the
  headers claim and cannot judge whether a frame is usable — a
  clouded-out sub counts in full. It is bookkeeping, not quality
  culling. Its calibration exclusion relies on `IMAGETYP`; frames
  without one are counted as lights, as the report states.
