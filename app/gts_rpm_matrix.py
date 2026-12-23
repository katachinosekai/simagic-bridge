"""Encode the measured GTS RPM matrix and recover both palettes from paired reads."""

from dataclasses import dataclass


_REPORT_SIZE = 241
_REPORT_ID = 0x90
_STAGE_THRESHOLDS = slice(41, 50)
_REDLINE_THRESHOLD = 50
_MATRIX = slice(81, 171)
_LED_COUNT = 9
_COLUMN_COUNT = 10
_NORMAL_MODE = 0x05
_REDLINE_MODE = 0x0D
_OFF = b"\x95"


@dataclass(frozen=True)
class RpmPalette:
    widths: tuple[int, ...]
    normal: tuple[int, ...]
    redline: tuple[int, ...]
    enabled: bool
    threshold: int


def _valid_vector(values: tuple[int, ...], minimum: int, maximum: int) -> bool:
    return (isinstance(values, tuple) and len(values) == _LED_COUNT
            and all(type(value) is int and minimum <= value <= maximum for value in values))


def render_matrix(palette: RpmPalette, thresholds: tuple[int, ...]) -> bytes:
    """Render the 90 matrix bytes while retaining the measured width of every LED row."""
    if not _valid_vector(thresholds, 0, 100):
        raise ValueError("Enter nine GTS RPM stage thresholds from 0% to 100%")
    if not isinstance(palette, RpmPalette):
        raise ValueError("Expected a GTS RPM palette")
    if type(palette.threshold) is not int or not max(thresholds) <= palette.threshold <= 100:
        raise ValueError("Enter a redline threshold from the highest RPM stage through 100%")
    if (type(palette.enabled) is not bool or not _valid_vector(palette.widths, 1, _COLUMN_COUNT)
            or not _valid_vector(palette.normal, 1, 9) or not _valid_vector(palette.redline, 1, 9)):
        raise ValueError("Unsupported GTS RPM palette")

    prefix = 1 + sum(value >= palette.threshold for value in thresholds) if palette.enabled else 0
    rows = []
    for width, normal, redline in zip(palette.widths, palette.normal, palette.redline):
        normal_count = max(0, width - prefix)
        rows.append(bytes((redline << 4 | _REDLINE_MODE,)) * prefix
                    + bytes((normal << 4 | _NORMAL_MODE,)) * normal_count
                    + _OFF * (_COLUMN_COUNT - prefix - normal_count))
    return b"".join(rows)


def palette_from_pair(active: bytes, inactive: bytes) -> RpmPalette:
    """Recover an enabled palette from matched redline-on and redline-off reports."""
    if any(not isinstance(report, bytes) or len(report) != _REPORT_SIZE or report[0] != _REPORT_ID
           for report in (active, inactive)):
        raise ValueError("Expected two complete GTS lighting profile reports")
    if active[:_MATRIX.start] != inactive[:_MATRIX.start] or active[_MATRIX.stop:] != inactive[_MATRIX.stop:]:
        raise ValueError("The GTS lighting reports differ outside the RPM matrix")

    widths = []
    normal = []
    redline = []
    for start in range(_MATRIX.start, _MATRIX.stop, _COLUMN_COUNT):
        row = inactive[start:start + _COLUMN_COUNT].rstrip(_OFF)
        if not row or row != row[:1] * len(row) or row[0] & 0x0F != _NORMAL_MODE:
            raise ValueError("The redline-off report must reveal every normal RPM color and row width")
        widths.append(len(row))
        normal.append(row[0] >> 4)
        redline.append(active[start] >> 4)

    palette = RpmPalette(tuple(widths), tuple(normal), tuple(redline), True, active[_REDLINE_THRESHOLD])
    if render_matrix(palette, tuple(active[_STAGE_THRESHOLDS])) != active[_MATRIX]:
        raise ValueError("The redline-on report does not match the supported RPM matrix format")
    return palette
