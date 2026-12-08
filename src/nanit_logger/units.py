"""Amounts and durations: reading them from words and writing them back.

Pure functions, no clock. The regex fragments at the top are shared with the parser so that
"what counts as an amount" is defined in exactly one place.
"""

from __future__ import annotations

import re

OZ_TO_ML = 29.5735
MAX_BOTTLE_OZ = 16
MAX_BOTTLE_ML = 500
MIN_BOTTLE_ML = 1
MAX_DURATION_S = 24 * 3600

# --- regex fragments (lowercase text) ---------------------------------------------------

_NUM = r"(?:\d+(?:\.\d+)?|\.\d+)"
_OZ_WORDS = r"(?:fl\s*)?(?:ounces?|ozs?)"
_ML_WORDS = r"(?:milliliters?|millilitres?|mls?)"
_H = r"(?:hours?|hrs?|h)(?![a-z])"
_M = r"(?:minutes?|mins?|m)(?![a-z])"
_S = r"(?:seconds?|secs?|s)(?![a-z])"

AMOUNT_PATTERN = rf"{_NUM}\s*(?:{_OZ_WORDS}|{_ML_WORDS})(?![a-z])"
DURATION_PATTERN = (
    r"(?:"
    r"(?:an?\s+)?half(?:\s+an)?\s+hour(?![a-z])"  # half an hour, half hour, a half hour
    rf"|(?:{_NUM}\s*|an?\s+)hours?\s+and\s+a\s+half(?![a-z])"  # an hour and a half
    rf"|{_NUM}\s*{_H}(?:\s*(?:and\s+)?{_NUM}\s*{_M})?(?:\s*(?:and\s+)?{_NUM}\s*{_S})?"
    rf"|{_NUM}\s*{_M}(?:\s*(?:and\s+)?{_NUM}\s*{_S})?"
    rf"|{_NUM}\s*{_S}"
    r"|an?\s+(?:hour|minute|min|second|sec)(?![a-z])"  # an hour, a minute
    r")"
)

_AMOUNT_RE = re.compile(rf"({_NUM})\s*(?:({_OZ_WORDS})|({_ML_WORDS}))")
_BARE_NUMBER_RE = re.compile(_NUM)
_DURATION_RE = re.compile(DURATION_PATTERN)
_PAIR_RE = re.compile(rf"({_NUM})\s*({_H}|{_M}|{_S})")
_HALF_HOUR_RE = re.compile(r"(?:an?\s+)?half(?:\s+an)?\s+hour(?![a-z])")
_AND_A_HALF_RE = re.compile(rf"(?:({_NUM})\s*|an?\s+)hours?\s+and\s+a\s+half")

# --- number words -----------------------------------------------------------------------

_ONES = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "seventeen": 17, "eighteen": 18,
    "nineteen": 19,
}  # fmt: skip
_TENS = {
    "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70,
    "eighty": 80, "ninety": 90,
}  # fmt: skip
_DIGIT_WORDS = "|".join(w for w, n in _ONES.items() if 1 <= n <= 9)
_NUMBER_WORD_RE = re.compile(
    rf"\b(?:(?P<tens>{'|'.join(_TENS)})(?:[\s-]+(?P<unit>{_DIGIT_WORDS}))?"
    rf"|(?P<small>{'|'.join(sorted(_ONES, key=len, reverse=True))}))\b"
)


def _fmt_number(x: float) -> str:
    return f"{x:.4f}".rstrip("0").rstrip(".")


def normalize_numbers(text: str) -> str:
    """Turn spoken numbers into digits: "two and a half ounces" -> "2.5 ounces".

    Handles number words up to ninety-nine, "3 1/2", "1/2", "3 point 5", "point 5", "N and a half",
    "half an ounce" and "an ounce". Anything else is left alone for the caller to judge.
    """
    t = text.lower()

    def words(m: re.Match[str]) -> str:
        if m.group("small"):
            return str(_ONES[m.group("small")])
        n = _TENS[m.group("tens")]
        if m.group("unit"):
            n += _ONES[m.group("unit")]
        return str(n)

    t = _NUMBER_WORD_RE.sub(words, t)
    t = re.sub(r"(\d+)\s+point\s+(\d+)", r"\1.\2", t)
    t = re.sub(r"(?<![\w.])point\s+(\d+)", r"0.\1", t)  # "point five" -> 0.5
    t = re.sub(
        r"(?<![\d./])(\d+)\s+(\d+)\s*/\s*(\d+)(?![\d/])",
        lambda m: _fmt_number(int(m[1]) + int(m[2]) / int(m[3])) if int(m[3]) else m[0],
        t,
    )
    t = re.sub(
        r"(?<![\d./])(\d+)\s*/\s*(\d+)(?![\d/])",
        lambda m: _fmt_number(int(m[1]) / int(m[2])) if int(m[2]) else m[0],
        t,
    )
    t = re.sub(
        r"(?<![\d.])(\d+(?:\.\d+)?)\s+and\s+a\s+half\b(?!\s+(?:an?\s+)?hour)",
        lambda m: _fmt_number(float(m[1]) + 0.5),
        t,
    )
    t = re.sub(r"\b(?:an?\s+)?half(?:\s+an?)?\s+(?=(?:ounces?|ozs?)(?![a-z]))", "0.5 ", t)
    t = re.sub(r"\ban?\s+(?=(?:ounces?|ozs?)(?![a-z]))", "1 ", t)
    return t


# --- amounts ----------------------------------------------------------------------------


def parse_amount(text: str) -> tuple[float, str]:
    """Return (millilitres, unit) for "3 oz", "90ml", "3.5 ounces". unit is "oz" or "ml"."""
    t = normalize_numbers(text.strip().lower().rstrip(".,!"))
    match = _AMOUNT_RE.fullmatch(t)
    if match is None:
        if _BARE_NUMBER_RE.fullmatch(t):
            raise ValueError("The amount needs a unit, oz or ml. Say, for example, 3 oz.")
        raise ValueError(f"I couldn't read the amount {text.strip()!r}. Say, for example, 3 oz.")
    value = float(match.group(1))
    if value <= 0:
        raise ValueError("The amount must be more than zero.")
    if value * (OZ_TO_ML if match.group(2) else 1) < MIN_BOTTLE_ML:
        raise ValueError("That amount is too small. Please check and say it again.")
    if match.group(2):
        if value > MAX_BOTTLE_OZ:
            raise ValueError(f"{_fmt_number(value)} oz is more than a bottle holds. Please check.")
        return value * OZ_TO_ML, "oz"
    if value > MAX_BOTTLE_ML:
        raise ValueError(f"{_fmt_number(value)} ml is more than a bottle holds. Please check.")
    return value, "ml"


def format_amount(ml: float, unit: str) -> str:
    """"3 oz", "3.5 oz" or "90 ml". Ounces go to the nearest quarter, ml to the whole ml."""
    if unit == "ml":
        return f"{round(ml)} ml"
    oz = round(ml / OZ_TO_ML * 4) / 4
    return f"{_fmt_number(oz)} oz"


# --- durations --------------------------------------------------------------------------


def parse_duration(text: str) -> float:
    """Seconds for "15m", "15 min", "1h30m", "90s", "an hour", "half an hour"."""
    t = normalize_numbers(text.strip().lower().rstrip(".,!"))
    t = t.replace(",", " ")
    if _BARE_NUMBER_RE.fullmatch(t):
        raise ValueError("The length of time needs a unit, like 15 min.")
    if not _HALF_HOUR_RE.fullmatch(t):
        t = re.sub(r"\ban?\s+(?=(?:hour|minute|min|second|sec)(?![a-z]))", "1 ", t)
    if _DURATION_RE.fullmatch(t) is None:
        raise ValueError(f"I couldn't read the length of time {text.strip()!r}. Say, e.g., 15 min.")
    if _HALF_HOUR_RE.fullmatch(t):
        seconds = 1800.0
    elif half := _AND_A_HALF_RE.fullmatch(t):
        seconds = (float(half.group(1) or 1) + 0.5) * 3600
    else:
        seconds = 0.0
        for number, unit in _PAIR_RE.findall(t):
            seconds += float(number) * {"h": 3600, "m": 60, "s": 1}[unit[0]]
    if seconds <= 0:
        raise ValueError("The length of time must be more than zero.")
    if seconds > MAX_DURATION_S:
        raise ValueError("That is more than 24 hours. Please check.")
    return seconds


def format_duration(seconds: float) -> str:
    """"45 sec", "15 min", "5.5 min", "1 hr 5 min", "2 hr"."""
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} sec"
    if seconds < 3600 and seconds % 60 == 30:
        # An odd total split over two sides: "6 min" each would read as a minute too many.
        return f"{seconds / 60:g} min"
    minutes = int(seconds / 60 + 0.5)
    hours, minutes = divmod(minutes, 60)
    if hours == 0:
        return f"{minutes} min"
    if minutes == 0:
        return f"{hours} hr"
    return f"{hours} hr {minutes} min"
