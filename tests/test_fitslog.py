"""Tests for fitslog.  All fixtures are synthetic FITS files built with
astropy in temporary directories -- no real data needed."""

import csv
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

import numpy as np
from astropy.io import fits

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from fitslog.core import (  # noqa: E402
    FLAG_DUPLICATE_KEYWORD,
    FLAG_INVALID_DATE,
    FLAG_MISSING_DATE,
    FLAG_MISSING_EXPTIME,
    FLAG_MISSING_OBJECT,
    FLAG_NO_WCS,
    FLAG_UNREADABLE,
    check_calibration_sets,
    dec_to_degrees,
    format_calibration_report,
    format_tally_report,
    ra_to_degrees,
    scan_directory,
    tally_directory,
)

CD_WCS = {
    "CTYPE1": "RA---TAN", "CTYPE2": "DEC--TAN",
    "CRVAL1": 83.8221, "CRVAL2": -5.3911,
    "CRPIX1": 32.0, "CRPIX2": 32.0,
    "CD1_1": -0.001, "CD1_2": 0.0, "CD2_1": 0.0, "CD2_2": 0.001,
}


def write_fits(path, header_dict, shape=(4, 4)):
    header = fits.Header()
    for key, value in header_dict.items():
        header[key] = value
    hdu = fits.PrimaryHDU(header=header, data=np.zeros(shape, dtype=np.uint8))
    hdu.writeto(path, overwrite=True)


def flags_for(audits, filename):
    return {a["flag"] for a in audits if a["file"] == filename}


def row_for(rows, filename):
    for row in rows:
        if row["file"] == filename:
            return row
    raise AssertionError(f"no row for {filename}")


class TempTreeTestCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class TestValueRanges(TempTreeTestCase):
    def test_inclusive_limits_and_normal_values(self):
        for ra, dec, exposure in [(0, -90, 0), (360, 90, 10), (12, 45, 1)]:
            with self.subTest(ra=ra, dec=dec, exposure=exposure):
                write_fits(self.root / "ok.fits", {"RA": ra, "DEC": dec, "EXPTIME": exposure})
                _, audits, _unreadable = scan_directory(self.root)
                self.assertNotIn("impossible_value", flags_for(audits, "ok.fits"))

    def test_each_invalid_field_is_named_and_kept_in_the_log(self):
        for ra, dec in [(-0.001, 90.001), (360.001, -90.001)]:
            with self.subTest(ra=ra, dec=dec):
                write_fits(self.root / "bad.fits", {"OBJRA": ra, "OBJDEC": dec, "EXPOSURE": -0.5})
                rows, audits, _unreadable = scan_directory(self.root)
                details = [a["detail"] for a in audits if a["flag"] == "impossible_value"]
                self.assertCountEqual([d.split(":")[0] for d in details], ["RA", "DEC", "EXPTIME"])
                row = row_for(rows, "bad.fits")
                self.assertEqual(float(row["ra_deg"]), ra)
                self.assertEqual(float(row["dec_deg"]), dec)
                self.assertEqual(float(row["exptime_s"]), -0.5)

    def test_non_positive_airmass_is_impossible_and_kept_in_the_log(self):
        for airmass in (0, -1.5):
            with self.subTest(airmass=airmass):
                write_fits(self.root / "airmass.fits", {"AIRMASS": airmass})
                rows, audits, _unreadable = scan_directory(self.root)
                details = [a["detail"] for a in audits if a["flag"] == "impossible_value"]
                self.assertTrue(any(detail.startswith("AIRMASS:") for detail in details))
                self.assertEqual(float(row_for(rows, "airmass.fits")["airmass"]), airmass)
                (self.root / "airmass.fits").unlink()

    def test_positive_or_missing_airmass_is_not_impossible(self):
        for header in ({"AIRMASS": 1.25}, {}):
            with self.subTest(header=header):
                write_fits(self.root / "airmass.fits", header)
                _, audits, _unreadable = scan_directory(self.root)
                details = [a["detail"] for a in audits if a["flag"] == "impossible_value"]
                self.assertFalse(any(detail.startswith("AIRMASS:") for detail in details))
                (self.root / "airmass.fits").unlink()


class TestAliasNormalisation(TempTreeTestCase):
    """(1) Three files, three keyword spellings, identical columns."""

    def test_three_spellings_normalise_identically(self):
        common = {
            "INSTRUME": "CamA", "TELESCOP": "ScopeA", "AIRMASS": 1.21,
            "IMAGETYP": "object", **CD_WCS,
        }
        write_fits(self.root / "a.fits", {
            **common,
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 30.0, "FILTER": "R",
            "RA": 83.8221, "DEC": -5.3911, "OBSERVER": "Jo",
        })
        write_fits(self.root / "b.fits", {
            **common,
            "TARGET": "M42", "DATE_OBS": "2026-01-01T22:00:00",
            "EXPOSURE": 30.0, "FILTER1": "R",
            "OBJRA": 83.8221, "OBJDEC": -5.3911, "OBSERVER": "Jo",
        })
        write_fits(self.root / "c.fits", {
            **common,
            "OBJNAME": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPT": 30.0, "FILTNAME": "R",
            "RA": "05:35:17.304", "DEC": "-05:23:27.96", "OBSERV": "Jo",
        })

        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual(len(rows), 3)
        self.assertEqual(audits, [])

        rows = sorted(rows, key=lambda r: r["file"])
        shared_keys = [k for k in rows[0] if k not in ("file", "folder")]
        for key in shared_keys:
            values = [r[key] for r in rows]
            if key in ("ra_deg", "dec_deg"):
                floats = [float(v) for v in values]
                for v in floats:
                    self.assertAlmostEqual(v, floats[0], places=5, msg=key)
            else:
                self.assertEqual(values, [values[0]] * 3, msg=key)

        row = rows[0]
        self.assertEqual(row["object"], "M42")
        self.assertEqual(row["filter"], "R")
        self.assertEqual(float(row["exptime_s"]), 30.0)
        self.assertEqual(row["image_type"], "science")


class TestCorruptFile(TempTreeTestCase):
    """(2) A corrupt file is audited, not crashed on."""

    def test_corrupt_file_is_audited_not_fatal(self):
        (self.root / "broken.fits").write_bytes(b"definitely not FITS\n" * 50)
        write_fits(self.root / "good.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual(len(rows), 2)
        self.assertIn(FLAG_UNREADABLE, flags_for(audits, "broken.fits"))
        detail = [a["detail"] for a in audits if a["file"] == "broken.fits"][0]
        self.assertTrue(detail)  # the error is recorded
        self.assertEqual(row_for(rows, "good.fits")["object"], "M42")


class TestDuplicateKeyword(TempTreeTestCase):
    """(3) A header with a duplicate keyword is flagged."""

    def test_duplicate_keyword_flagged(self):
        header = fits.Header()
        header["OBJECT"] = "M42"
        header.append(("OBJECT", "M43"))
        header["DATE-OBS"] = "2026-01-01T22:00:00"
        header["EXPTIME"] = 10.0
        for key, value in CD_WCS.items():
            header[key] = value
        fits.PrimaryHDU(
            header=header, data=np.zeros((4, 4), dtype=np.uint8)
        ).writeto(self.root / "dup.fits", overwrite=True)

        rows, audits, _unreadable = scan_directory(self.root)
        self.assertIn(FLAG_DUPLICATE_KEYWORD, flags_for(audits, "dup.fits"))
        detail = [
            a["detail"] for a in audits
            if a["file"] == "dup.fits" and a["flag"] == FLAG_DUPLICATE_KEYWORD
        ][0]
        self.assertIn("OBJECT", detail)
        # First value wins for the logged row.
        self.assertEqual(row_for(rows, "dup.fits")["object"], "M42")


class TestWCSFlag(TempTreeTestCase):
    """(4) No WCS keywords -> flagged; CD matrix -> not flagged."""

    def test_no_wcs_flagged_cd_matrix_not(self):
        write_fits(self.root / "nowcs.fits", {
            "OBJECT": "flat", "DATE-OBS": "2026-01-01T21:00:00",
            "EXPTIME": 5.0, "IMAGETYP": "flat",
        })
        write_fits(self.root / "wcs.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 5.0, **CD_WCS,
        })
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertIn(FLAG_NO_WCS, flags_for(audits, "nowcs.fits"))
        self.assertNotIn(FLAG_NO_WCS, flags_for(audits, "wcs.fits"))


    def test_degenerate_wcs(self):
        cases = [
            ({"CDELT1": 0.0}, "CDELT1 is 0"),
            ({"CDELT1": -0.01, "CDELT2": 0.0}, "CDELT2 is 0"),
            ({"CD1_1": 2, "CD1_2": 3, "CD2_1": 2, "CD2_2": 3},
             "CD matrix determinant is 0"),
            ({"PC1_2": 1, "PC2_1": 1}, "PC matrix determinant is 0"),
            ({"CD001001": 0, "CD002002": 1}, "CD matrix determinant is 0"),
        ]
        for i, (header, _) in enumerate(cases):
            write_fits(self.root / f"{i}.fits", header)
        _, audits, _unreadable = scan_directory(self.root)
        for i, (_, detail) in enumerate(cases):
            name = f"{i}.fits"
            with self.subTest(name=name):
                self.assertNotIn(FLAG_NO_WCS, flags_for(audits, name))
                self.assertEqual(
                    [a["detail"] for a in audits
                     if a["file"] == name and a["flag"] == "invalid_wcs"],
                    [detail],
                )

    def test_near_singular_wcs_flags_but_keeps_the_log_row(self):
        for prefix in ("CD", "PC"):
            with self.subTest(prefix=prefix):
                path = self.root / "image.fits"
                header = {
                    "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00", "EXPTIME": 5.0,
                    f"{prefix}1_1": 0.001, f"{prefix}1_2": 0.0,
                    f"{prefix}2_1": 0.0, f"{prefix}2_2": 0.001,
                }
                write_fits(path, header)
                normal_rows, audits, _ = scan_directory(self.root)
                self.assertEqual(audits, [])
                self.assertEqual(row_for(normal_rows, path.name)["object"], "M42")

                header[f"{prefix}2_1"] = 0.001
                header[f"{prefix}2_2"] = 1e-10
                write_fits(path, header)
                rows, audits, _ = scan_directory(self.root)
                self.assertEqual(rows, normal_rows)
                self.assertEqual(
                    [(a["flag"], a["detail"]) for a in audits],
                    [("invalid_wcs", f"{prefix} matrix is near-singular")],
                )

    def test_near_singular_wcs_threshold(self):
        # With the default PC diagonal the ratio is 1 / sqrt(1 + shear**2).
        for shear, invalid in [(-1_000_000, True), (-999_999, False)]:
            with self.subTest(shear=shear):
                write_fits(self.root / "pc.fits", {"PC002001": shear})
                _, audits, _ = scan_directory(self.root)
                self.assertEqual("invalid_wcs" in flags_for(audits, "pc.fits"), invalid)

    def test_valid_and_absent_wcs_are_not_invalid(self):
        for i, header in enumerate([
            {}, CD_WCS, {"CDELT1": -0.01}, {"PC1_2": 0.5},
            {"CD1_1": 1e-8, "CD2_2": -1e-8},
            {"CD1_1": 1e-100, "CD2_2": -1e-100},
            {"PC2_1": 1e7, "PC3_3": 1},
        ]):
            write_fits(self.root / f"{i}.fits", header)
        _, audits, _unreadable = scan_directory(self.root)
        self.assertFalse(any(a["flag"] == "invalid_wcs" for a in audits))


class TestSexagesimal(TempTreeTestCase):
    """(5) Sexagesimal RA converts to the correct degrees."""

    def test_ra_sexagesimal_degrees(self):
        self.assertAlmostEqual(ra_to_degrees("10:30:00"), 157.5, places=9)
        self.assertAlmostEqual(ra_to_degrees("05:35:17.304"), 83.8221, places=6)
        self.assertAlmostEqual(ra_to_degrees("10h30m00s"), 157.5, places=9)
        self.assertAlmostEqual(ra_to_degrees(157.5), 157.5, places=9)
        self.assertAlmostEqual(ra_to_degrees("157.5"), 157.5, places=9)

    def test_dec_sexagesimal_degrees(self):
        self.assertAlmostEqual(dec_to_degrees("-20:30:00"), -20.5, places=9)
        self.assertAlmostEqual(dec_to_degrees("-05:23:27.96"), -5.3911, places=6)
        self.assertAlmostEqual(dec_to_degrees("20:30:00"), 20.5, places=9)

    def test_sexagesimal_file_row(self):
        write_fits(self.root / "sexa.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, "RA": "10:30:00", "DEC": "-20:30:00", **CD_WCS,
        })
        rows, _audits, _unreadable = scan_directory(self.root)
        row = row_for(rows, "sexa.fits")
        self.assertAlmostEqual(float(row["ra_deg"]), 157.5, places=6)
        self.assertAlmostEqual(float(row["dec_deg"]), -20.5, places=6)


class TestDateObsIso(TempTreeTestCase):
    def test_common_forms_normalise_to_iso(self):
        cases = {
            "space.fits": ("2024-03-01 12:30:00", "2024-03-01T12:30:00"),
            "frac.fits": ("2024-03-01T12:30:00.5", "2024-03-01T12:30:00"),
            "dateonly.fits": ("2024-03-01", "2024-03-01T00:00:00"),
            "plain.fits": ("2024-03-01T12:30:00", "2024-03-01T12:30:00"),
        }
        for name, (raw, _iso) in cases.items():
            write_fits(self.root / name, {
                "OBJECT": "M42", "DATE-OBS": raw, "EXPTIME": 10.0, **CD_WCS,
            })
        rows, audits, _unreadable = scan_directory(self.root)
        for name, (raw, iso) in cases.items():
            row = row_for(rows, name)
            self.assertEqual(row["date_obs"], raw)  # original kept unchanged
            self.assertEqual(row["date_obs_iso"], iso)
            self.assertNotIn(FLAG_INVALID_DATE, flags_for(audits, name))

    def test_unparseable_date_flagged_and_iso_empty(self):
        for raw in ("not-a-date", "2024-13-40T12:30:00", "01/03/2024"):
            write_fits(self.root / "bad.fits", {
                "OBJECT": "M42", "DATE-OBS": raw, "EXPTIME": 10.0, **CD_WCS,
            })
            rows, audits, _unreadable = scan_directory(self.root)
            row = row_for(rows, "bad.fits")
            self.assertEqual(row["date_obs"], raw)
            self.assertEqual(row["date_obs_iso"], "")
            self.assertIn(FLAG_INVALID_DATE, flags_for(audits, "bad.fits"))
            (self.root / "bad.fits").unlink()

    def test_missing_date_both_columns_empty_no_invalid_flag(self):
        write_fits(self.root / "nodate.fits", {
            "OBJECT": "M42", "EXPTIME": 10.0, **CD_WCS,
        })
        rows, audits, _unreadable = scan_directory(self.root)
        row = row_for(rows, "nodate.fits")
        self.assertEqual(row["date_obs"], "")
        self.assertEqual(row["date_obs_iso"], "")
        flags = flags_for(audits, "nodate.fits")
        self.assertIn(FLAG_MISSING_DATE, flags)
        self.assertNotIn(FLAG_INVALID_DATE, flags)


class TestMissingFields(TempTreeTestCase):
    def test_missing_object_date_exptime_flagged(self):
        write_fits(self.root / "bare.fits", {"FILTER": "V", **CD_WCS})
        rows, audits, _unreadable = scan_directory(self.root)
        flags = flags_for(audits, "bare.fits")
        self.assertIn(FLAG_MISSING_OBJECT, flags)
        self.assertIn(FLAG_MISSING_DATE, flags)
        self.assertIn(FLAG_MISSING_EXPTIME, flags)


CALIBRATION_BASE = {
    "GAIN": 100,
    "OFFSET": 10,
    "EXPTIME": 300.0,
    "CCD-TEMP": -10.0,
    "XBINNING": 1,
    "YBINNING": 1,
    "FILTER": "Ha",
    "IMAGETYP": "light",
}


def calibration_header(kind, overrides=None):
    header = dict(CALIBRATION_BASE)
    if kind == "flat" or kind == "flat-dark":
        header["EXPTIME"] = 2.0
    if kind == "bias":
        header["EXPTIME"] = 0.0
    for key, value in (overrides or {}).items():
        if value is None:
            header.pop(key, None)
        else:
            header[key] = value
    return header


class TestCalibrationMatch(TempTreeTestCase):
    def _write_set(self, name, kind, overrides=None, shape=(4, 4)):
        folder = self.root / name
        folder.mkdir(parents=True, exist_ok=True)
        write_fits(
            folder / f"{kind.replace('-', '_')}.fits",
            calibration_header(kind, overrides),
            shape=shape,
        )
        return folder

    def _lights(self, overrides=None):
        return self._write_set("lights", "light", overrides)

    def _single_result(self, kind, overrides=None, shape=(4, 4),
                       light_overrides=None):
        lights = self._lights(light_overrides)
        folder_name = {
            "dark": "darks", "flat": "flats", "flat-dark": "flat_darks",
            "bias": "bias",
        }[kind]
        calibration = self._write_set(folder_name, kind, overrides, shape=shape)
        _lights, results = check_calibration_sets(lights, [(kind, calibration)])
        self.assertEqual(len(results), 1)
        return results[0]

    def test_fully_matching_sets(self):
        lights = self._lights()
        darks = self._write_set("darks", "dark", {
            "GAIN": None, "EGAIN": 100, "CCD-TEMP": -10.8,
        })
        flats = self._write_set("flats", "flat", {
            "CCD-TEMP": None, "SET-TEMP": -9.5,
        })
        flat_darks = self._write_set("flat_darks", "flat-dark", {
            "CCD-TEMP": -10.2,
        })
        bias = self._write_set("bias", "bias")
        _lights, results = check_calibration_sets(lights, [
            ("dark", darks), ("flat", flats),
            ("flat-dark", flat_darks), ("bias", bias),
        ])
        self.assertEqual([r.verdict for r in results], ["MATCH"] * 4)
        report = format_calibration_report(_lights, results)
        self.assertIn("Summary: 4 calibration sets checked: 4 match, 0 mismatch",
                      report)

    def test_gain_mismatch(self):
        result = self._single_result("dark", {"GAIN": 120})
        self.assertEqual(result.verdict, "MISMATCH")
        self.assertTrue(any(
            line.startswith("Gain: MISMATCH") and "100" in line and "120" in line
            for line in result.lines
        ))

    def test_offset_mismatch(self):
        result = self._single_result("dark", {"OFFSET": 25})
        self.assertEqual(result.verdict, "MISMATCH")
        self.assertTrue(any(
            line.startswith("Offset: MISMATCH") and "10" in line and "25" in line
            for line in result.lines
        ))

    def test_dark_exposure_mismatch(self):
        result = self._single_result("dark", {"EXPTIME": 60.0})
        self.assertEqual(result.verdict, "MISMATCH")
        self.assertTrue(any(
            line.startswith("Exposure: MISMATCH")
            and "300 s" in line and "60 s" in line
            for line in result.lines
        ))

    def test_temperature_outside_tolerance(self):
        result = self._single_result("dark", {"CCD-TEMP": -8.9})
        self.assertEqual(result.verdict, "MISMATCH")
        self.assertTrue(any(
            line.startswith("Temperature: MISMATCH")
            and "-10 °C" in line and "-8.9 °C" in line
            and "outside ±1 °C" in line
            for line in result.lines
        ))

    def test_binning_mismatch(self):
        result = self._single_result("dark", {"XBINNING": 2})
        self.assertEqual(result.verdict, "MISMATCH")
        self.assertTrue(any(
            line.startswith("Binning: MISMATCH")
            and "1x1" in line and "2x1" in line
            for line in result.lines
        ))

    def test_flat_filter_mismatch(self):
        result = self._single_result("flat", {"FILTER": "R"})
        self.assertEqual(result.verdict, "MISMATCH")
        self.assertTrue(any(
            line.startswith("Filter: MISMATCH")
            and "Ha" in line and "R" in line
            for line in result.lines
        ))

    def test_size_mismatch(self):
        result = self._single_result("dark", shape=(4, 2))
        self.assertEqual(result.verdict, "MISMATCH")
        self.assertTrue(any(
            line.startswith("Dimensions: MISMATCH")
            and "4x4" in line and "2x4" in line
            for line in result.lines
        ))

    def test_missing_headers_are_reported(self):
        result = self._single_result("dark", {
            "GAIN": None, "OFFSET": None, "CCD-TEMP": None,
            "XBINNING": None,
        })
        self.assertEqual(result.verdict, "MISMATCH")
        text = "\n".join(result.lines)
        self.assertIn("Gain: missing from darks", text)
        self.assertIn("Offset: missing from darks", text)
        self.assertIn("Temperature: missing from darks", text)
        self.assertIn("Binning: missing from darks", text)

    def test_calibration_header_in_extension_when_primary_is_bare(self):
        lights = self._lights()
        darks = self.root / "darks"
        darks.mkdir()
        primary = fits.PrimaryHDU()
        header = fits.Header()
        for key, value in calibration_header("dark").items():
            header[key] = value
        image = fits.ImageHDU(header=header, data=np.zeros((4, 4)))
        fits.HDUList([primary, image]).writeto(
            darks / "dark.fits", overwrite=True
        )
        _lights, results = check_calibration_sets(lights, [("dark", darks)])
        self.assertEqual(results[0].verdict, "MATCH")

    def test_cli_match_exit_codes(self):
        from fitslog.cli import main

        lights = self._lights()
        darks = self._write_set("darks", "dark")
        self.assertEqual(main(["match", str(lights), "--dark", str(darks)]), 0)

        bad_darks = self._write_set("bad_darks", "dark", {"GAIN": 101})
        self.assertEqual(
            main(["match", str(lights), "--dark", str(bad_darks)]), 1)
        self.assertEqual(
            main(["match", str(self.root / "missing"), "--dark", str(darks)]), 2)


class TestIntegrationTally(TempTreeTestCase):
    def test_one_target_mixed_filters(self):
        base = {"OBJECT": "M42", "IMAGETYP": "object"}
        write_fits(self.root / "ha1.fits", {**base, "EXPTIME": 300.0, "FILTER": "Ha"})
        write_fits(self.root / "ha2.fits", {**base, "EXPTIME": 300.0, "FILTER": "Ha"})
        write_fits(self.root / "r1.fits", {**base, "EXPTIME": 60.0, "FILTER": "R"})
        write_fits(self.root / "nofilt.fits", {**base, "EXPTIME": 40.0})
        result = tally_directory(self.root)
        self.assertEqual(result.file_count, 4)
        self.assertEqual(result.tallied_frames, 4)
        self.assertEqual(result.total_seconds, 700.0)
        self.assertEqual(result.excluded_no_exptime, [])
        self.assertEqual(result.excluded_calibration, 0)
        self.assertEqual(len(result.targets), 1)
        group = result.targets[0]
        self.assertEqual(group.target, "M42")
        self.assertEqual(group.frames, 4)
        self.assertEqual(group.seconds, 700.0)
        self.assertEqual(group.filters["Ha"].frames, 2)
        self.assertEqual(group.filters["Ha"].seconds, 600.0)
        self.assertEqual(group.filters["R"].seconds, 60.0)
        self.assertEqual(group.filters[""].seconds, 40.0)
        report = format_tally_report(result)
        self.assertIn("M42: 4 frames, 0.19 h (700 s)", report)
        self.assertIn("  Ha: 2 frames, 0.17 h (600 s)", report)
        self.assertIn("  (no filter): 1 frame, 0.01 h (40 s)", report)
        self.assertIn("Grand total: 4 frames, 0.19 h (700 s)", report)

    def test_two_targets_sorted_by_total(self):
        write_fits(self.root / "a.fits", {"OBJECT": "M42", "EXPTIME": 100.0})
        write_fits(self.root / "b.fits", {"TARGET": "NGC 7000", "EXPOSURE": 500.0})
        result = tally_directory(self.root)
        self.assertEqual(
            [group.target for group in result.targets], ["NGC 7000", "M42"])
        self.assertEqual(result.total_seconds, 600.0)
        # No filters anywhere: no per-filter subtotal lines are printed.
        report = format_tally_report(result)
        self.assertFalse(
            any(line.startswith("  ") for line in report.splitlines()))

    def test_missing_object_gets_own_group(self):
        write_fits(self.root / "named.fits", {"OBJECT": "M42", "EXPTIME": 100.0})
        write_fits(self.root / "anon.fits", {"EXPTIME": 50.0, "FILTER": "V"})
        result = tally_directory(self.root)
        groups = {group.target: group for group in result.targets}
        self.assertIn("", groups)
        self.assertEqual(groups[""].seconds, 50.0)
        self.assertEqual(groups["M42"].seconds, 100.0)
        self.assertIn("(no target in header): 1 frame, 0.01 h (50 s)",
                      format_tally_report(result))

    def test_missing_exptime_excluded_and_named(self):
        write_fits(self.root / "good.fits", {"OBJECT": "M42", "EXPTIME": 120.0})
        sub = self.root / "sub"
        sub.mkdir()
        write_fits(sub / "noexp.fits", {"OBJECT": "M42"})
        write_fits(self.root / "badexp.fits",
                   {"OBJECT": "M42", "EXPTIME": "soon"})
        write_fits(self.root / "negexp.fits",
                   {"OBJECT": "M42", "EXPTIME": -5.0})
        result = tally_directory(self.root)
        self.assertEqual(result.tallied_frames, 1)
        self.assertEqual(result.total_seconds, 120.0)
        self.assertEqual(
            sorted(result.excluded_no_exptime),
            ["badexp.fits", "negexp.fits", str(Path("sub") / "noexp.fits")],
        )
        report = format_tally_report(result)
        self.assertIn("Excluded (no usable exposure time): 3 frames", report)
        self.assertIn(str(Path("sub") / "noexp.fits"), report)

    def test_calibration_frames_excluded_when_imagetyp_present(self):
        write_fits(self.root / "light1.fits",
                   {"OBJECT": "M42", "EXPTIME": 300.0, "IMAGETYP": "object"})
        write_fits(self.root / "light2.fits",
                   {"OBJECT": "M42", "EXPTIME": 300.0, "IMAGETYP": "LIGHT FRAME"})
        write_fits(self.root / "dark.fits",
                   {"OBJECT": "M42", "EXPTIME": 300.0, "IMAGETYP": "dark"})
        write_fits(self.root / "flat.fits",
                   {"OBJECT": "flat", "EXPTIME": 2.0, "IMAGETYP": "flat"})
        write_fits(self.root / "bias.fits",
                   {"OBJECT": "bias", "EXPTIME": 0.0, "IMAGETYP": "bias"})
        result = tally_directory(self.root)
        self.assertEqual(result.excluded_calibration, 3)
        self.assertEqual(result.tallied_frames, 2)
        self.assertEqual(result.total_seconds, 600.0)
        self.assertTrue(result.imagetyp_seen)
        self.assertEqual(result.untyped_tallied, 0)
        report = format_tally_report(result)
        self.assertIn(
            "Excluded calibration frames (IMAGETYP flat, dark or bias): 3",
            report)
        self.assertNotIn("Note:", report)

    def test_unrecognised_imagetyp_listed_as_light(self):
        for i in range(3):
            write_fits(self.root / f"typo{i}.fits",
                       {"OBJECT": "M42", "EXPTIME": 100.0, "IMAGETYP": "ligth"})
        write_fits(self.root / "object.fits",
                   {"OBJECT": "M42", "EXPTIME": 100.0, "IMAGETYP": "OBJECT"})
        result = tally_directory(self.root)
        self.assertEqual(result.unrecognised_imagetypes, {"ligth": 3})
        self.assertEqual(result.tallied_frames, 4)
        self.assertEqual(result.total_seconds, 400.0)
        report = format_tally_report(result)
        self.assertIn(
            "Unrecognised IMAGETYP values counted as light: ligth (3 frames)",
            report)
        self.assertNotIn("OBJECT", report)

    def test_unrecognised_imagetyp_list_sorted_with_counts(self):
        write_fits(self.root / "a.fits",
                   {"OBJECT": "M42", "EXPTIME": 60.0, "IMAGETYP": "zzz"})
        write_fits(self.root / "b1.fits",
                   {"OBJECT": "M42", "EXPTIME": 60.0, "IMAGETYP": "aaa"})
        write_fits(self.root / "b2.fits",
                   {"OBJECT": "M42", "EXPTIME": 60.0, "IMAGETYP": "aaa"})
        result = tally_directory(self.root)
        report = format_tally_report(result)
        self.assertIn(
            "Unrecognised IMAGETYP values counted as light: "
            "aaa (2 frames), zzz (1 frame)",
            report)

    def test_no_unrecognised_imagetyp_list_when_all_recognised(self):
        write_fits(self.root / "light.fits",
                   {"OBJECT": "M42", "EXPTIME": 300.0, "IMAGETYP": "Light"})
        write_fits(self.root / "dark.fits",
                   {"OBJECT": "M42", "EXPTIME": 300.0, "IMAGETYP": "dark"})
        write_fits(self.root / "missing.fits",
                   {"OBJECT": "M42", "EXPTIME": 300.0})
        result = tally_directory(self.root)
        self.assertEqual(result.unrecognised_imagetypes, {})
        self.assertEqual(result.tallied_frames, 2)
        self.assertEqual(result.total_seconds, 600.0)
        report = format_tally_report(result)
        self.assertNotIn("Unrecognised IMAGETYP", report)
        self.assertIn("Grand total: 2 frames", report)

    def test_unrecognised_imagetyp_not_counted_when_exptime_unusable(self):
        write_fits(self.root / "good.fits",
                   {"OBJECT": "M42", "EXPTIME": 60.0, "IMAGETYP": "ligth"})
        write_fits(self.root / "noexp.fits",
                   {"OBJECT": "M42", "IMAGETYP": "ligth"})
        result = tally_directory(self.root)
        self.assertEqual(result.unrecognised_imagetypes, {"ligth": 1})
        self.assertEqual(result.tallied_frames, 1)
        self.assertIn("Unrecognised IMAGETYP values counted as light: "
                      "ligth (1 frame)", format_tally_report(result))

    def test_untyped_frames_tallied_and_noted_when_imagetyp_seen(self):
        write_fits(self.root / "typed.fits",
                   {"OBJECT": "M42", "EXPTIME": 100.0, "IMAGETYP": "object"})
        write_fits(self.root / "dark.fits",
                   {"OBJECT": "M42", "EXPTIME": 100.0, "IMAGETYP": "dark"})
        write_fits(self.root / "untyped.fits",
                   {"OBJECT": "M42", "EXPTIME": 100.0})
        result = tally_directory(self.root)
        self.assertEqual(result.excluded_calibration, 1)
        self.assertEqual(result.tallied_frames, 2)
        self.assertEqual(result.untyped_tallied, 1)
        self.assertIn(
            "Note: 1 tallied frame had no IMAGETYP and was counted as "
            "light frames.",
            format_tally_report(result))

    def test_no_imagetyp_anywhere_tallies_everything(self):
        write_fits(self.root / "a.fits", {"OBJECT": "M42", "EXPTIME": 60.0})
        write_fits(self.root / "b.fits", {"OBJECT": "M42", "EXPTIME": 60.0})
        result = tally_directory(self.root)
        self.assertFalse(result.imagetyp_seen)
        self.assertEqual(result.excluded_calibration, 0)
        self.assertEqual(result.tallied_frames, 2)
        self.assertIn(
            "Note: no IMAGETYP headers found — every frame was tallied "
            "as a light frame.",
            format_tally_report(result))

    def test_unreadable_file_named_not_fatal(self):
        (self.root / "broken.fits").write_bytes(b"not FITS\n" * 50)
        write_fits(self.root / "good.fits", {"OBJECT": "M42", "EXPTIME": 30.0})
        result = tally_directory(self.root)
        self.assertEqual(result.tallied_frames, 1)
        self.assertEqual(len(result.unreadable), 1)
        self.assertTrue(result.unreadable[0].startswith("broken.fits"))
        self.assertIn("Unreadable files: broken.fits",
                      format_tally_report(result))

    def test_cli_tally_csv(self):
        from fitslog.cli import main

        for target, band, count, seconds in [
            ("M42", "Ha", 3, 300), ("M42", "R", 2, 60), ("NGC 7000", "Ha", 1, 600),
        ]:
            for i in range(count):
                write_fits(self.root / f"{target}_{band}_{i}.fits", {
                    "OBJECT": target, "FILTER": band, "EXPTIME": seconds,
                    "IMAGETYP": "Light",
                })
        for kind in ("Dark", "Flat", "Bias"):
            write_fits(self.root / f"{kind}.fits", {
                "OBJECT": "M42", "IMAGETYP": kind, "EXPTIME": 60,
            })
        write_fits(self.root / "missing.fits", {"OBJECT": "M42"})
        (self.root / "broken.fits").write_bytes(b"not FITS")

        out = self.root / "tally.csv"
        expected = format_tally_report(tally_directory(self.root))
        with redirect_stdout(io.StringIO()) as stdout:
            self.assertEqual(main(["tally", str(self.root), "--out", str(out)]), 0)
        self.assertEqual(stdout.getvalue(), expected + "\n")
        self.assertEqual(out.read_text(encoding="utf-8").splitlines(), [
            "target,filter,frames,exposure_s",
            "M42,Ha,3,900",
            "M42,R,2,120",
            "M42,,5,1020",
            "NGC 7000,Ha,1,600",
            "NGC 7000,,1,600",
        ])

    def test_tally_csv_missing_filters(self):
        from fitslog.core import write_tally_csv

        base = {"OBJECT": "M42, Orion", "EXPTIME": 2.5}
        write_fits(self.root / "ha.fits", {**base, "FILTER": "Ha"})
        write_fits(self.root / "clear.fits", {**base, "EXPTIME": 1})
        write_fits(self.root / "unknown.fits", {"EXPTIME": 2})
        out = self.root / "tally.csv"
        write_tally_csv(tally_directory(self.root), out)
        with out.open(newline="", encoding="utf-8") as fh:
            self.assertEqual(list(csv.reader(fh))[1:], [
                ["M42, Orion", "Ha", "1", "2.5"],
                ["M42, Orion", "(no filter)", "1", "1"],
                ["M42, Orion", "", "2", "3.5"],
                ["(no target in header)", "(no filter)", "1", "2"],
                ["(no target in header)", "", "1", "2"],
            ])

    def test_cli_tally_no_output_file_by_default(self):
        from fitslog.cli import main

        write_fits(self.root / "light.fits", {"EXPTIME": 30})
        expected = format_tally_report(tally_directory(self.root))
        previous = Path.cwd()
        try:
            os.chdir(self.root)
            with redirect_stdout(io.StringIO()) as stdout:
                self.assertEqual(main(["tally", str(self.root)]), 0)
            self.assertEqual(os.listdir(), ["light.fits"])
        finally:
            os.chdir(previous)
        self.assertEqual(stdout.getvalue(), expected + "\n")

    def test_cli_tally_unwritable_csv(self):
        from fitslog.cli import main

        write_fits(self.root / "light.fits", {"EXPTIME": 30})
        args = ["tally", str(self.root), "--out", str(self.root)]
        stdout, stderr = io.StringIO(), io.StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            self.assertEqual(main(args), 2)
        self.assertIn("Integration tally", stdout.getvalue())
        self.assertIn("cannot write output", stderr.getvalue())

    def test_cli_tally_exit_codes(self):
        from fitslog.cli import main

        write_fits(self.root / "one.fits", {"OBJECT": "M42", "EXPTIME": 60.0})
        self.assertEqual(main(["tally", str(self.root)]), 0)
        self.assertEqual(main(["tally", str(self.root / "missing")]), 2)
        empty = self.root / "empty"
        empty.mkdir()
        self.assertEqual(main(["tally", str(empty)]), 2)


class TestAdversarial(TempTreeTestCase):
    def test_empty_directory(self):
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual(rows, [])
        self.assertEqual(audits, [])

    def test_table_only_file(self):
        """A FITS file whose only HDU content is a table must scan cleanly."""
        primary = fits.PrimaryHDU()
        table = fits.BinTableHDU.from_columns(
            [fits.Column(name="FLUX", array=[1.0, 2.0], format="D")]
        )
        fits.HDUList([primary, table]).writeto(
            self.root / "table.fits", overwrite=True
        )
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["file"], "table.fits")
        self.assertIn(FLAG_MISSING_OBJECT, flags_for(audits, "table.fits"))
        self.assertNotIn(FLAG_UNREADABLE, flags_for(audits, "table.fits"))

    def test_extension_header_used_when_primary_is_bare(self):
        primary = fits.PrimaryHDU()
        header = fits.Header()
        header["OBJECT"] = "M42"
        header["DATE-OBS"] = "2026-01-01T22:00:00"
        header["EXPTIME"] = 12.0
        for key, value in CD_WCS.items():
            header[key] = value
        image = fits.ImageHDU(header=header, data=np.zeros((4, 4)))
        fits.HDUList([primary, image]).writeto(
            self.root / "ext.fits", overwrite=True
        )
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual(row_for(rows, "ext.fits")["object"], "M42")
        self.assertEqual(audits, [])

    def test_extremely_long_path(self):
        deep = self.root
        for i in range(4):
            deep = deep / ("very_long_subdirectory_name_number_%02d_abcdefghij" % i)
        deep.mkdir(parents=True)
        name = "an_extremely_long_fits_file_name_for_a_single_exposure_frame_0001.fits"
        write_fits(deep / name, {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        self.assertGreater(len(str(deep / name)), 240)
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["file"], name)
        self.assertEqual(audits, [])

    def test_non_fits_files_ignored(self):
        (self.root / "notes.txt").write_text("hello")
        (self.root / "data.csv").write_text("a,b\n1,2\n")
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual(rows, [])


class TestReviewRegressions(TempTreeTestCase):
    """Regression tests for the independent adversarial review (REVIEW.md)."""

    def test_hierarch_duplicate_not_flagged(self):
        header = fits.Header()
        header["OBJECT"] = "M42"
        header["DATE-OBS"] = "2026-01-01T22:00:00"
        header["EXPTIME"] = 10.0
        for key, value in CD_WCS.items():
            header[key] = value
        header["HIERARCH ESO DET CHIP"] = "A"
        header.append(("HIERARCH ESO DET CHIP", "B"))
        fits.PrimaryHDU(
            header=header, data=np.zeros((4, 4), dtype=np.uint8)
        ).writeto(self.root / "h.fits", overwrite=True)
        _rows, audits, _unreadable = scan_directory(self.root)
        self.assertNotIn(FLAG_DUPLICATE_KEYWORD, flags_for(audits, "h.fits"))

    def test_gzipped_fits_is_scanned(self):
        import gzip

        write_fits(self.root / "tmp.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        data = (self.root / "tmp.fits").read_bytes()
        (self.root / "tmp.fits").unlink()
        (self.root / "real.fits.gz").write_bytes(gzip.compress(data))
        (self.root / "notes.gz").write_bytes(gzip.compress(b"not fits"))
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual([r["file"] for r in rows], ["real.fits.gz"])
        self.assertEqual(rows[0]["object"], "M42")
        self.assertEqual(audits, [])

    def test_invalid_coordinate_flagged_and_column_empty(self):
        from fitslog.core import FLAG_INVALID_COORDINATE

        write_fits(self.root / "bad.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, "RA": "not-a-number", "DEC": "-05d23m27.96s",
            **CD_WCS,
        })
        rows, audits, _unreadable = scan_directory(self.root)
        row = row_for(rows, "bad.fits")
        self.assertEqual(row["ra_deg"], "")
        # The d/m/s sexagesimal form must convert, not be flagged.
        self.assertAlmostEqual(float(row["dec_deg"]), -5.3911, places=4)
        inv = [a for a in audits if a["flag"] == FLAG_INVALID_COORDINATE]
        self.assertEqual(len(inv), 1)
        self.assertIn("RA", inv[0]["detail"])

    def test_dms_symbol_forms_convert(self):
        self.assertAlmostEqual(
            dec_to_degrees("-05 23' 27.96\""), -5.3911, places=4)
        self.assertAlmostEqual(
            dec_to_degrees("-05d23m27.96s"), -5.3911, places=4)
        self.assertAlmostEqual(ra_to_degrees("05h35m17.304s"), 83.8221, places=4)

    def test_boolean_exptime_is_missing_not_one(self):
        write_fits(self.root / "b.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": True, **CD_WCS,
        })
        rows, audits, _unreadable = scan_directory(self.root)
        self.assertEqual(row_for(rows, "b.fits")["exptime_s"], "")
        self.assertIn(FLAG_MISSING_EXPTIME, flags_for(audits, "b.fits"))

    def test_wcs_legacy_and_fake_keywords(self):
        write_fits(self.root / "legacy.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, "CD001001": 1.0,
        })
        write_fits(self.root / "fake.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, "CDS_1": 1.0,
        })
        _rows, audits, _unreadable = scan_directory(self.root)
        self.assertNotIn(FLAG_NO_WCS, flags_for(audits, "legacy.fits"))
        self.assertIn(FLAG_NO_WCS, flags_for(audits, "fake.fits"))

    def test_nan_inf_strings_are_not_numbers(self):
        from fitslog.core import FLAG_INVALID_COORDINATE

        write_fits(self.root / "n.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": "nan", "RA": "inf", "AIRMASS": "nan", **CD_WCS,
        })
        rows, audits, _unreadable = scan_directory(self.root)
        row = row_for(rows, "n.fits")
        self.assertEqual(row["exptime_s"], "")
        self.assertEqual(row["ra_deg"], "")
        self.assertEqual(row["airmass"], "")
        self.assertIn(FLAG_MISSING_EXPTIME, flags_for(audits, "n.fits"))
        self.assertIn(FLAG_INVALID_COORDINATE, flags_for(audits, "n.fits"))

    def test_cli_unwritable_out_is_clean_error(self):
        from fitslog.cli import main

        write_fits(self.root / "one.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        rc = main(["scan", str(self.root), "--out",
                   str(self.root / "no-such-dir" / "log.csv")])
        self.assertEqual(rc, 2)


class TestCLI(TempTreeTestCase):
    def test_cli_scan_writes_csvs(self):
        from fitslog.cli import main

        write_fits(self.root / "one.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        out = self.root / "log.csv"
        audit = self.root / "audit.csv"
        rc = main(["scan", str(self.root), "--out", str(out),
                   "--audit", str(audit)])
        self.assertEqual(rc, 0)
        with open(out, newline="") as fh:
            rows = list(csv.DictReader(fh))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["object"], "M42")
        self.assertTrue(audit.exists())

    def test_cli_missing_directory_is_clean_error(self):
        from fitslog.cli import main

        rc = main(["scan", str(self.root / "does-not-exist")])
        self.assertEqual(rc, 2)


class TestUnreadableFolders(TempTreeTestCase):
    """Unreadable subfolders must be reported, never silently skipped."""

    def _fake_walk(self, unreadable_name="unreadable"):
        root = self.root
        unreadable = root / unreadable_name

        def walk(top, topdown=True, onerror=None, followlinks=False):
            yield (str(root), ["readable", unreadable_name], ["root.fits"])
            yield (str(root / "readable"), [], ["a.fits"])
            if onerror is not None:
                error = PermissionError(13, "Permission denied", str(unreadable))
                onerror(error)

        return walk

    def _build_tree(self):
        write_fits(self.root / "root.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        readable = self.root / "readable"
        readable.mkdir()
        write_fits(readable / "a.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        (self.root / "unreadable").mkdir()

    def test_readable_tree_reports_no_unreadable_folders(self):
        write_fits(self.root / "ok.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        rows, audits, unreadable = scan_directory(self.root)
        self.assertEqual(unreadable, [])
        self.assertEqual([r["file"] for r in rows], ["ok.fits"])

    def test_scan_names_unreadable_folder_and_keeps_readable_rows(self):
        self._build_tree()
        with mock.patch("fitslog.core.os.walk", self._fake_walk()):
            rows, _audits, unreadable = scan_directory(self.root)
        self.assertEqual([r["file"] for r in rows], ["root.fits", "a.fits"])
        self.assertEqual([item["folder"] for item in unreadable], ["unreadable"])
        self.assertTrue(unreadable[0]["detail"].startswith("PermissionError"))

    def test_cli_prints_folder_and_writes_audit_row(self):
        from fitslog.cli import main

        self._build_tree()
        out = self.root / "log.csv"
        audit = self.root / "audit.csv"
        buffer = io.StringIO()
        with mock.patch("fitslog.core.os.walk", self._fake_walk()), \
                redirect_stdout(buffer):
            rc = main(["scan", str(self.root), "--out", str(out),
                       "--audit", str(audit)])
        self.assertEqual(rc, 0)
        printed = buffer.getvalue()
        self.assertIn("Unreadable folders:", printed)
        self.assertIn("unreadable", printed)
        with open(out, newline="") as fh:
            log_rows = list(csv.DictReader(fh))
        self.assertEqual([row["file"] for row in log_rows],
                         ["root.fits", "a.fits"])
        with open(audit, newline="") as fh:
            audit_rows = list(csv.DictReader(fh))
        folder_rows = [r for r in audit_rows
                       if r["flag"] == "unreadable_folder"]
        self.assertEqual(len(folder_rows), 1)
        self.assertEqual(folder_rows[0]["folder"], "unreadable")
        self.assertEqual(folder_rows[0]["file"], "")

    @unittest.skipIf(os.name == "nt",
                     "chmod does not deny directory listing on Windows")
    def test_real_unreadable_directory_is_reported(self):
        if hasattr(os, "geteuid") and os.geteuid() == 0:
            self.skipTest("root ignores directory permissions")
        locked = self.root / "locked"
        locked.mkdir()
        write_fits(locked / "x.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        write_fits(self.root / "ok.fits", {
            "OBJECT": "M42", "DATE-OBS": "2026-01-01T22:00:00",
            "EXPTIME": 10.0, **CD_WCS,
        })
        os.chmod(locked, 0)
        try:
            rows, _audits, unreadable = scan_directory(self.root)
        finally:
            os.chmod(locked, 0o755)
        self.assertEqual([r["file"] for r in rows], ["ok.fits"])
        self.assertEqual([item["folder"] for item in unreadable], ["locked"])


if __name__ == "__main__":
    unittest.main()


class TestHtmlReport(unittest.TestCase):
    def test_scan_report_html(self):
        import subprocess
        import tempfile
        from pathlib import Path as _P
        from fitslog.cli import main as cli_main
        sample = _P(__file__).resolve().parent.parent / "examples"
        gen = sample / "generate_sample_tree.py"
        with tempfile.TemporaryDirectory() as td:
            tree = _P(td) / "tree"
            subprocess.run([sys.executable, str(gen), str(tree)],
                           check=True, capture_output=True)
            out = _P(td) / "report.html"
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli_main(["scan", str(tree), "--out",
                                 str(_P(td) / "log.csv"),
                                 "--report-html", str(out)])
            self.assertEqual(code, 0)
            page = out.read_text(encoding="utf-8")
        self.assertTrue(page.startswith("<!DOCTYPE html>"))
        self.assertIn("fitslog report", page)
        self.assertIn("PROBLEMS FOUND", page)
        self.assertIn("no_wcs", page)
        self.assertNotIn("<script", page)
