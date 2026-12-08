from datetime import UTC, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from nanit_logger.errors import ParseError
from nanit_logger.models import BottleFeed, DiaperChange, Nursing
from nanit_logger.parser import parse_command
from nanit_logger.units import OZ_TO_ML

TZ = ZoneInfo("America/New_York")
NOW = datetime(2026, 12, 5, 16, 52, tzinfo=TZ)


def ago(minutes):
    return NOW - timedelta(minutes=minutes)


def at(hour, minute):
    return datetime(2026, 12, 5, hour, minute, tzinfo=TZ)


def bottle(oz=None, *, ml=None, at=NOW, milk=None):
    if ml is None:
        return BottleFeed(at=at, amount_ml=oz * OZ_TO_ML, unit="oz", milk=milk)
    return BottleFeed(at=at, amount_ml=ml, unit="ml", milk=milk)


def nursing(side, left=None, right=None, at=NOW):
    return Nursing(at=at, side=side, left_duration_s=left, right_duration_s=right)


def diaper(kind, at=NOW):
    return DiaperChange(at=at, kind=kind)


def same(got, want):
    assert type(got) is type(want)
    assert got.at == want.at
    assert got.note is None
    if isinstance(want, BottleFeed):
        assert got.amount_ml == pytest.approx(want.amount_ml)
        assert (got.unit, got.milk) == (want.unit, want.milk)
    elif isinstance(want, Nursing):
        assert got.side == want.side
        assert got.left_duration_s == want.left_duration_s
        assert got.right_duration_s == want.right_duration_s
    else:
        assert got.kind == want.kind


BOTTLES = [
    # the examples from the brief
    ("bottle 3 ounces 10 minutes ago", bottle(3, at=ago(10))),
    ("feed 3 oz", bottle(3)),
    ("fed him 3 ounces", bottle(3)),
    # units and spellings
    ("bottle 3 ounces", bottle(3)),
    ("Bottle 3 oz.", bottle(3)),
    ("bottle 3oz", bottle(3)),
    ("bottle 4 ounce", bottle(4)),
    ("bottle 3.5 ounces", bottle(3.5)),
    ("bottle 3 1/2 ounces", bottle(3.5)),
    ("bottle 90ml", bottle(ml=90)),
    ("bottle 90 mL", bottle(ml=90)),
    ("bottle 120 milliliters", bottle(ml=120)),
    ("feeding 90 ml", bottle(ml=90)),
    # number words
    ("bottle three ounces", bottle(3)),
    ("bottle two and a half ounces", bottle(2.5)),
    ("bottle a half ounce", bottle(0.5)),
    ("bottle half an ounce", bottle(0.5)),
    ("bottle one ounce", bottle(1)),
    ("bottle an ounce", bottle(1)),
    ("bottle three point five ounces", bottle(3.5)),
    ("bottle twenty five ml", bottle(ml=25)),
    # dictation fillers and punctuation
    ("Robin had a bottle 3 ounces", bottle(3)),
    ("log a bottle of 3 ounces please", bottle(3)),
    ("just fed him 4 oz", bottle(4)),
    ("BOTTLE 3 OUNCES!", bottle(3)),
    ("Okay, bottle, 3 ounces.", bottle(3)),
    ("he drank 3 ounces", bottle(3)),
    ("one bottle 3 ounces", bottle(3)),
    ("bottle 3 ounces just now", bottle(3)),
    # milk type
    ("bottle 3 ounces formula", bottle(3, milk="formula")),
    ("bottle of formula 3 ounces", bottle(3, milk="formula")),
    ("3 ounces of formula", bottle(3, milk="formula")),
    ("bottle 3 oz of breast milk", bottle(3, milk="breastmilk")),
    ("bottle 3 oz breastmilk", bottle(3, milk="breastmilk")),
    ("bottle 3 oz pumped milk", bottle(3, milk="breastmilk")),
    ("bottle 100 ml expressed", bottle(ml=100, milk="breastmilk")),
    # relative times
    ("bottle three ounces ten minutes ago", bottle(3, at=ago(10))),
    ("bottle 3 oz an hour ago", bottle(3, at=ago(60))),
    ("bottle 3 oz half an hour ago", bottle(3, at=ago(30))),
    ("bottle 3 oz 2 hours ago", bottle(3, at=ago(120))),
    ("bottle 3 oz 1h30m ago", bottle(3, at=ago(90))),
    ("bottle 3 oz an hour and a half ago", bottle(3, at=ago(90))),
    ("ten minutes ago bottle 3 ounces", bottle(3, at=ago(10))),
    ("bottle 3 oz 45 seconds ago", bottle(3, at=NOW - timedelta(seconds=45))),
    # clock times
    ("bottle 3 oz at 4:30 pm", bottle(3, at=at(16, 30))),
    ("bottle 3 oz at 4:30 PM", bottle(3, at=at(16, 30))),
    ("bottle 3 oz at 3pm", bottle(3, at=at(15, 0))),
    ("bottle 3 oz at 3 p.m.", bottle(3, at=at(15, 0))),
    ("bottle 3 oz at 14:15", bottle(3, at=at(14, 15))),
    ("bottle 3 oz at 08:15", bottle(3, at=at(8, 15))),
    ("bottle 3 oz at 8:15 am", bottle(3, at=at(8, 15))),
    ("at 4:52 pm bottle 3 ounces", bottle(3, at=at(16, 52))),
]

NURSING = [
    ("nursed left", nursing("left")),
    ("nursed right", nursing("right")),
    ("nursed both", nursing("both")),
    ("nurse right side 15 minutes", nursing("right", right=900, at=ago(15))),
    ("breastfed both sides", nursing("both")),
    ("nursed left 10 minutes right 5 minutes", nursing("both", 600, 300, at=ago(15))),
    ("nursed left 15 minutes", nursing("left", left=900, at=ago(15))),
    ("nursed left 10 minutes 15 minutes ago", nursing("left", left=600, at=ago(15))),
    ("nursed both 20 minutes", nursing("both", 600, 600, at=ago(20))),
    ("nursing left side for 15 minutes", nursing("left", left=900, at=ago(15))),
    (
        "nursed left side for ten minutes and right side for five minutes",
        nursing("both", 600, 300, at=ago(15)),
    ),
    ("10 minutes left 5 minutes right nursed", nursing("both", 600, 300, at=ago(15))),
    ("nursed right 5 minutes left 10 minutes", nursing("both", 600, 300, at=ago(15))),
    ("Breastfed left 12 min", nursing("left", left=720, at=ago(12))),
    ("nursed right 1 hour", nursing("right", right=3600, at=ago(60))),
    ("nursed left an hour", nursing("left", left=3600, at=ago(60))),
    ("nursed left 90 seconds", nursing("left", left=90, at=NOW - timedelta(seconds=90))),
    ("nursed left 15 minutes at 4:30 pm", nursing("left", left=900, at=at(16, 30))),
    ("nursed left at 4:30 pm", nursing("left", at=at(16, 30))),
    ("nursed left 10 minutes an hour ago", nursing("left", left=600, at=ago(60))),
    ("fed left", nursing("left")),
    ("feed right side 10 min", nursing("right", right=600, at=ago(10))),
    ("nursed left and right", nursing("both")),
    ("Robin nursed left 10 minutes please", nursing("left", left=600, at=ago(10))),
    ("nursed both sides ten minutes ten minutes ago", nursing("both", 300, 300, at=ago(10))),
    ("nursed left ten minutes", nursing("left", left=600, at=ago(10))),
    ("breast feeding right 8 minutes", nursing("right", right=480, at=ago(8))),
    # each side
    ("nursed both sides 10 minutes each", nursing("both", 600, 600, at=ago(20))),
    ("nursed both 10 min each side", nursing("both", 600, 600, at=ago(20))),
    ("nursed both sides 10 minutes apiece", nursing("both", 600, 600, at=ago(20))),
    ("nursed both 10 minutes per side", nursing("both", 600, 600, at=ago(20))),
    ("nursed both 10 minutes a side", nursing("both", 600, 600, at=ago(20))),
    ("nursed left and right 10 minutes each", nursing("both", 600, 600, at=ago(20))),
    ("nursed both 10 minutes each 30 minutes ago", nursing("both", 600, 600, at=ago(30))),
    # "right" as a word that is not a side
    ("nursed right 10 minutes", nursing("right", right=600, at=ago(10))),
    ("nursed right side", nursing("right")),
    ("nursed left right now", nursing("left")),
    # clock times with a day
    ("bottle 3 oz at 4:52 pm yesterday", bottle(3, at=at(16, 52) - timedelta(days=1))),
    ("bottle 3 oz yesterday at 4:52 pm", bottle(3, at=at(16, 52) - timedelta(days=1))),
    ("bottle 3 oz yesterday 8:15 am", bottle(3, at=at(8, 15) - timedelta(days=1))),
    ("bottle 3 oz last night at 11:45 pm", bottle(3, at=at(23, 45) - timedelta(days=1))),
    ("wet diaper last night at 9 pm", diaper("wet", at=at(21, 0) - timedelta(days=1))),
    ("bottle 3 oz at 4:52pm", bottle(3, at=at(16, 52))),
    # leading decimal point, point words, unicode fractions
    ("bottle .5 oz", bottle(0.5)),
    ("bottle point five ounces", bottle(0.5)),
    ("bottle 4 oz .5 hours ago", bottle(4, at=ago(30))),
    ("bottle 4 oz point five hours ago", bottle(4, at=ago(30))),
    ("bottle 3.5 oz", bottle(3.5)),
    ("bottle 3½ ounces", bottle(3.5)),
    ("bottle 2 ¼ oz", bottle(2.25)),
    ("bottle ¾ oz", bottle(0.75)),
    ("bottle 4 oz 1 ½ hours ago", bottle(4, at=ago(90))),
    ("nursed left 10½ minutes", nursing("left", left=630, at=NOW - timedelta(seconds=630))),
    ("bottle 3 oz. ", bottle(3)),
]

DIAPERS = [
    ("wet diaper", diaper("wet")),
    ("dry diaper", diaper("dry")),
    ("the diaper was dry 10 minutes ago", diaper("dry", at=ago(10))),
    ("pee", diaper("wet")),
    ("dirty diaper", diaper("dirty")),
    ("poop", diaper("dirty")),
    ("poopy diaper", diaper("dirty")),
    ("poo", diaper("dirty")),
    ("wet and dirty", diaper("both")),
    ("pee and poop", diaper("both")),
    ("wet and dirty diaper", diaper("both")),
    ("diaper both", diaper("both")),
    ("both diaper", diaper("both")),
    ("Changed a wet diaper", diaper("wet")),
    ("log a dirty diaper please", diaper("dirty")),
    ("diaper change dirty", diaper("dirty")),
    ("WET DIAPER!", diaper("wet")),
    ("Robin pooped", diaper("dirty")),
    ("Robin peed", diaper("wet")),
    ("wet diaper 10 minutes ago", diaper("wet", at=ago(10))),
    ("poop ten minutes ago", diaper("dirty", at=ago(10))),
    ("wet diaper at 4:52 pm", diaper("wet", at=at(16, 52))),
    ("dirty diaper an hour ago", diaper("dirty", at=ago(60))),
    ("poop and pee 5 minutes ago", diaper("both", at=ago(5))),
    ("wet diaper at 2pm", diaper("wet", at=at(14, 0))),
    ("a wet diaper half an hour ago", diaper("wet", at=ago(30))),
]


@pytest.mark.parametrize("text, expected", BOTTLES + NURSING + DIAPERS)
def test_accepts(text, expected):
    same(parse_command(text, NOW, TZ), expected)


def test_enough_accepted_cases():
    assert len(BOTTLES) + len(NURSING) + len(DIAPERS) >= 60


def test_results_are_timezone_aware():
    for text in ("bottle 3 ounces", "nursed left 10 minutes", "wet diaper 5 minutes ago"):
        assert parse_command(text, NOW, TZ).at.tzinfo is not None


REJECTED = [
    # nothing or nonsense
    "",
    "   ",
    "hello there",
    "changed him",
    # bottle problems
    "bottle",
    "bottle formula",
    "bottle 3",
    "3 ounces",
    "3 oz",
    "bottle 0 ounces",
    "bottle 20 ounces",
    "bottle 600 ml",
    "bottle 3 oz 4 oz",
    "bottle 3 oz 90 ml",
    "bottle 3 oz 10 minutes",
    "bottle 3 oz and a half",
    "two bottles 3 ounces",
    "bottle 3 or 4 ounces",
    "maybe 3 ounces bottle",
    "bottle 3 oz formula breast milk",
    "pumped 4 ounces",
    "no bottle",
    # feed without a kind
    "feed",
    "fed",
    "feeding",
    # nursing problems
    "nursed",
    "nursed 10 minutes",
    "left 10 minutes",
    "nursed left right 10 minutes",
    "nursed left 10 minutes left 5 minutes",
    "nursed left 10 minutes 5 minutes",
    "nursed left side both sides",
    "nursed left 3 oz",
    "breastfed 3 oz",
    "nursed left 200 minutes",
    "nursed left and nursed right",
    # diaper problems
    "diaper",
    "diaper change",
    "wet or dirty diaper",
    "dry wet diaper",
    "dry dirty diaper",
    "wet diaper dirty diaper",
    "wet diaper 10 minutes",
    "wet diaper left side",
    # mixed kinds
    "bottle 3 oz and wet diaper",
    "wet diaper nursed left",
    "bottle 3 oz nursed left",
    "bottle 3 ounces poop",
    # times
    "wet diaper at 5:30 pm",
    "bottle 3 oz at 4:30",
    "bottle 3 oz yesterday",
    "bottle 3 ounces tomorrow",
    "bottle 3 oz 8 days ago",
    "bottle 3 oz 10 minutes ago 20 minutes ago",
    "bottle 3 oz at 4:30 pm at 5:30 pm",
    "nursed left 15 minutes ago 10 minutes ago",
    "bottle 3 oz last night",
    # nursing session that would end in the future
    "nursed left 15 minutes 10 minutes ago",
    "nursed both 30 minutes 10 minutes ago",
    # each is for both sides only
    "bottles 3 oz each",
    "bottle 3 oz each",
    "wet diaper each",
    "nursed left 10 minutes each",
    # right as an adverb is not a side
    "fed him right away",
    "fed right after her bath",
    "nursed right after waking",
    "nursed left right after waking",
    "nursed right then left 5 minutes",
    # numbers that cannot be read exactly
    "bottle a hundred and twenty ml",
    "bottle hundred twenty ml",
    "bottle two hundred ml",
    "bottle one thousand ml",
    "bottle point ounces",
    "bottle 3 oz point hours ago",
    "bottle ⅓ oz",
    "bottle 2⅔ oz",
    "bottle ⅛ oz",
    "bottle ３ oz",
    "nursed left ⅓ hour",
    # too small
    "bottle 0.01 ml",
    "bottle .4 ml",
    "bottle 0.03 oz",
    "nursed left 0.4 seconds",
    # day words need a clock time
    "bottle 3 oz last night at 1 am",
    "bottle 3 oz yesterday 10 minutes ago",
]


@pytest.mark.parametrize("text", REJECTED)
def test_rejects(text):
    with pytest.raises(ParseError) as excinfo:
        parse_command(text, NOW, TZ)
    reason = str(excinfo.value)
    assert reason and len(reason) < 160
    assert reason.endswith((".", "?", "'"))


def test_enough_rejected_cases():
    assert len(REJECTED) >= 30


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("bottle", r"How much\? Try: bottle 3 ounces\."),
        ("bottle formula", "How much"),
        ("feed", "bottle or nursing"),
        ("nursed", "Which side"),
        ("nursed 10 minutes", "Which side"),
        ("diaper", "wet or dirty"),
        ("diaper change", "wet or dirty"),
        ("", "didn't hear anything"),
        ("bottle 3 oz 4 oz", "more than one amount"),
        ("bottle 3 oz and wet diaper", "mixes a bottle and a diaper"),
        ("nursed left 3 oz", "mixes a bottle and nursing"),
        ("wet diaper at 5:30 pm", "in the future"),
        ("wet diaper at 5:30 pm", "say yesterday at 5:30 pm"),
        ("nursed left 15 minutes 10 minutes ago", "end in the future"),
        ("bottles 3 oz each", "One entry at a time"),
        ("fed him right away", "bottle or nursing"),
        ("nursed right after waking", "Which side"),
        ("bottle a hundred ml", "in digits"),
        ("bottle ⅓ oz", "plain digits"),
        ("bottle 0.01 ml", "too small"),
        ("nursed left 0.4 seconds", "too short"),
        ("bottle 3 oz at 4:30", "AM or PM"),
        ("bottle 3 oz 10 minutes", "10 minutes ago"),
        ("bottle 3", "no unit"),
        ("bottle 20 ounces", "more than a bottle"),
        ("bottle 0 ounces", "more than zero"),
        ("bottle 3 oz 8 days ago", "7 days"),
        ("bottle 3 oz yesterday", "couldn't read the time"),
        ("wet or dirty diaper", "unsure"),
        ("nursed left right 10 minutes", "Which side was that time for"),
        ("pumped 4 ounces", "Pumping"),
        ("3 ounces", "not what it was for"),
        ("dry wet diaper", "dry and something else"),
    ],
)
def test_reason_is_helpful(text, fragment):
    with pytest.raises(ParseError, match=fragment):
        parse_command(text, NOW, TZ)


def test_reasons_with_examples_say_what_to_say():
    for text in ("bottle", "nursed", "diaper", "feed", "3 ounces", "bottle 3 oz 10 minutes"):
        with pytest.raises(ParseError, match="Try:|Say|say|like:"):
            parse_command(text, NOW, TZ)


def test_nursing_start_is_now_minus_total_duration():
    got = parse_command("nursed left 10 minutes right 5 minutes", NOW, TZ)
    assert got.at == NOW - timedelta(minutes=15)


def test_explicit_time_is_the_start_of_nursing():
    got = parse_command("nursed left 10 minutes 15 minutes ago", NOW, TZ)
    assert got.at == NOW - timedelta(minutes=15)
    assert got.left_duration_s == 600


def test_duration_and_ago_are_different_things():
    duration_only = parse_command("nursed left 15 minutes", NOW, TZ)
    time_only = parse_command("nursed left 15 minutes ago", NOW, TZ)
    assert (duration_only.left_duration_s, time_only.left_duration_s) == (900, None)
    assert duration_only.at == time_only.at == ago(15)


def test_both_with_one_duration_splits_evenly():
    got = parse_command("nursed both 15 minutes", NOW, TZ)
    assert (got.left_duration_s, got.right_duration_s) == (450, 450)


def test_a_breast_milk_bottle_is_a_bottle_not_nursing():
    got = parse_command("bottle 3 ounces breast milk", NOW, TZ)
    assert isinstance(got, BottleFeed) and got.milk == "breastmilk"


def test_amount_keeps_the_unit_the_person_used():
    assert parse_command("bottle 90 ml", NOW, TZ).unit == "ml"
    assert parse_command("bottle 3 oz", NOW, TZ).unit == "oz"


def test_now_must_not_be_read_from_the_clock():
    other = datetime(2030, 1, 1, 9, 0, tzinfo=TZ)
    assert parse_command("wet diaper", other, TZ).at == other


def test_each_side_adds_up_to_the_start_time():
    got = parse_command("nursed both sides 10 minutes each", NOW, TZ)
    assert (got.left_duration_s, got.right_duration_s) == (600, 600)
    assert got.at == NOW - timedelta(minutes=20)


def test_both_without_each_still_splits_evenly():
    got = parse_command("nursed both 20 minutes", NOW, TZ)
    assert (got.left_duration_s, got.right_duration_s) == (600, 600)


def test_session_ending_exactly_now_is_fine():
    got = parse_command("nursed left 10 minutes 10 minutes ago", NOW, TZ)
    assert got.at == ago(10)


def test_clock_time_at_12_30_am_suggests_yesterday():
    now = datetime(2026, 12, 5, 0, 30, tzinfo=TZ)
    with pytest.raises(ParseError, match=r"11:45 PM\) is in the future.*yesterday at 11:45 pm"):
        parse_command("bottle 3 oz at 11:45 pm", now, TZ)
    got = parse_command("bottle 3 oz at 11:45 pm yesterday", now, TZ)
    assert got.at == datetime(2026, 12, 4, 23, 45, tzinfo=TZ)


def test_yesterday_clock_is_still_limited_to_seven_days():
    # yesterday is always inside the limit, so just check the day is the previous local day
    now = datetime(2026, 3, 9, 0, 30, tzinfo=TZ)  # the day after spring forward
    got = parse_command("bottle 3 oz yesterday at 11:45 pm", now, TZ)
    assert got.at.utcoffset() == timedelta(hours=-4) and got.at.day == 8


def test_nursing_start_is_elapsed_time_across_fall_back():
    now = datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=TZ)  # second 1:30, EST
    got = parse_command("nursed left 60 minutes", now, TZ)
    assert got.at.astimezone(UTC) == now.astimezone(UTC) - timedelta(hours=1)


def test_ambiguous_clock_time_is_refused_in_a_sentence():
    now = datetime(2026, 11, 1, 1, 45, fold=1, tzinfo=TZ)
    with pytest.raises(ParseError, match="happens twice"):
        parse_command("bottle 3 oz at 1:30 am", now, TZ)
