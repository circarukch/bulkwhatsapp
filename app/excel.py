"""Read an uploaded Excel or CSV file and pull out the phone numbers."""
import csv
import io
from dataclasses import dataclass, field

from openpyxl import load_workbook

from .phones import normalize

PHONE_HEADER_WORDS = ("mobile", "whatsapp", "phone", "msisdn", "contact", "cell", "number")


@dataclass
class ParseResult:
    phones: list[str] = field(default_factory=list)          # valid, de-duplicated, in file order
    rejected: list[tuple[int, str, str]] = field(default_factory=list)  # (row, value, reason)
    duplicates: int = 0
    rows_read: int = 0
    column_name: str = ""


class SheetError(ValueError):
    pass


def _read_rows(filename: str, content: bytes) -> list[list]:
    name = filename.lower()
    if name.endswith(".csv"):
        text = content.decode("utf-8-sig", errors="replace")
        return [row for row in csv.reader(io.StringIO(text))]
    if name.endswith((".xlsx", ".xlsm")):
        try:
            wb = load_workbook(io.BytesIO(content), read_only=True, data_only=True)
        except Exception as exc:  # corrupt or not really an Excel file
            raise SheetError("Could not open the Excel file. Save it as .xlsx and try again.") from exc
        ws = wb.worksheets[0]
        rows = [list(r) for r in ws.iter_rows(values_only=True)]
        wb.close()
        return rows
    if name.endswith(".xls"):
        raise SheetError("Old .xls files are not supported. Open it in Excel and save as .xlsx.")
    raise SheetError("Upload an .xlsx or .csv file.")


def _looks_like_header(row: list, country_code: str) -> bool:
    """A header row has some text and no valid phone number in it."""
    has_text = any(isinstance(v, str) and v.strip() for v in row)
    has_phone = any(normalize(v, country_code)[0] for v in row)
    return has_text and not has_phone


def _pick_column(header: list | None, rows: list[list], country_code: str) -> int:
    if header:
        # Strongest words first, so "Mobile" beats "Booking number".
        for word in PHONE_HEADER_WORDS:
            for idx, cell in enumerate(header):
                if isinstance(cell, str) and word in cell.lower():
                    return idx
    # No obvious header: choose the column with the most valid numbers.
    width = max((len(r) for r in rows[:200]), default=0)
    best, best_score = 0, -1
    for idx in range(width):
        score = sum(
            1 for r in rows[:200] if idx < len(r) and normalize(r[idx], country_code)[0]
        )
        if score > best_score:
            best, best_score = idx, score
    return best


def parse_sheet(filename: str, content: bytes, country_code: str = "91") -> ParseResult:
    rows = [r for r in _read_rows(filename, content) if any(v not in (None, "") for v in r)]
    if not rows:
        raise SheetError("The file is empty.")

    header = rows[0] if _looks_like_header(rows[0], country_code) else None
    data = rows[1:] if header else rows
    first_row_number = 2 if header else 1
    col = _pick_column(header, data, country_code)

    result = ParseResult(rows_read=len(data))
    result.column_name = str(header[col]) if header and col < len(header) else f"Column {col + 1}"
    seen: set[str] = set()
    for offset, row in enumerate(data):
        value = row[col] if col < len(row) else None
        phone, reason = normalize(value, country_code)
        if phone is None:
            result.rejected.append((first_row_number + offset, "" if value is None else str(value), reason))
        elif phone in seen:
            result.duplicates += 1
        else:
            seen.add(phone)
            result.phones.append(phone)

    if not result.phones:
        raise SheetError(
            f"No valid mobile numbers found in '{result.column_name}'. "
            "Put the numbers in a column named 'Mobile' or 'Phone'."
        )
    return result
