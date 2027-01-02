"""Command-line interface for fitslog.

Usage:
    fitslog scan /data/night1 --out nightlog.csv [--audit audit.csv]
    fitslog match /data/lights --dark /data/darks --flat /data/flats
    fitslog tally /data/night1 [--out tally.csv]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__
from .core import (
    FLAG_UNREADABLE_FOLDER,
    TEMPERATURE_TOLERANCE_C,
    check_calibration_sets,
    find_fits_files,
    format_calibration_report,
    format_tally_report,
    scan_directory,
    summarise,
    tally_directory,
    write_audit_csv,
    write_log_csv,
    write_tally_csv,
)
from .report import build_html_report


def build_parser():
    parser = argparse.ArgumentParser(
        prog="fitslog",
        description=(
            "Turn a folder tree of telescope FITS files into one clean "
            "night-log CSV, with header keywords normalised across "
            "instruments, plus an audit of problem files; check whether "
            "calibration frames match the lights they will calibrate; or "
            "add up integration time per target."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    scan = sub.add_parser("scan", help="Scan a folder tree of FITS files.")
    scan.add_argument("path", help="Root folder to scan (recursed).")
    scan.add_argument(
        "--out",
        default="nightlog.csv",
        help="Where to write the night-log CSV (default: nightlog.csv).",
    )
    scan.add_argument(
        "--audit",
        default=None,
        help="Optional: also write the audit (one row per flag) to this CSV.",
    )
    scan.add_argument(
        "--report-html",
        default=None,
        metavar="PATH",
        help="Optional: also write one self-contained shareable HTML "
             "report page (verdict, flagged files, summary) to PATH.",
    )

    match = sub.add_parser(
        "match",
        help="Check calibration folders against a folder of lights.",
        description=(
            "Compare the headers of darks, flats, flat-darks and bias "
            "frames with the lights (flat-darks are compared with the "
            "flats when flats are supplied). Temperatures match within "
            f"±{TEMPERATURE_TOLERANCE_C:g} °C by default."
        ),
    )
    match.add_argument("lights", help="Folder of light frames (recursed).")
    match.add_argument(
        "--dark", action="append", default=[], metavar="DIR",
        help="Folder of dark frames. May be given more than once.",
    )
    match.add_argument(
        "--flat", action="append", default=[], metavar="DIR",
        help="Folder of flat frames. May be given more than once.",
    )
    match.add_argument(
        "--flat-dark", "--dark-flat", dest="flat_dark",
        action="append", default=[], metavar="DIR",
        help="Folder of flat-dark frames. May be given more than once.",
    )
    match.add_argument(
        "--bias", action="append", default=[], metavar="DIR",
        help="Folder of bias frames. May be given more than once.",
    )
    match.add_argument(
        "--temperature-tolerance", type=float,
        default=TEMPERATURE_TOLERANCE_C, metavar="DEGREES",
        help=(
            "Temperature match tolerance in °C "
            f"(default: {TEMPERATURE_TOLERANCE_C:g})."
        ),
    )

    tally = sub.add_parser(
        "tally",
        help="Add up integration time per target in a folder tree.",
        description=(
            "Sum the exposure time of the light frames under a folder, "
            "grouped by target (OBJECT) with a per-filter breakdown. "
            "Frames whose IMAGETYP marks them as flat, dark or bias are "
            "excluded and counted; frames with no usable exposure time "
            "are excluded and named."
        ),
    )
    tally.add_argument("path", help="Root folder to tally (recursed).")
    tally.add_argument(
        "--out", metavar="CSV",
        help="Also write per-filter subtotals and target totals to this CSV.",
    )
    return parser


def main(argv=None):
    args = build_parser().parse_args(argv)

    if args.command == "match":
        lights = Path(args.lights)
        calibration_sets = []
        for kind, paths in (
            ("dark", args.dark),
            ("flat", args.flat),
            ("flat-dark", args.flat_dark),
            ("bias", args.bias),
        ):
            calibration_sets.extend((kind, Path(path)) for path in paths)

        if args.temperature_tolerance < 0:
            print(
                "fitslog: temperature tolerance cannot be negative",
                file=sys.stderr,
            )
            return 2
        for path in [lights] + [path for _kind, path in calibration_sets]:
            if not path.is_dir():
                print(f"fitslog: not a directory: {path}", file=sys.stderr)
                return 2
        if not calibration_sets:
            print(
                "fitslog: match needs at least one calibration folder "
                "(--dark, --flat, --flat-dark or --bias)",
                file=sys.stderr,
            )
            return 2
        if not find_fits_files(lights):
            print(
                f"fitslog: no FITS files found in lights folder: {lights}",
                file=sys.stderr,
            )
            return 2

        try:
            light_profile, results = check_calibration_sets(
                lights,
                calibration_sets,
                tolerance=args.temperature_tolerance,
            )
        except (OSError, ValueError) as exc:
            print(f"fitslog: calibration check failed: {exc}", file=sys.stderr)
            return 2
        print(
            format_calibration_report(
                light_profile, results, tolerance=args.temperature_tolerance
            )
        )
        return 0 if all(result.verdict == "MATCH" for result in results) else 1

    if args.command == "tally":
        root = Path(args.path)
        if not root.is_dir():
            print(f"fitslog: not a directory: {root}", file=sys.stderr)
            return 2
        if not find_fits_files(root):
            print(
                f"fitslog: no FITS files found in folder: {root}",
                file=sys.stderr,
            )
            return 2
        result = tally_directory(root)
        print(format_tally_report(result))
        if args.out is not None:
            try:
                write_tally_csv(result, args.out)
            except OSError as exc:
                print(f"fitslog: cannot write output: {exc}", file=sys.stderr)
                return 2
        return 0

    if args.command == "scan":
        root = Path(args.path)
        if not root.is_dir():
            print(f"fitslog: not a directory: {root}", file=sys.stderr)
            return 2

        rows, audits, unreadable_folders = scan_directory(root)
        folder_audits = [
            {
                "file": "",
                "folder": item["folder"],
                "flag": FLAG_UNREADABLE_FOLDER,
                "detail": item["detail"],
            }
            for item in unreadable_folders
        ]
        try:
            write_log_csv(rows, args.out)
            if args.audit:
                write_audit_csv(audits + folder_audits, args.audit)
        except OSError as exc:
            print(f"fitslog: cannot write output: {exc}", file=sys.stderr)
            return 2

        summary, _flag_counts, _flagged = summarise(rows, audits)
        if args.report_html:
            findings = []
            for entry in audits:
                name = (str(Path(entry["folder"]) / entry["file"])
                        if entry["folder"] else entry["file"])
                findings.append(("warning", entry["flag"],
                                 f"{name}: {entry['detail']}" if entry.get("detail") else name))
            for item in unreadable_folders:
                findings.append(("error", FLAG_UNREADABLE_FOLDER,
                                 f"{item['folder'] or '.'}: {item['detail']}"))
            artefact = summary + "\n\nFiles scanned:\n" + "\n".join(
                sorted({(str(Path(r['folder']) / r['file']) if r.get('folder') else r['file'])
                        for r in rows})) if rows else summary
            page = build_html_report(
                tool="fitslog", version=__version__,
                repo_url="https://github.com/RakTikoo/fitslog",
                verdict_label="PROBLEMS FOUND" if findings else "PASS",
                verdict_class="invalid" if findings else "valid",
                summary=(f"Scanned {root}: {len(rows)} file(s) in the night "
                         f"log, {len(audits)} flagged file(s), "
                         f"{len(unreadable_folders)} unreadable folder(s)."),
                findings=findings,
                artefact_label="Night-log summary",
                artefact_text=artefact)
            try:
                Path(args.report_html).write_text(page, encoding="utf-8")
            except OSError as exc:
                print(f"fitslog: cannot write HTML report: {exc}", file=sys.stderr)
                return 2
            print(f"HTML report: {args.report_html}")
        print(summary)
        print(f"Night log: {args.out}")
        if args.audit:
            print(f"Audit: {args.audit}")
        if unreadable_folders:
            print("\nUnreadable folders:")
            for item in unreadable_folders:
                label = item["folder"] or "."
                print(f"  {label}: {item['detail']}")
        if audits:
            print("\nFlagged files:")
            by_file = {}
            for entry in audits:
                key = str(Path(entry["folder"]) / entry["file"]) if entry["folder"] else entry["file"]
                by_file.setdefault(key, []).append(entry["flag"])
            for name in sorted(by_file):
                print(f"  {name}: {', '.join(by_file[name])}")
        return 0

    return 2


if __name__ == "__main__":
    raise SystemExit(main())
