import csv
import io
import json
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from nanit_logger.export import COLUMNS, to_csv, to_json
from nanit_logger.models import Entry
from nanit_logger.units import OZ_TO_ML

TZ = ZoneInfo("America/New_York")


def utc(day, hour, minute):
    return datetime(2026, 12, day, hour, minute, tzinfo=UTC)


BOTTLE = Entry(
    uid="b1", type="bottle_feed", time=utc(5, 21, 52), baby_uid="baby",
    feed_amount_ml=3 * OZ_TO_ML, comment="TEST", logged_by="Mom",
    raw={"id": "b1", "type": "bottle_feed", "extra": {"kept": True}},
)  # fmt: skip
NURSING = Entry(
    uid="n1", type="nursing", time=utc(5, 12, 5), baby_uid="baby",
    left_duration_s=600, right_duration_s=330, raw={"id": "n1"},
)  # fmt: skip
DIAPER = Entry(uid="d1", type="diaper_change", time=utc(6, 4, 30), baby_uid="baby", change_type="mixed")
PUMP = Entry(
    uid="p1", type="pumping", time=utc(5, 15, 0), baby_uid="baby",
    left_amount_ml=60, right_amount_ml=50, duration_s=1200,
)  # fmt: skip
SLEEP = Entry(
    uid="s1", type="sleep", time=utc(5, 3, 0), baby_uid="baby",
    end_time=utc(5, 4, 5), duration_s=3900,
)  # fmt: skip
OTHER = Entry(uid="o1", type="tummy_time", time=utc(5, 18, 0), baby_uid="baby")


def rows(text):
    return list(csv.DictReader(io.StringIO(text)))


def test_header_and_one_row_per_entry_oldest_first():
    text = to_csv([DIAPER, BOTTLE, NURSING], TZ)
    assert text.splitlines()[0] == ",".join(COLUMNS)
    assert [r["uid"] for r in rows(text)] == ["n1", "b1", "d1"]


def test_empty_export_is_just_a_header():
    assert to_csv([], TZ) == ",".join(COLUMNS) + "\n"
    assert json.loads(to_json([], TZ)) == []


def test_bottle_row():
    row = rows(to_csv([BOTTLE], TZ))[0]
    assert row["date"] == "2026-12-05"
    assert row["time"] == "16:52"
    assert row["type"] == "bottle"
    assert row["bottle_oz"] == "3"
    assert row["bottle_ml"] == "88.7"
    assert row["note"] == "TEST"
    assert row["logged_by"] == "Mom"
    assert row["time_utc"] == "2026-12-05T21:52:00+00:00"
    assert row["uid"] == "b1"
    for empty in ("diaper", "nursing_left_min", "nursing_total_min", "pumped_left_ml", "duration_min", "end_time"):
        assert row[empty] == ""


def test_nursing_row():
    row = rows(to_csv([NURSING], TZ))[0]
    assert row["type"] == "nursing"
    assert (row["date"], row["time"]) == ("2026-12-05", "07:05")
    assert (row["nursing_left_min"], row["nursing_right_min"], row["nursing_total_min"]) == ("10", "5.5", "15.5")
    assert row["bottle_oz"] == "" and row["bottle_ml"] == ""


def test_nursing_one_side_only_leaves_other_cell_empty():
    one = Entry(uid="n2", type="nursing", time=utc(5, 12, 5), baby_uid="b", left_duration_s=900)
    row = rows(to_csv([one], TZ))[0]
    assert (row["nursing_left_min"], row["nursing_right_min"], row["nursing_total_min"]) == ("15", "", "15")


def test_diaper_row_uses_local_date_across_midnight():
    row = rows(to_csv([DIAPER], TZ))[0]
    assert (row["date"], row["time"]) == ("2026-12-05", "23:30")  # 04:30 UTC on the 6th
    assert row["type"] == "diaper" and row["diaper"] == "both"


def test_other_types():
    pump, sleep, other = rows(to_csv([PUMP, SLEEP, OTHER], TZ))[1], rows(to_csv([SLEEP], TZ))[0], rows(to_csv([OTHER], TZ))[0]
    assert pump["type"] == "pumping"
    assert (pump["pumped_left_ml"], pump["pumped_right_ml"], pump["duration_min"]) == ("60", "50", "20")
    assert sleep["type"] == "sleep"
    assert sleep["duration_min"] == "65"
    assert sleep["end_time"] == "2026-12-04T23:05:00-05:00"
    assert other["type"] == "tummy_time"


def test_csv_quotes_commas_and_newlines_in_notes():
    tricky = Entry(uid="x", type="diaper_change", time=utc(5, 12, 0), baby_uid="b",
                   change_type="pee", comment='a, "b"\nc')  # fmt: skip
    assert rows(to_csv([tricky], TZ))[0]["note"] == 'a, "b"\nc'


def test_json_has_readable_fields_and_the_untouched_raw_row():
    items = json.loads(to_json([BOTTLE, NURSING], TZ))
    assert [i["uid"] for i in items] == ["n1", "b1"]
    bottle = items[1]
    assert bottle["type"] == "bottle" and bottle["bottle_oz"] == 3
    assert bottle["note"] == "TEST"
    assert bottle["nursing_left_min"] is None
    assert bottle["raw"] == {"id": "b1", "type": "bottle_feed", "extra": {"kept": True}}
    assert set(COLUMNS) <= set(bottle)


def test_json_is_pretty_printed():
    assert "\n  " in to_json([BOTTLE], TZ)
