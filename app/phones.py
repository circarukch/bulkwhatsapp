"""Clean up phone numbers from Excel into the digits-only international
format WhatsApp expects, e.g. 919876543210."""
import re

INDIA_MOBILE = re.compile(r"^[6-9]\d{9}$")


def _to_text(value) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return ""
    if isinstance(value, float):
        # Excel often stores numbers as floats: 9876543210.0 or 9.87654321E9
        if value != value or value in (float("inf"), float("-inf")):
            return ""
        if value.is_integer():
            return str(int(value))
        return ""
    if isinstance(value, int):
        return str(value)
    return str(value).strip()


def normalize(value, default_country_code: str = "91") -> tuple[str | None, str | None]:
    """Return (phone, None) when valid, or (None, reason) when not."""
    text = _to_text(value)
    if not text:
        return None, "empty"

    has_plus = text.startswith("+")
    digits = re.sub(r"\D", "", text)
    if not digits:
        return None, "no digits"

    if has_plus or digits.startswith("00"):
        digits = digits[2:] if digits.startswith("00") and not has_plus else digits
        if default_country_code == "91" and digits.startswith("91"):
            if not INDIA_MOBILE.match(digits[2:]):
                return None, "not a valid Indian mobile number"
        elif not 8 <= len(digits) <= 15:
            return None, "wrong length"
        return digits, None

    if default_country_code == "91":
        if digits.startswith("0") and len(digits) == 11:
            digits = digits[1:]
        if len(digits) == 10:
            if INDIA_MOBILE.match(digits):
                return "91" + digits, None
            return None, "not a valid Indian mobile number"
        if len(digits) == 12 and digits.startswith("91"):
            if INDIA_MOBILE.match(digits[2:]):
                return digits, None
            return None, "not a valid Indian mobile number"
        return None, "wrong length"

    # Other default countries: accept national numbers by prefixing the code.
    digits = digits.lstrip("0")
    if digits.startswith(default_country_code) and 8 <= len(digits) <= 15:
        return digits, None
    full = default_country_code + digits
    if 8 <= len(full) <= 15:
        return full, None
    return None, "wrong length"
