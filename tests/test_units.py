import pytest

from nanit_logger.units import (
    OZ_TO_ML,
    format_amount,
    format_duration,
    normalize_numbers,
    parse_amount,
    parse_duration,
)


@pytest.mark.parametrize(
    "text, ml, unit",
    [
        ("3oz", 3 * OZ_TO_ML, "oz"),
        ("3 oz", 3 * OZ_TO_ML, "oz"),
        ("3.5 ounces", 3.5 * OZ_TO_ML, "oz"),
        ("4 ounce", 4 * OZ_TO_ML, "oz"),
        ("3 OZ", 3 * OZ_TO_ML, "oz"),
        ("90ml", 90, "ml"),
        ("90 mL", 90, "ml"),
        ("120 milliliters", 120, "ml"),
        ("120 millilitres", 120, "ml"),
        ("16 oz", 16 * OZ_TO_ML, "oz"),
        ("500 ml", 500, "ml"),
        ("two and a half ounces", 2.5 * OZ_TO_ML, "oz"),
    ],
)
def test_parse_amount(text, ml, unit):
    got_ml, got_unit = parse_amount(text)
    assert got_unit == unit
    assert got_ml == pytest.approx(ml)


@pytest.mark.parametrize(
    "text, fragment",
    [
        ("3", "unit"),
        ("0 oz", "more than zero"),
        ("0ml", "more than zero"),
        ("-3 oz", "read the amount"),
        ("17 oz", "more than a bottle"),
        ("501 ml", "more than a bottle"),
        ("lots", "read the amount"),
        ("", "read the amount"),
    ],
)
def test_parse_amount_rejects(text, fragment):
    with pytest.raises(ValueError, match=fragment):
        parse_amount(text)


@pytest.mark.parametrize(
    "text, seconds",
    [
        ("15m", 900),
        ("15 min", 900),
        ("15 minutes", 900),
        ("1h", 3600),
        ("1 hour", 3600),
        ("1h30m", 5400),
        ("1 hour 5 minutes", 3900),
        ("1 hour and 30 minutes", 5400),
        ("90s", 90),
        ("45 seconds", 45),
        ("an hour", 3600),
        ("half an hour", 1800),
        ("an hour and a half", 5400),
        ("two hours", 7200),
        ("1.5 hours", 5400),
    ],
)
def test_parse_duration(text, seconds):
    assert parse_duration(text) == seconds


@pytest.mark.parametrize("text", ["15", "0 min", "soon", "", "25 hours"])
def test_parse_duration_rejects(text):
    with pytest.raises(ValueError):
        parse_duration(text)


@pytest.mark.parametrize(
    "ml, unit, expected",
    [
        (88.72, "oz", "3 oz"),
        (3.5 * OZ_TO_ML, "oz", "3.5 oz"),
        (3.25 * OZ_TO_ML, "oz", "3.25 oz"),
        (3.1 * OZ_TO_ML, "oz", "3 oz"),
        (3.2 * OZ_TO_ML, "oz", "3.25 oz"),
        (90, "ml", "90 ml"),
        (89.6, "ml", "90 ml"),
        (3 * OZ_TO_ML, "ml", "89 ml"),
    ],
)
def test_format_amount(ml, unit, expected):
    assert format_amount(ml, unit) == expected


@pytest.mark.parametrize(
    "seconds, expected",
    [
        (45, "45 sec"),
        (60, "1 min"),
        (330, "5.5 min"),
        (900, "15 min"),
        (3600, "1 hr"),
        (3900, "1 hr 5 min"),
        (7500, "2 hr 5 min"),
    ],
)
def test_format_duration(seconds, expected):
    assert format_duration(seconds) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("three ounces", "3 ounces"),
        ("twenty five minutes", "25 minutes"),
        ("twenty-five minutes", "25 minutes"),
        ("two and a half ounces", "2.5 ounces"),
        ("3 1/2 oz", "3.5 oz"),
        ("three point five oz", "3.5 oz"),
        ("a half ounce", "0.5 ounce"),
        ("an ounce", "1 ounce"),
    ],
)
def test_normalize_numbers(text, expected):
    assert normalize_numbers(text) == expected


@pytest.mark.parametrize(
    "text, expected",
    [
        ("point five oz", "0.5 oz"),
        ("point 5 oz", "0.5 oz"),
        ("three point five oz", "3.5 oz"),
        ("3 point 5 oz", "3.5 oz"),
    ],
)
def test_normalize_point(text, expected):
    assert normalize_numbers(text) == expected


@pytest.mark.parametrize("text", ["0.01 ml", "0.5 ml", ".4 ml", "0.03 oz"])
def test_tiny_amounts_are_rejected(text):
    with pytest.raises(ValueError, match="too small"):
        parse_amount(text)


def test_leading_decimal_point_amount():
    assert parse_amount(".5 oz")[0] == pytest.approx(0.5 * OZ_TO_ML)
    assert parse_amount("1 ml") == (1, "ml")
