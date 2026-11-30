import io

import pytest
from openpyxl import Workbook

from app.excel import SheetError, parse_sheet
from app.phones import normalize


@pytest.mark.parametrize("raw, expected", [
    ("9876543210", "919876543210"),
    (9876543210, "919876543210"),
    (9876543210.0, "919876543210"),
    (9.87654321e9, "919876543210"),
    ("+91 98765 43210", "919876543210"),
    ("+91-98765-43210", "919876543210"),
    ("09876543210", "919876543210"),
    ("919876543210", "919876543210"),
    ("0091 9876543210", "919876543210"),
    ("+971 50 123 4567", "971501234567"),
])
def test_normalize_valid(raw, expected):
    assert normalize(raw) == (expected, None)


@pytest.mark.parametrize("raw", ["", None, "abc", "12345", "5876543210", "+91 1234567890", "98765432101234", True])
def test_normalize_invalid(raw):
    phone, reason = normalize(raw)
    assert phone is None and reason


def _xlsx(rows):
    wb = Workbook()
    for r in rows:
        wb.active.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_parse_xlsx_with_header_dedupes_and_rejects():
    content = _xlsx([
        ["Name", "Mobile No", "City"],
        ["Asha", 9876543210, "Mysuru"],
        ["Ravi", "+91 98765 43210", "Mysuru"],   # duplicate after cleaning
        ["Meena", "12345", "Hubli"],              # invalid
        ["Kiran", "8123456789", "Bengaluru"],
        [None, None, None],                        # blank row ignored
    ])
    result = parse_sheet("list.xlsx", content)
    assert result.column_name == "Mobile No"
    assert result.phones == ["919876543210", "918123456789"]
    assert result.duplicates == 1
    assert result.rejected == [(4, "12345", "wrong length")]
    assert result.rows_read == 4


def test_parse_csv_without_header_picks_best_column():
    content = b"Asha,9876543210\nRavi,8123456789\n"
    result = parse_sheet("list.csv", content)
    assert result.phones == ["919876543210", "918123456789"]


def test_parse_rejects_old_xls_and_empty():
    with pytest.raises(SheetError):
        parse_sheet("list.xls", b"whatever")
    with pytest.raises(SheetError):
        parse_sheet("list.csv", b"")
    with pytest.raises(SheetError):
        parse_sheet("list.csv", b"Name,Phone\nAsha,123\n")


def test_mobile_column_beats_booking_number():
    content = _xlsx([["Booking number", "Mobile"], ["8123456789", "9876543210"]])
    assert parse_sheet("list.xlsx", content).phones == ["919876543210"]
