"""Turn one plain-English sentence into exactly one log request, or refuse with a reason.

The approach is deliberately plain: clean the text, cut out the time, the amount and the
durations (leaving placeholders), look for keywords, and check that exactly one kind of
entry is left. Anything unclear is rejected with a short sentence that can be read aloud.
A wrong entry in a baby's record is worse than a rejected one.
"""

from __future__ import annotations

import re
import unicodedata
from datetime import UTC, datetime, timedelta, tzinfo

from .errors import ParseError
from .models import BottleFeed, DiaperChange, Nursing, WriteRequest
from .timeparse import FUTURE_TOLERANCE, parse_when
from .units import AMOUNT_PATTERN, DURATION_PATTERN, normalize_numbers, parse_amount, parse_duration

MAX_NURSING_SIDE_S = 2 * 3600

# Example sentences used at the end of reasons.
EX_BOTTLE = "bottle 3 ounces"
EX_NURSING = "nursed left 10 minutes"
EX_DIAPER = "wet diaper"
EX_TIME = "bottle 3 ounces 10 minutes ago"

# --- patterns ----------------------------------------------------------------------------

_REL_RE = re.compile(
    rf"(?<![\w.:])(?:{DURATION_PATTERN}|(?:\d+(?:\.\d+)?|\.\d+)\s*(?:days?|d(?![a-z])))\s+ago(?![a-z])"
)
_DAYWORD = r"(?:yesterday|last\s+night)(?![a-z])"
_CLOCK_RE = re.compile(
    rf"(?:\b(?P<d1>{_DAYWORD})\s+)?(?:\bat\s+)?"
    r"(?<![\w.:])(?:(?P<h1>\d{1,2}):(?P<m1>\d{2})(?!\d)\s*(?P<p1>am|pm)?(?![a-z])"
    r"|(?P<h2>\d{1,2})\s*(?P<p2>am|pm)(?![a-z]))"
    rf"(?:\s+(?P<d2>{_DAYWORD}))?"
)
_AMOUNT_RE = re.compile(rf"(?<![\w.]){AMOUNT_PATTERN}")
_DURATION_RE = re.compile(rf"(?<![\w.]){DURATION_PATTERN}")

_UNCERTAIN_RE = re.compile(
    r"\b(?:no|not|never|didn'?t|don'?t|doesn'?t|wasn'?t|isn'?t|without|cancel|delete|undo"
    r"|remove|oops|mistake|wrong|actually|instead|maybe|probably|perhaps|guess|think|or)\b"
)
_MANY_RE = re.compile(r"\b(?:[2-9]|\d{2,})\s+(?:bottles|diapers|nappies|feeds|feedings)\b")

_FORMULA_RE = re.compile(r"\bformula\b")
_BREASTMILK_RE = re.compile(
    r"\b(?:breast\s*milk|pumped\s+(?:breast\s*)?milk|expressed(?:\s+(?:breast\s*)?milk)?|ebm)\b"
)
_PUMP_RE = re.compile(r"\bpump(?:s|ed|ing)?\b")
_DRY_RE = re.compile(r"\bdry\b")

_BOTTLE_RE = re.compile(r"\bbottle\w*")
_FEED_RE = re.compile(r"\b(?:feed|feeds|fed|feeding|feedings)\b")
_NURSE_RE = re.compile(r"\b(?:nurs(?:e|es|ed|ing)|breast\s*fe(?:d|ed\w*))\b")
_BOTTLE_CONTEXT_RE = re.compile(r"\b(?:drank|drink|drinks|ate|eat|took|had|gave|milk)\b")
_SIDE_RE = re.compile(r"\b(?:left|right|both)\b")
_RIGHT_ADVERB_RE = re.compile(
    r"\b(?:(?:all\s+)?right\s+(?=(?:away|after|before|then|when|back|there)\b)|all\s+right\b)"
)
_EACH_RE = re.compile(r"\b(?:each|apiece|per\s+side|a\s+side)\b")
_BIG_NUMBER_RE = re.compile(r"\b(?:hundreds?|thousands?|millions?)\b")
_DIAPER_RE = re.compile(r"\b(?:diapers?|nappy|nappies|diapering)\b")
_WET_RE = re.compile(r"\b(?:wet|pee|peed|pees|peepee|urine)\b")
_DIRTY_RE = re.compile(r"\b(?:dirty|poop|poopy|poopie|pooped|poops|poo|bm|stool|soiled)\b")
_KEYWORD_RES = [
    _FORMULA_RE, _BREASTMILK_RE, _BOTTLE_RE, _FEED_RE, _NURSE_RE, _BOTTLE_CONTEXT_RE, _SIDE_RE,
    _DIAPER_RE, _WET_RE, _DIRTY_RE,
]  # fmt: skip

_TIME_WORDS_RE = re.compile(
    r"\b(?:yesterday|tomorrow|tonight|today|morning|afternoon|evening|night|noon|midnight"
    r"|earlier|later|ago|before|since|until|last|next|monday|tuesday|wednesday"
    r"|thursday|friday|saturday|sunday|week|weeks|day|days|hour|hours|hr|hrs|minute"
    r"|minutes|min|mins|second|seconds|sec|secs)\b"
)
_FRACTION_WORDS_RE = re.compile(r"\b(?:half|quarter|third|couple|few|several|some|bit)\b")


def _fail(reason: str) -> ParseError:
    return ParseError(reason)


# --- cleaning and cutting ------------------------------------------------------------------


def _clean(text: str) -> str:
    t = text.lower().replace("’", "'")
    t = re.sub(r"\b([ap])\.\s*m\b\.?", r"\1m", t)
    t = t.replace("½", " 1/2").replace("¼", " 1/4").replace("¾", " 3/4")
    if any(ord(c) > 127 and unicodedata.category(c).startswith("N") for c in t):
        raise _fail("I can't read that number. Say it in plain digits, like 3.5 or 3 1/2.")
    t = re.sub(r"[^a-z0-9'.:/\s-]", " ", t)  # commas, quotes, ! ? and so on
    t = re.sub(r"\.(?!\d)", " ", t)  # full stops, but keep 3.5 and .5
    t = re.sub(r"\b(?:right|just)\s+now\b|\bnow\b", " ", t)  # "now" is the default anyway
    t, adverbs = _RIGHT_ADVERB_RE.subn(" ", t)  # "right away" is not the right side
    if adverbs and re.search(r"\b(?:left|right|both)\b", t):
        raise _fail(f"I couldn't tell if 'right' meant a side. Say, for example: {EX_NURSING}.")
    if _BIG_NUMBER_RE.search(t):
        raise _fail("Say the amount in digits, like: bottle 120 ml.")
    t = normalize_numbers(t)
    t = re.sub(r"[-/]", " ", t)
    if re.search(r"\bpoint\b", t):
        raise _fail("I couldn't read that number. Say it in digits, like 3.5 ounces.")
    t = re.sub(r"\b1\s+(?=bottle|diaper|nappy|side\b)", "", t)  # "one bottle", "one side"
    return re.sub(r"\s+", " ", t).strip()


def _placeholder(prefix: str, index: int) -> str:
    return f" zz{prefix}{chr(97 + index)} "


def _cut(pattern: re.Pattern[str], text: str, prefix: str) -> tuple[str, list[str]]:
    """Replace each match with a placeholder word; return the new text and the matches."""
    found: list[str] = []

    def swap(match: re.Match[str]) -> str:
        found.append(match.group(0))
        return _placeholder(prefix, len(found) - 1)

    return pattern.sub(swap, text), found


def _take_time(text: str, now: datetime, tz: tzinfo) -> tuple[str, datetime | None]:
    text, relative = _cut(_REL_RE, text, "rel")
    clocks = list(_CLOCK_RE.finditer(text))
    text = _CLOCK_RE.sub(" zzclock ", text)
    if len(relative) + len(clocks) > 1:
        raise _fail(f"I heard two times. Give just one, like: {EX_TIME}.")
    try:
        if relative:
            return text, parse_when(relative[0], now, tz)
        if clocks:
            m = clocks[0]
            hour, minute, ampm = m["h1"] or m["h2"], m["m1"] or "00", m["p1"] or m["p2"]
            day = re.sub(r"\s+", " ", m["d1"] or m["d2"] or "")
            if ampm is None and 1 <= int(hour) <= 12 and not hour.startswith("0"):
                raise _fail(
                    f"Is {hour}:{minute} AM or PM? Say, for example: {EX_BOTTLE} at {hour}:{minute} pm."
                )
            return text, parse_when(f"{day} {hour}:{minute} {ampm or ''}".strip(), now, tz)
    except ValueError as exc:
        raise _fail(str(exc)) from None
    return text, None


# --- the three kinds -----------------------------------------------------------------------


def _kinds(t: str, amounts: list[str], milk: bool) -> list[str]:
    """Which kinds of entry the sentence points at: any of bottle, nursing, diaper."""
    has_diaper = bool(_DIAPER_RE.search(t) or _WET_RE.search(t) or _DIRTY_RE.search(t))
    sides = bool(re.search(r"\b(?:left|right)\b", t)) or (
        not has_diaper and bool(re.search(r"\bboth\b", t))
    )
    kinds = []
    if _BOTTLE_RE.search(t) or milk or amounts:
        kinds.append("bottle")
    if _NURSE_RE.search(t) or (_FEED_RE.search(t) and sides):
        kinds.append("nursing")
    if has_diaper:
        kinds.append("diaper")
    return kinds


def _no_kind_reason(t: str) -> str:
    if _FEED_RE.search(t):
        return f"Was that a bottle or nursing? Say, for example: {EX_BOTTLE}, or {EX_NURSING}."
    if _SIDE_RE.search(t):
        return f"Left or right of what? Say, for example: {EX_NURSING}."
    return (
        f"I couldn't tell what to log. Try: {EX_BOTTLE}, {EX_NURSING}, or {EX_DIAPER}."
    )


def _bottle(t: str, amounts: list[str], durations: list[str], at: datetime | None, now) -> BottleFeed:
    if _SIDE_RE.search(t):
        raise _fail(f"That mixes a bottle with a nursing side. Say one thing, like: {EX_BOTTLE}.")
    if not amounts:
        raise _fail(f"How much? Try: {EX_BOTTLE}.")
    if not (_BOTTLE_RE.search(t) or _FEED_RE.search(t) or _BOTTLE_CONTEXT_RE.search(t)
            or _FORMULA_RE.search(t) or _BREASTMILK_RE.search(t)):  # fmt: skip
        raise _fail(f"I heard an amount but not what it was for. Try: {EX_BOTTLE}.")
    if len(amounts) > 1:
        raise _fail(f"I heard more than one amount. Log one bottle at a time, like: {EX_BOTTLE}.")
    if durations:
        raise _fail(f"Did you mean '{durations[0]} ago'? Say the time with ago, like: {EX_TIME}.")
    try:
        ml, unit = parse_amount(amounts[0])
    except ValueError as exc:
        raise _fail(str(exc)) from None
    formula, breast = bool(_FORMULA_RE.search(t)), bool(_BREASTMILK_RE.search(t))
    if formula and breast:
        raise _fail("I heard both formula and breast milk. Say just one, like: bottle 3 ounces formula.")
    milk = "formula" if formula else "breastmilk" if breast else None
    return BottleFeed(at=at or now, amount_ml=ml, unit=unit, milk=milk)


def _diaper(t: str, durations: list[str], at: datetime | None, now) -> DiaperChange:
    if re.search(r"\b(?:left|right)\b", t):
        raise _fail("That mixes a diaper with a nursing side. Say one thing, like: wet diaper.")
    if len(_DIAPER_RE.findall(t)) > 1:
        raise _fail("I heard more than one diaper. Log them one at a time, like: wet diaper.")
    if durations:
        raise _fail(f"Did you mean '{durations[0]} ago'? Say the time with ago, like: wet diaper 10 minutes ago.")
    wet, dirty = bool(_WET_RE.search(t)), bool(_DIRTY_RE.search(t))
    if _DRY_RE.search(t):
        if wet or dirty or re.search(r"\bboth\b", t):
            raise _fail("I heard dry and something else. Say just one, like: dry diaper.")
        kind = "dry"
    elif re.search(r"\bboth\b", t) or (wet and dirty):
        kind = "both"
    elif wet:
        kind = "wet"
    elif dirty:
        kind = "dirty"
    else:
        raise _fail("Was it wet or dirty? Say, for example: wet diaper or dirty diaper.")
    return DiaperChange(at=at or now, kind=kind)


def _pair_durations(t: str, seconds: list[float]) -> dict[str, float]:
    """Give each of two durations to left or right, by which word it sits next to."""
    events = sorted(
        [(m.start(), "side", m.group(0)) for m in re.finditer(r"\b(?:left|right)\b", t)]
        + [(m.start(), "dur", str(i)) for i, m in enumerate(re.finditer(r"\bzzdur[a-z]\b", t))]
    )
    sides_first = events[0][1] == "side"
    result: dict[str, float] = {}
    for pos, kind, value in events:
        if kind != "dur":
            continue
        if sides_first:
            earlier = [s for p, k, s in events if k == "side" and p < pos]
            side = earlier[-1] if earlier else None
        else:
            later = [s for p, k, s in events if k == "side" and p > pos]
            side = later[0] if later else None
        if side is None or side in result:
            break
        result[side] = seconds[int(value)]
    if len(result) != 2:
        raise _fail(f"I couldn't match the times to the sides. Say, for example: {EX_NURSING} right 5 minutes.")
    return result


def _nursing(
    t: str, durations: list[str], at: datetime | None, now: datetime, tz: tzinfo, each: bool = False
) -> Nursing:
    if len(_NURSE_RE.findall(t)) > 1:
        raise _fail(f"I heard more than one session. Say it in one go, like: {EX_NURSING} right 5 minutes.")
    words = _SIDE_RE.findall(t)
    sides = set(words)
    if len(words) != len(sides):
        raise _fail("I heard the same side twice. Say it once, like: nursed left 10 minutes.")
    if not sides:
        raise _fail(f"Which side, left, right or both? Try: {EX_NURSING}.")
    if "both" in sides and len(sides) > 1:
        raise _fail("I heard both sides and a single side. Say, for example: nursed both sides 10 minutes.")
    try:
        seconds = [parse_duration(d) for d in durations]
    except ValueError as exc:
        raise _fail(str(exc)) from None
    if any(s > MAX_NURSING_SIDE_S for s in seconds):
        raise _fail("That nursing time is over 2 hours. Please check and say it again.")

    left = right = None
    side = "both" if len(sides) > 1 else next(iter(sides))
    if each and (len(sides) == 1 and side != "both"):
        raise _fail("'Each' only works with both sides. Say, for example: nursed both sides 10 minutes each.")
    if len(seconds) > 2 or (len(seconds) == 2 and sides != {"left", "right"}):
        raise _fail(f"I heard too many times for that. Say, for example: {EX_NURSING} right 5 minutes.")
    if sides == {"left", "right"}:
        if len(seconds) == 1 and each:
            left = right = seconds[0]
        elif len(seconds) == 1:
            raise _fail(f"Which side was that time for? Say, for example: {EX_NURSING} right 5 minutes.")
        if len(seconds) == 2:
            paired = _pair_durations(t, seconds)
            left, right = paired["left"], paired["right"]
    elif seconds:
        if side == "both" and each:
            left = right = seconds[0]
        elif side == "both":
            left = right = seconds[0] / 2
        elif side == "left":
            left = seconds[0]
        else:
            right = seconds[0]

    if any(v is not None and v < 1 for v in (left, right)):
        raise _fail("That nursing time is too short. Please check and say it again.")
    total = (left or 0) + (right or 0)
    if at is None:  # spoken after the feed, so it started `total` ago
        at = (now.astimezone(UTC) - timedelta(seconds=total)).astimezone(tz)
    elif at.astimezone(UTC) + timedelta(seconds=total) - now.astimezone(UTC) > FUTURE_TOLERANCE:
        raise _fail("That session would end in the future. Say when it started.")
    return Nursing(at=at, left_duration_s=left, right_duration_s=right, side=side)


# --- entry point ---------------------------------------------------------------------------


def parse_command(text: str, now: datetime, tz: tzinfo) -> WriteRequest:
    """One sentence in, one BottleFeed, Nursing or DiaperChange out, or ParseError(reason)."""
    t = _clean(text or "")
    if not t:
        raise _fail(f"I didn't hear anything. Try: {EX_BOTTLE}.")
    if _UNCERTAIN_RE.search(t):
        raise _fail(f"That sounds unsure or like a correction, so I won't log it. Say one clear thing, like: {EX_BOTTLE}.")
    if _MANY_RE.search(t):
        raise _fail(f"One entry at a time, please. Try: {EX_BOTTLE}.")

    each = bool(_EACH_RE.search(t))
    t = _EACH_RE.sub(" ", t)
    t, at = _take_time(t, now, tz)
    t, amounts = _cut(_AMOUNT_RE, t, "amt")
    t, durations = _cut(_DURATION_RE, t, "dur")

    if _PUMP_RE.search(re.sub(_BREASTMILK_RE, " ", t)):
        raise _fail(f"Pumping can't be logged by voice yet. For a bottle of pumped milk say: {EX_BOTTLE} pumped milk.")
    milk = bool(_FORMULA_RE.search(t) or _BREASTMILK_RE.search(t))
    kinds = _kinds(t, amounts, milk)

    # Anything left over that looks like a number or a time was not understood.
    leftover = re.sub(r"\bzz[a-z]+\b", " ", t)
    for pattern in _KEYWORD_RES:
        leftover = pattern.sub(" ", leftover)
    if re.search(r"\d", leftover):
        number = re.search(r"\d+(?:\.\d+)?", leftover)[0]
        raise _fail(f"I heard {number} with no unit. Say ounces, ml or minutes, like: {EX_BOTTLE}.")
    if _TIME_WORDS_RE.search(leftover):
        raise _fail("I couldn't read the time. Say '10 minutes ago' or 'at 4:52 pm'.")
    if _FRACTION_WORDS_RE.search(leftover):
        raise _fail(f"I couldn't read that amount. Use a number, like: {EX_BOTTLE}.")

    if not kinds:
        raise _fail(_no_kind_reason(t))
    if len(kinds) > 1:
        names = {"bottle": "a bottle", "nursing": "nursing", "diaper": "a diaper"}
        both = " and ".join(names[k] for k in kinds)
        raise _fail(f"That mixes {both}. Log one thing at a time, like: {EX_BOTTLE}.")

    if each and kinds[0] != "nursing":
        raise _fail(f"One entry at a time, please. Try: {EX_BOTTLE}.")
    if kinds[0] == "bottle":
        return _bottle(t, amounts, durations, at, now)
    if kinds[0] == "diaper":
        return _diaper(t, durations, at, now)
    return _nursing(t, durations, at, now, tz, each)
