"""fitslog: one clean night-log CSV from a tree of telescope FITS files."""

from .core import (
    ALIASES,
    COLUMNS,
    check_calibration_sets,
    format_calibration_report,
    format_tally_report,
    scan_directory,
    summarise,
    tally_directory,
    write_audit_csv,
    write_log_csv,
)

__version__ = "0.3.0"

__all__ = [
    "ALIASES",
    "COLUMNS",
    "check_calibration_sets",
    "format_calibration_report",
    "format_tally_report",
    "scan_directory",
    "summarise",
    "tally_directory",
    "write_audit_csv",
    "write_log_csv",
    "__version__",
]
