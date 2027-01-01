"""Core scanning logic for fitslog.

Reads FITS *headers only* (image data is never loaded) from every FITS file
under a directory tree and normalises the handful of keywords a night log
needs into one fixed set of columns, even though every observatory /
instrument / capture program spells those keywords differently.

THE ALIAS TABLE lives in ``ALIASES`` below -- it is the single documented
place where keyword spellings are mapped to normalised columns.  Lookup is
case-insensitive and the first alias in each list that is present (and
non-empty) wins.
"""

from __future__ import annotations

import csv
import math
import os
import re
import warnings
from collections import Counter
from datetime import datetime
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

from astropy.io import fits

__all__ = [
    "ALIASES",
    "COLUMNS",
    "AUDIT_COLUMNS",
    "FLAG_UNREADABLE",
    "FLAG_UNREADABLE_FOLDER",
    "FLAG_MISSING_OBJECT",
    "FLAG_MISSING_DATE",
    "FLAG_INVALID_DATE",
    "FLAG_MISSING_EXPTIME",
    "FLAG_DUPLICATE_KEYWORD",
    "FLAG_NO_WCS",
    "FLAG_INVALID_WCS",
    "FLAG_INVALID_COORDINATE",
    "FLAG_IMPOSSIBLE_VALUE",
    "TEMPERATURE_TOLERANCE_C",
    "CalibrationProfile",
    "CalibrationSetResult",
    "read_calibration_profile",
    "check_calibration_sets",
    "format_calibration_report",
    "TargetTally",
    "TallyResult",
    "tally_directory",
    "format_tally_report",
    "scan_directory",
    "write_log_csv",
    "write_audit_csv",
    "summarise",
]

# ---------------------------------------------------------------------------
# THE ALIAS TABLE.
#
# Normalised column -> FITS keywords to try, in priority order.
# Every observatory spells these differently; add new spellings here and
# nowhere else.  Matching is case-insensitive.
# ---------------------------------------------------------------------------
ALIASES = {
    "date_obs":   ["DATE-OBS", "DATE_OBS"],
    "object":     ["OBJECT", "TARGET", "OBJNAME"],
    "filter":     ["FILTER", "FILTER1", "FILTER2", "FILTNAME"],
    "exptime":    ["EXPTIME", "EXPOSURE", "EXPT"],
    "instrument": ["INSTRUME", "INSTRUMENT"],
    "telescope":  ["TELESCOP", "TELESCOPE"],
    "ra":         ["RA", "OBJRA", "RA_OBJ"],
    "dec":        ["DEC", "OBJDEC", "DEC_OBJ"],
    "airmass":    ["AIRMASS"],
    "observer":   ["OBSERVER", "OBSERV"],
    "imagetyp":   ["IMAGETYP"],
}

COLUMNS = [
    "file", "folder", "date_obs", "date_obs_iso", "object", "filter", "exptime_s",
    "instrument", "telescope", "ra_deg", "dec_deg", "airmass",
    "observer", "image_type",
]

AUDIT_COLUMNS = ["file", "folder", "flag", "detail"]

FLAG_UNREADABLE = "unreadable"
FLAG_UNREADABLE_FOLDER = "unreadable_folder"
FLAG_MISSING_OBJECT = "missing_object"
FLAG_MISSING_DATE = "missing_date"
FLAG_INVALID_DATE = "invalid_date"
FLAG_MISSING_EXPTIME = "missing_exptime"
FLAG_DUPLICATE_KEYWORD = "duplicate_keyword"
FLAG_NO_WCS = "no_wcs"
FLAG_INVALID_WCS = "invalid_wcs"
FLAG_INVALID_COORDINATE = "invalid_coordinate"
FLAG_IMPOSSIBLE_VALUE = "impossible_value"

FITS_SUFFIXES = {".fits", ".fit", ".fts"}

# Trailing wrappers stripped (one layer) before the suffix check, so the
# very common compressed forms (``name.fits.gz`` etc.) are discovered too.
# Astropy opens gzip/bzip2/xz-compressed FITS transparently.  ``.fz`` is
# the fpack tile-compression suffix (``name.fits.fz``), also read by
# Astropy directly.
_WRAPPER_SUFFIXES = (".gz", ".bz2", ".xz", ".fz")


def _is_fits_filename(name):
    """True if *name* names a FITS file, incl. compressed wrappers."""
    n = name.lower()
    for wrapper in _WRAPPER_SUFFIXES:
        if n.endswith(wrapper):
            n = n[: -len(wrapper)]
            break
    return any(n.endswith(suffix) for suffix in FITS_SUFFIXES)

# Keywords that legitimately repeat in a header and are never "duplicates".
_REPEATABLE = {"", "COMMENT", "HISTORY", "HIERARCH", "CONTINUE"}


# ---------------------------------------------------------------------------
# Value helpers
# ---------------------------------------------------------------------------

def _sexagesimal_to_float(text):
    """Convert '12:34:56.7' / '12 34 56.7' / '12h34m56.7s' to a float.

    The result is in units of the first component (hours for RA, degrees
    for Dec).  A leading '-' applies to the whole value, as FITS Dec
    strings require.
    """
    s = str(text).strip()
    sign = -1.0 if s.startswith("-") else 1.0
    s = s.lstrip("+-").strip()
    s = s.replace("°", ":")
    # Unit letters / symbols used as component separators: hours or
    # degrees first (h/d), then minutes (m or '), then seconds (s or ").
    s = re.sub(r"[hHdD]", ":", s)
    s = re.sub(r"[mM'′]", ":", s)
    s = re.sub(r"[sS\"″]", "", s)
    parts = [p for p in re.split(r"[:\s]+", s) if p]
    if not parts:
        raise ValueError("empty sexagesimal value")
    if len(parts) > 3:
        raise ValueError("too many sexagesimal components")
    total = 0.0
    weight = 1.0
    for part in parts:
        total += float(part) * weight
        weight /= 60.0
    return sign * total


def _looks_sexagesimal(text):
    s = str(text).strip()
    if any(ch in s for ch in ":hH°dD'\"′″mMsS"):
        # 'm'/'s' alone could appear in a plain word, but a coordinate
        # value that is a plain word is unparseable either way, so
        # treating it as a sexagesimal attempt (and failing) is fine.
        return True
    # '12 34 56' style: more than one numeric component separated by spaces.
    return len([p for p in re.split(r"\s+", s) if p]) > 1


def ra_to_degrees(value):
    """RA value (degrees number, or sexagesimal hours string) -> degrees."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("boolean is not a coordinate")
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        s = str(value).strip()
        if not s:
            return None
        if _looks_sexagesimal(s):
            result = _sexagesimal_to_float(s) * 15.0
        else:
            result = float(s)
    if not math.isfinite(result):
        raise ValueError("non-finite coordinate")
    return result


def dec_to_degrees(value):
    """Dec value (degrees number, or sexagesimal degrees string) -> degrees."""
    if value is None:
        return None
    if isinstance(value, bool):
        raise ValueError("boolean is not a coordinate")
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        s = str(value).strip()
        if not s:
            return None
        if _looks_sexagesimal(s):
            result = _sexagesimal_to_float(s)
        else:
            result = float(s)
    if not math.isfinite(result):
        raise ValueError("non-finite coordinate")
    return result


def _fmt_number(value):
    if value is None:
        return ""
    s = f"{float(value):.8f}".rstrip("0").rstrip(".")
    return s if s not in ("", "-0") else "0"


def _clean_str(value):
    if value is None:
        return ""
    return str(value).strip()


def classify_image_type(raw):
    """Map an IMAGETYP value to science/flat/dark/bias when recognisable."""
    v = _clean_str(raw).lower()
    if not v:
        return ""
    if "flat" in v:
        return "flat"
    if "dark" in v:
        return "dark"
    if "bias" in v or "zero" in v:
        return "bias"
    if any(word in v for word in ("object", "science", "light", "sky", "target")):
        return "science"
    return v


# ---------------------------------------------------------------------------
# Header handling
# ---------------------------------------------------------------------------

def _header_map(header):
    """Upper-case keyword -> first value, from the header's raw cards."""
    mapping = {}
    for card in header.cards:
        key = (card.keyword or "").upper()
        if key and key not in mapping:
            mapping[key] = card.value
    return mapping


def _is_hierarch_card(card):
    # Astropy exposes HIERARCH cards with the long key as ``card.keyword``
    # (e.g. "ESO DET CHIP", or "INSTRUMENT" for >8-char keywords), never
    # the literal string "HIERARCH" -- the exemption in _REPEATABLE would
    # therefore never fire.  The card's hierarch flag is the real signal.
    return bool(getattr(card, "_hierarch", False))


def _duplicate_keywords(header):
    counts = Counter(
        (card.keyword or "").upper()
        for card in header.cards
        if (card.keyword or "").upper() not in _REPEATABLE
        and not _is_hierarch_card(card)
    )
    return sorted(k for k, n in counts.items() if n > 1)


def _first(mapping, normalised_name):
    for keyword in ALIASES[normalised_name]:
        if keyword in mapping:
            value = mapping[keyword]
            if value is not None and _clean_str(value) != "":
                return value
    return None


def _header_score(mapping):
    return sum(1 for name in ALIASES if _first(mapping, name) is not None)


def _choose_header(hdul):
    """Pick the header to log.

    The primary header wins whenever it carries any recognised keyword.
    If it carries none (e.g. a bare primary in front of the real header),
    the first extension header that carries any recognised keyword is
    used instead.  If no header carries anything, the primary is used
    (and the file will be flagged for its missing fields).
    """
    primary = hdul[0].header
    primary_map = _header_map(primary)
    if _header_score(primary_map) > 0 or len(hdul) == 1:
        return primary, primary_map
    for hdu in hdul[1:]:
        mapping = _header_map(hdu.header)
        if _header_score(mapping) > 0:
            return hdu.header, mapping
    return primary, primary_map


_WCS_MATRIX_RE = re.compile(r"^(?:CD|PC)(?:\d+_\d+|\d{6})$")


def _wcs_problem(mapping):
    """Report zero axis scales and singular or near-singular 2x2 matrices."""
    for key in ("CDELT1", "CDELT2"):
        if _as_float(mapping.get(key)) == 0:
            return f"{key} is 0"

    for prefix in ("CD", "PC"):
        keys = [k for k in mapping if k.startswith(prefix) and _WCS_MATRIX_RE.match(k)]
        if not keys:
            continue
        # FITS defaults omitted CD entries to zero and PC to the identity.
        # A 2x2 submatrix alone cannot tell us if a larger matrix is singular.
        entries = {}
        for key in keys:
            suffix = key[2:]
            i, j = suffix.split("_") if "_" in suffix else (suffix[:3], suffix[3:])
            index = (int(i), int(j))
            value = _as_float(mapping[key])
            if value is None or index in entries or not all(n in (1, 2) for n in index):
                break
            entries[index] = Fraction(value)
        else:
            diagonal = 1 if prefix == "PC" else 0
            a, d = entries.get((1, 1), diagonal), entries.get((2, 2), diagonal)
            b, c = entries.get((1, 2), 0), entries.get((2, 1), 0)
            det = a * d - b * c
            if det == 0:
                return f"{prefix} matrix determinant is 0"
            # Square |det| <= 1e-6 * |row1| * |row2| to keep Fraction arithmetic exact.
            if (1_000_000 * det) ** 2 <= (a * a + b * b) * (c * c + d * d):
                return f"{prefix} matrix is near-singular"
    return None


def _has_wcs(mapping):
    keys = set(mapping)
    if "CDELT1" in keys or "CDELT2" in keys:
        return True
    # Modern CDi_j / PCi_j, plus the legacy IRAF CD001001 / PC001001
    # packed forms.  Anchored so unrelated CD*/PC* keywords (e.g. a
    # hypothetical CDS_1) do not count as a WCS matrix.
    return any(_WCS_MATRIX_RE.match(k) for k in keys)


def _as_float(value):
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        result = float(value)
    else:
        try:
            result = float(str(value).strip())
        except (TypeError, ValueError):
            return None
    # 'nan'/'inf' strings parse as floats but are not usable numbers:
    # treat them as absent so the missing-field flag fires.
    return result if math.isfinite(result) else None


# ---------------------------------------------------------------------------
# Calibration matching
# ---------------------------------------------------------------------------

#: Actual sensor temperatures rarely sit exactly on the set point.  A
#: calibration frame counts as temperature-matched when it is within this
#: many degrees Celsius of a light frame's temperature.
TEMPERATURE_TOLERANCE_C = 1.0

# Calibration-only keyword spellings.  These do not alter the night-log
# alias table above: they are the spellings consulted when comparing one
# folder of frames against another.
CALIBRATION_FIELD_ALIASES = {
    "gain": ["GAIN", "EGAIN"],
    "offset": ["OFFSET"],
    "exposure": ALIASES["exptime"],
    # Prefer an actual sensor reading; fall back to the requested set point.
    "temperature": ["CCD-TEMP", "CCDTEMP", "SET-TEMP", "SETTEMP"],
    "filter": ALIASES["filter"],
}

_CALIBRATION_FIELDS = [
    "gain", "offset", "exposure", "temperature", "binning", "filter",
    "dimensions",
]

_FIELD_LABELS = {
    "gain": "Gain",
    "offset": "Offset",
    "exposure": "Exposure",
    "temperature": "Temperature",
    "binning": "Binning",
    "filter": "Filter",
    "dimensions": "Dimensions",
}

_KIND_WORDS = {
    "light": ("light", "lights"),
    "dark": ("dark", "darks"),
    "flat": ("flat", "flats"),
    "flat-dark": ("flat-dark", "flat-darks"),
    "bias": ("bias frame", "bias frames"),
}


def _first_keyword(mapping, keywords):
    for keyword in keywords:
        if keyword in mapping:
            value = mapping[keyword]
            if value is not None and _clean_str(value) != "":
                return value
    return None


def _whole_number(value):
    number = _as_float(value)
    if number is None or not float(number).is_integer():
        return None
    return int(number)


def _image_dimensions(hdul, chosen_header):
    """First usable 2-D image size, preferring the chosen header."""
    headers = []
    for hdu in hdul:
        if hdu.header is chosen_header:
            headers.insert(0, hdu.header)
        else:
            headers.append(hdu.header)
    for header in headers:
        mapping = _header_map(header)
        if (_whole_number(mapping.get("NAXIS")) or 0) < 2:
            continue
        width = _whole_number(mapping.get("NAXIS1"))
        height = _whole_number(mapping.get("NAXIS2"))
        if width and height and width > 0 and height > 0:
            return (width, height)
    return None


def _choose_calibration_header(hdul):
    """Pick the header carrying the calibration fields.

    Mirrors ``_choose_header``: the primary wins whenever it carries any
    calibration field; otherwise the first extension carrying one is
    used.  Image dimensions are looked up across all headers separately,
    so they do not influence this choice.
    """
    def score(mapping):
        total = 0
        for keywords in CALIBRATION_FIELD_ALIASES.values():
            total += any(keyword in mapping for keyword in keywords)
        total += any(key in mapping for key in ("XBINNING", "YBINNING"))
        return total

    primary = hdul[0].header
    primary_map = _header_map(primary)
    if score(primary_map) > 0 or len(hdul) == 1:
        return primary, primary_map
    for hdu in hdul[1:]:
        mapping = _header_map(hdu.header)
        if score(mapping) > 0:
            return hdu.header, mapping
    return primary, primary_map


def _calibration_values(hdul, header, mapping):
    values = {}

    for name in ("gain", "offset", "exposure", "temperature"):
        raw = _first_keyword(mapping, CALIBRATION_FIELD_ALIASES[name])
        values[name] = _as_float(raw)

    raw_filter = _first_keyword(mapping, CALIBRATION_FIELD_ALIASES["filter"])
    values["filter"] = _clean_str(raw_filter) or None

    xbin = _whole_number(mapping.get("XBINNING"))
    ybin = _whole_number(mapping.get("YBINNING"))
    values["binning"] = (
        (xbin, ybin) if xbin is not None and ybin is not None else None
    )
    values["dimensions"] = _image_dimensions(hdul, header)
    return values


@dataclass
class CalibrationProfile:
    """The distinct calibration-relevant header values found in a folder."""

    kind: str
    path: Path
    file_count: int = 0
    values: dict = field(
        default_factory=lambda: {name: [] for name in _CALIBRATION_FIELDS}
    )
    missing_counts: Counter = field(default_factory=Counter)
    unreadable: list = field(default_factory=list)

    @property
    def readable_count(self):
        return self.file_count - len(self.unreadable)

    def _add_value(self, name, value):
        if value is None:
            self.missing_counts[name] += 1
            return
        key = value.casefold() if name == "filter" else value
        existing = {
            item.casefold() if name == "filter" else item
            for item in self.values[name]
        }
        if key not in existing:
            self.values[name].append(value)


@dataclass
class CalibrationSetResult:
    """One calibration folder's verdict against its reference frames."""

    kind: str
    path: Path
    file_count: int
    verdict: str
    lines: list
    issues: list


def read_calibration_profile(root, kind):
    """Read calibration-relevant headers from every FITS file under *root*."""
    root = Path(root)
    profile = CalibrationProfile(kind=kind, path=root)
    for path in find_fits_files(root):
        profile.file_count += 1
        try:
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                with fits.open(path, memmap=False) as hdul:
                    header, mapping = _choose_calibration_header(hdul)
                    values = _calibration_values(hdul, header, mapping)
        except Exception as exc:  # report it as part of the set, never crash
            profile.unreadable.append(
                f"{path.name}: {type(exc).__name__}: {exc}"[:200]
            )
            continue
        for name in _CALIBRATION_FIELDS:
            profile._add_value(name, values[name])
    return profile


def _format_calibration_value(name, value):
    if name in ("gain", "offset"):
        return _fmt_number(value)
    if name == "exposure":
        return f"{_fmt_number(value)} s"
    if name == "temperature":
        return f"{_fmt_number(value)} °C"
    if name in ("binning", "dimensions"):
        return "x".join(str(part) for part in value)
    return str(value)


def _format_calibration_values(name, values):
    return ", ".join(_format_calibration_value(name, value) for value in values)


def _values_match(name, reference_values, calibration_values, tolerance):
    if name == "temperature":
        return all(
            any(abs(value - reference) <= tolerance for reference in reference_values)
            for value in calibration_values
        )
    if name == "filter":
        reference_keys = {value.casefold() for value in reference_values}
        return all(value.casefold() in reference_keys for value in calibration_values)
    return all(value in reference_values for value in calibration_values)


def _missing_issue(profile, name, *, reference=False):
    count = profile.missing_counts[name]
    if not count or not profile.readable_count:
        return None
    label = _FIELD_LABELS[name]
    _singular, plural = _KIND_WORDS[profile.kind]
    if not profile.values[name]:
        owner = "reference lights" if reference and profile.kind == "light" else plural
        return f"{label}: missing from {owner}"
    return (
        f"{label}: missing or not numeric in {count} of "
        f"{profile.readable_count} {plural}"
    )


def _compare_field(
    lines,
    issues,
    name,
    reference,
    calibration,
    tolerance,
    *,
    reference_name=None,
):
    label = _FIELD_LABELS[name]
    reference_values = reference.values[name]
    calibration_values = calibration.values[name]
    _ref_singular, ref_plural = _KIND_WORDS[reference.kind]
    _cal_singular, cal_plural = _KIND_WORDS[calibration.kind]
    ref_label = reference_name or ref_plural
    field_issues = []

    for profile, is_reference in ((reference, True), (calibration, False)):
        issue = _missing_issue(profile, name, reference=is_reference)
        if issue:
            field_issues.append(issue)

    if reference_values and calibration_values:
        matched = _values_match(
            name, reference_values, calibration_values, tolerance
        )
        detail = (
            f"{ref_label} {_format_calibration_values(name, reference_values)}; "
            f"{cal_plural} {_format_calibration_values(name, calibration_values)}"
        )
        if name == "temperature":
            state = "within" if matched else "outside"
            detail += f" ({state} ±{_fmt_number(tolerance)} °C)"
        if not matched:
            field_issues.append(f"{label}: MISMATCH — {detail}")
        elif not field_issues:
            lines.append(f"{label}: MATCH — {detail}")
            return
    elif not field_issues:
        field_issues.append(f"{label}: could not be compared")

    lines.extend(field_issues)
    issues.extend(field_issues)


def _compare_bias_exposure(lines, issues, calibration):
    name = "exposure"
    label = _FIELD_LABELS[name]
    values = calibration.values[name]
    field_issues = []
    issue = _missing_issue(calibration, name)
    if issue:
        field_issues.append(issue)
    if values:
        detail = (
            "bias exposure must be 0 s; bias frames "
            f"{_format_calibration_values(name, values)}"
        )
        if any(value != 0 for value in values):
            field_issues.append(f"{label}: MISMATCH — {detail}")
        elif not field_issues:
            lines.append(f"{label}: MATCH — {detail}")
            return
    elif not field_issues:
        field_issues.append(f"{label}: could not be compared")
    lines.extend(field_issues)
    issues.extend(field_issues)


def _combined_flat_profile(profiles):
    if not profiles:
        return None
    combined = CalibrationProfile(kind="flat", path=profiles[0].path)
    combined.file_count = sum(profile.file_count for profile in profiles)
    combined.unreadable = [
        item for profile in profiles for item in profile.unreadable
    ]
    for profile in profiles:
        combined.missing_counts.update(profile.missing_counts)
        for name in _CALIBRATION_FIELDS:
            for value in profile.values[name]:
                combined._add_value(name, value)
    return combined


def _result_for_set(calibration, reference, flat_reference, tolerance):
    lines = []
    issues = []

    if calibration.file_count == 0:
        issue = "No FITS files found in this folder"
        lines.append(issue)
        issues.append(issue)
    if calibration.unreadable:
        issue = "Unreadable files: " + "; ".join(calibration.unreadable)
        lines.append(issue)
        issues.append(issue)

    incomplete = False
    if calibration.kind == "flat-dark":
        if flat_reference is not None:
            effective_reference = flat_reference
            lines.append("Reference: flats")
        else:
            effective_reference = reference
            incomplete = True
            lines.append("Reference: lights (no flat set supplied)")
    else:
        effective_reference = reference

    # Camera-wide fields use the lights for every set except flat-darks,
    # whose natural reference is the flats they will calibrate.
    for name in ("gain", "offset", "temperature", "binning", "dimensions"):
        _compare_field(
            lines, issues, name, effective_reference, calibration, tolerance
        )

    if calibration.kind == "dark":
        _compare_field(
            lines, issues, "exposure", reference, calibration, tolerance
        )
    elif calibration.kind == "flat":
        _compare_field(
            lines, issues, "filter", reference, calibration, tolerance
        )
    elif calibration.kind == "flat-dark":
        if flat_reference is not None:
            _compare_field(
                lines,
                issues,
                "exposure",
                flat_reference,
                calibration,
                tolerance,
                reference_name="flats",
            )
        else:
            issue = "Exposure: NOT CHECKED — no flat set was supplied"
            lines.append(issue)
    elif calibration.kind == "bias":
        _compare_bias_exposure(lines, issues, calibration)

    if issues:
        verdict = "MISMATCH"
    elif incomplete:
        verdict = "INCOMPLETE"
    else:
        verdict = "MATCH"
    return CalibrationSetResult(
        kind=calibration.kind,
        path=calibration.path,
        file_count=calibration.file_count,
        verdict=verdict,
        lines=lines,
        issues=issues,
    )


def check_calibration_sets(lights_root, calibration_sets, tolerance=None):
    """Compare calibration folders against a folder of lights.

    *calibration_sets* is an iterable of ``(kind, root)`` pairs, where kind
    is one of ``dark``, ``flat``, ``flat-dark`` or ``bias``.  Returns
    ``(light_profile, [CalibrationSetResult, ...])``.
    """
    if tolerance is None:
        tolerance = TEMPERATURE_TOLERANCE_C
    tolerance = float(tolerance)
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError("temperature tolerance must be a finite number >= 0")

    lights = read_calibration_profile(lights_root, "light")
    profiles = []
    for kind, root in calibration_sets:
        normalised = str(kind).strip().lower().replace("_", "-")
        if normalised == "dark-flat":
            normalised = "flat-dark"
        if normalised not in ("dark", "flat", "flat-dark", "bias"):
            raise ValueError(f"unknown calibration set kind: {kind}")
        profiles.append(read_calibration_profile(root, normalised))

    flat_reference = _combined_flat_profile(
        [profile for profile in profiles if profile.kind == "flat"]
    )
    results = [
        _result_for_set(profile, lights, flat_reference, tolerance)
        for profile in profiles
    ]
    return lights, results


def format_calibration_report(lights, results, tolerance=None):
    """Plain-text calibration-match report, in fitslog's summary style."""
    if tolerance is None:
        tolerance = TEMPERATURE_TOLERANCE_C
    lines = [
        "Calibration match report",
        f"Lights: {lights.path} "
        f"({lights.file_count} file{'s' if lights.file_count != 1 else ''})",
        f"Temperature tolerance: ±{_fmt_number(tolerance)} °C",
    ]
    if lights.file_count == 0:
        lines.append("Lights: no FITS files found")
    if lights.unreadable:
        lines.append("Lights unreadable files: " + "; ".join(lights.unreadable))

    for result in results:
        lines.append("")
        _singular, plural = _KIND_WORDS[result.kind]
        lines.append(
            f"{plural.upper()} {result.path} "
            f"({result.file_count} file{'s' if result.file_count != 1 else ''}): "
            f"{result.verdict}"
        )
        lines.extend(f"  {line}" for line in result.lines)

    matches = sum(result.verdict == "MATCH" for result in results)
    mismatches = sum(result.verdict == "MISMATCH" for result in results)
    incomplete = sum(result.verdict == "INCOMPLETE" for result in results)
    lines.append("")
    summary = (
        f"Summary: {len(results)} calibration "
        f"set{'s' if len(results) != 1 else ''} checked: "
        f"{matches} match, {mismatches} mismatch"
    )
    if incomplete:
        summary += f", {incomplete} incomplete"
    lines.append(summary)
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Integration tally
# ---------------------------------------------------------------------------

#: Group label for frames whose header names no target.  Such frames are
#: totalled under this label, never merged into a named target.
NO_TARGET_LABEL = "(no target in header)"

#: Filter subtotal label for frames with no filter keyword.  Used only
#: when other frames for the same target do name a filter, so the
#: subtotals still add up to the target total.
NO_FILTER_LABEL = "(no filter)"

# Image types (as normalised by ``classify_image_type``) that are
# calibration frames, not lights, for tally purposes.
_CALIBRATION_IMAGE_TYPES = ("flat", "dark", "bias")


@dataclass
class FilterTally:
    """Exposure subtotal for one filter within one target."""

    filter: str
    frames: int = 0
    seconds: float = 0.0


@dataclass
class TargetTally:
    """Exposure total for one target, with per-filter subtotals."""

    target: str
    frames: int = 0
    seconds: float = 0.0
    filters: dict = field(default_factory=dict)

    def _add(self, filter_name, seconds):
        self.frames += 1
        self.seconds += seconds
        subtotal = self.filters.get(filter_name)
        if subtotal is None:
            subtotal = self.filters[filter_name] = FilterTally(
                filter=filter_name
            )
        subtotal.frames += 1
        subtotal.seconds += seconds


@dataclass
class TallyResult:
    """One folder tree's integration tally."""

    path: Path
    file_count: int = 0
    targets: list = field(default_factory=list)
    tallied_frames: int = 0
    total_seconds: float = 0.0
    excluded_no_exptime: list = field(default_factory=list)
    excluded_calibration: int = 0
    unreadable: list = field(default_factory=list)
    imagetyp_seen: bool = False
    untyped_tallied: int = 0
    unrecognised_imagetypes: dict = field(default_factory=dict)


def _tally_one(path):
    """The header facts the tally needs from one file.  Raises if unreadable."""
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        with fits.open(path, memmap=False) as hdul:
            _header, mapping = _choose_header(hdul)
    return {
        "target": _clean_str(_first(mapping, "object")),
        "filter": _clean_str(_first(mapping, "filter")),
        "exptime": _as_float(_first(mapping, "exptime")),
        "image_type": classify_image_type(_first(mapping, "imagetyp")),
        "imagetyp_present": _first(mapping, "imagetyp") is not None,
    }


def tally_directory(root):
    """Sum exposure time per target over every FITS file under *root*.

    Frames whose IMAGETYP marks them as calibration (flat, dark or bias)
    are excluded and counted.  Frames with no usable exposure time
    (missing, not a number, or negative) are excluded and named.
    Unreadable files are named.  Nothing is dropped silently.
    """
    root = Path(root)
    result = TallyResult(path=root)
    groups = {}
    for path in find_fits_files(root):
        result.file_count += 1
        display = os.path.relpath(path, root)
        try:
            facts = _tally_one(path)
        except Exception as exc:  # corrupt / unreadable: name it, never crash
            result.unreadable.append(
                f"{display}: {type(exc).__name__}: {exc}"[:200]
            )
            continue
        if facts["imagetyp_present"]:
            result.imagetyp_seen = True
        if facts["image_type"] in _CALIBRATION_IMAGE_TYPES:
            result.excluded_calibration += 1
            continue
        exptime = facts["exptime"]
        if exptime is None or exptime < 0:
            result.excluded_no_exptime.append(display)
            continue
        group = groups.get(facts["target"])
        if group is None:
            group = groups[facts["target"]] = TargetTally(
                target=facts["target"]
            )
        group._add(facts["filter"], exptime)
        result.tallied_frames += 1
        result.total_seconds += exptime
        if not facts["imagetyp_present"]:
            result.untyped_tallied += 1
        elif facts["image_type"] not in ("", "science"):
            counts = result.unrecognised_imagetypes
            counts[facts["image_type"]] = counts.get(facts["image_type"], 0) + 1
    result.targets = sorted(
        groups.values(), key=lambda group: (-group.seconds, group.target)
    )
    return result


def _format_exposure_total(seconds):
    return f"{seconds / 3600.0:.2f} h ({_fmt_number(seconds)} s)"


def _frame_word(count):
    return "frame" if count == 1 else "frames"


def _sorted_filters(group):
    return sorted(
        group.filters.values(),
        key=lambda subtotal: (-subtotal.seconds, subtotal.filter),
    )


def write_tally_csv(result, out_path):
    """Write filter subtotals followed by a total with a blank filter per target."""
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["target", "filter", "frames", "exposure_s"])
        for group in result.targets:
            name = group.target or NO_TARGET_LABEL
            for subtotal in _sorted_filters(group):
                writer.writerow([
                    name, subtotal.filter or NO_FILTER_LABEL,
                    subtotal.frames, _fmt_number(subtotal.seconds),
                ])
            writer.writerow([name, "", group.frames, _fmt_number(group.seconds)])


def format_tally_report(result):
    """Plain-text integration tally, in fitslog's summary style."""
    lines = [
        "Integration tally",
        f"Folder: {result.path} "
        f"({result.file_count} file{'s' if result.file_count != 1 else ''})",
        "",
    ]
    for group in result.targets:
        name = group.target or NO_TARGET_LABEL
        lines.append(
            f"{name}: {group.frames} {_frame_word(group.frames)}, "
            f"{_format_exposure_total(group.seconds)}"
        )
        if any(subtotal.filter for subtotal in group.filters.values()):
            for subtotal in _sorted_filters(group):
                label = subtotal.filter or NO_FILTER_LABEL
                lines.append(
                    f"  {label}: {subtotal.frames} "
                    f"{_frame_word(subtotal.frames)}, "
                    f"{_format_exposure_total(subtotal.seconds)}"
                )
    if result.targets:
        lines.append("")
    lines.append(
        f"Grand total: {result.tallied_frames} "
        f"{_frame_word(result.tallied_frames)}, "
        f"{_format_exposure_total(result.total_seconds)}"
    )
    if result.excluded_no_exptime:
        lines.append(
            f"Excluded (no usable exposure time): "
            f"{len(result.excluded_no_exptime)} "
            f"{_frame_word(len(result.excluded_no_exptime))}: "
            + ", ".join(result.excluded_no_exptime)
        )
    if result.excluded_calibration:
        lines.append(
            "Excluded calibration frames (IMAGETYP flat, dark or bias): "
            f"{result.excluded_calibration}"
        )
    if result.unrecognised_imagetypes:
        listed = ", ".join(
            f"{value} ({count} {_frame_word(count)})"
            for value, count in sorted(result.unrecognised_imagetypes.items())
        )
        lines.append(
            "Unrecognised IMAGETYP values counted as light: " + listed
        )
    if result.unreadable:
        lines.append("Unreadable files: " + "; ".join(result.unreadable))
    if not result.imagetyp_seen:
        lines.append(
            "Note: no IMAGETYP headers found — every frame was tallied "
            "as a light frame."
        )
    elif result.untyped_tallied:
        verb = "was" if result.untyped_tallied == 1 else "were"
        lines.append(
            f"Note: {result.untyped_tallied} tallied "
            f"{_frame_word(result.untyped_tallied)} had no IMAGETYP and "
            f"{verb} counted as light frames."
        )
    return "\n".join(lines)



# Common FITS DATE-OBS forms: date-only, or date + time separated by "T"
# or a space, with optional fractional seconds.
_DATE_OBS_RE = re.compile(
    r"^(\d{4})-(\d{2})-(\d{2})"
    r"(?:[T ](\d{2}):(\d{2}):(\d{2})(?:\.\d+)?)?$"
)


def normalise_date_obs(value):
    """Return *value* as ``YYYY-MM-DDTHH:MM:SS``, or ``""`` if unparseable.

    Accepts the common FITS forms: ``2024-03-01``, ``2024-03-01 12:30:00``
    and ``2024-03-01T12:30:00.5`` (fractional seconds are dropped; a
    date-only value is taken as midnight).  Anything else -- including
    impossible dates such as ``2024-13-40`` -- returns ``""`` so the
    caller can flag it instead of guessing.
    """
    match = _DATE_OBS_RE.match(value.strip()) if value else None
    if not match:
        return ""
    year, month, day, hour, minute, second = match.groups()
    try:
        moment = datetime(
            int(year), int(month), int(day),
            int(hour or 0), int(minute or 0), int(second or 0),
        )
    except ValueError:
        return ""
    return moment.strftime("%Y-%m-%dT%H:%M:%S")


# ---------------------------------------------------------------------------
# Scanning
# ---------------------------------------------------------------------------

def _scan_one(path, root):
    """Return (row_dict, [audit_dict, ...]) for one file.  Never raises."""
    rel_folder = os.path.relpath(path.parent, root)
    folder = "" if rel_folder == "." else rel_folder
    row = {col: "" for col in COLUMNS}
    row["file"] = path.name
    row["folder"] = folder
    audits = []

    def flag(name, detail=""):
        audits.append(
            {"file": path.name, "folder": folder, "flag": name, "detail": detail}
        )

    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            with fits.open(path, memmap=False) as hdul:
                header, mapping = _choose_header(hdul)
                duplicates = _duplicate_keywords(header)
    except Exception as exc:  # corrupt / unreadable: audit it, never crash
        flag(FLAG_UNREADABLE, f"{type(exc).__name__}: {exc}"[:200])
        return row, audits

    row["date_obs"] = _clean_str(_first(mapping, "date_obs"))
    row["date_obs_iso"] = normalise_date_obs(row["date_obs"])
    if row["date_obs"] and not row["date_obs_iso"]:
        flag(FLAG_INVALID_DATE, f"DATE-OBS: {row['date_obs']}")
    row["object"] = _clean_str(_first(mapping, "object"))
    row["filter"] = _clean_str(_first(mapping, "filter"))
    row["instrument"] = _clean_str(_first(mapping, "instrument"))
    row["telescope"] = _clean_str(_first(mapping, "telescope"))
    row["observer"] = _clean_str(_first(mapping, "observer"))
    row["image_type"] = classify_image_type(_first(mapping, "imagetyp"))

    exptime = _as_float(_first(mapping, "exptime"))
    row["exptime_s"] = _fmt_number(exptime)
    airmass = _as_float(_first(mapping, "airmass"))
    row["airmass"] = _fmt_number(airmass)

    # An unparseable coordinate must not leak raw text into the numeric
    # ra_deg/dec_deg columns (that silently corrupts a sorted log); the
    # column is left empty and the file is flagged instead.
    ra_raw = _first(mapping, "ra")
    try:
        ra = ra_to_degrees(ra_raw)
        row["ra_deg"] = _fmt_number(ra)
        if ra is not None and not 0 <= ra <= 360:
            flag(FLAG_IMPOSSIBLE_VALUE, f"RA: {ra} degrees outside 0 to 360")
    except (TypeError, ValueError):
        row["ra_deg"] = ""
        if ra_raw is not None:
            flag(FLAG_INVALID_COORDINATE, f"RA: {_clean_str(ra_raw)}")
    dec_raw = _first(mapping, "dec")
    try:
        dec = dec_to_degrees(dec_raw)
        row["dec_deg"] = _fmt_number(dec)
        if dec is not None and not -90 <= dec <= 90:
            flag(FLAG_IMPOSSIBLE_VALUE, f"DEC: {dec} degrees outside -90 to 90")
    except (TypeError, ValueError):
        row["dec_deg"] = ""
        if dec_raw is not None:
            flag(FLAG_INVALID_COORDINATE, f"DEC: {_clean_str(dec_raw)}")

    if not row["object"]:
        flag(FLAG_MISSING_OBJECT)
    if not row["date_obs"]:
        flag(FLAG_MISSING_DATE)
    if exptime is None:
        flag(FLAG_MISSING_EXPTIME)
    elif exptime < 0:
        flag(FLAG_IMPOSSIBLE_VALUE, f"EXPTIME: {exptime} seconds below zero")
    if airmass is not None and airmass <= 0:
        flag(FLAG_IMPOSSIBLE_VALUE, f"AIRMASS: {airmass} must be greater than zero")
    if duplicates:
        flag(FLAG_DUPLICATE_KEYWORD, ", ".join(duplicates))
    if not _has_wcs(mapping):
        flag(FLAG_NO_WCS)
    elif problem := _wcs_problem(mapping):
        flag(FLAG_INVALID_WCS, problem)

    return row, audits


def find_fits_files(root, unreadable_folders=None):
    """All FITS files under *root*, recursively, in sorted order.

    When *unreadable_folders* is a list, any folder the directory walk
    cannot read is appended to it as ``{"folder": <relpath>, "detail":
    <error>}`` instead of being skipped silently.  The walk still completes
    for the rest of the tree.
    """
    root = Path(root)

    def _on_error(exc):
        if unreadable_folders is None:
            return
        where = Path(getattr(exc, "filename", "") or root)
        try:
            rel = os.path.relpath(where, root)
        except ValueError:
            rel = str(where)
        unreadable_folders.append(
            {
                "folder": "" if rel == "." else rel,
                "detail": f"{type(exc).__name__}: {exc}"[:200],
            }
        )

    found = []
    for dirpath, dirnames, filenames in os.walk(root, onerror=_on_error):
        dirnames.sort()
        for name in sorted(filenames):
            if _is_fits_filename(name):
                found.append(Path(dirpath) / name)
    return found


def scan_directory(root):
    """Scan *root* recursively.

    Returns ``(rows, audits, unreadable_folders)``.  ``unreadable_folders``
    names any subfolder the walk could not read, so a partial log is never
    presented as a complete one.
    """
    root = Path(root)
    rows, audits = [], []
    unreadable_folders = []
    for path in find_fits_files(root, unreadable_folders):
        row, file_audits = _scan_one(path, root)
        rows.append(row)
        audits.extend(file_audits)
    return rows, audits, unreadable_folders


def write_log_csv(rows, out_path):
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=COLUMNS)
        writer.writeheader()
        writer.writerows(rows)


def write_audit_csv(audits, out_path):
    with open(out_path, "w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=AUDIT_COLUMNS)
        writer.writeheader()
        writer.writerows(audits)


def summarise(rows, audits):
    """Plain-text summary: counts plus the top flag counts."""
    flagged_files = {(a["folder"], a["file"]) for a in audits}
    flag_counts = Counter(a["flag"] for a in audits)
    lines = [
        f"Files scanned: {len(rows)}",
        f"Rows written: {len(rows)}",
        f"Flagged files: {len(flagged_files)}",
    ]
    if flag_counts:
        lines.append("Top flags:")
        for name, count in flag_counts.most_common():
            lines.append(f"  {name}: {count}")
    return "\n".join(lines), flag_counts, flagged_files
