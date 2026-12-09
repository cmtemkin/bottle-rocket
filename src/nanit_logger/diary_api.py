"""The ONLY place Nanit write calls (create and delete a care log entry) live.

Nanit has no official API, and the upstream this project is built on (aionanit / ha-nanit
by wealthystudent) only READS care logs. The write calls below were first tried against a
real Nanit account on 2026-12-07 and 2026-12-08; each line in the table says what Nanit
actually did.
Nanit can change any of this without notice. When it does, a refused write shows Nanit's
own answer (WriteRejected.detail) and the fix is an edit to build_create or build_delete.
Nothing else in the package knows what a write looks like.

WHAT NANIT ACCEPTED (2026-12-07 and 2026-12-08):

  Create: POST /babies/{baby_uid}/diary/logs, answer HTTP 201 with the stored row:
      {"diary_log": {"uid": "...", "type": ..., "time": ..., "comment": ..., ...}}
    bottle   {"type": "bottle_feed", "time": <unix s>, "feed_amount": <ml>, "comment": "..."}
    diaper   {"type": "diaper_change", "time": <unix s>, "change_type": "pee" | "poo" |
              "mixed" | "dry", "comment": "..."}
    nursing  {"type": "nursing", "time": <unix s>, "left_duration": <s>, "right_duration": <s>,
              "comment": "..."}
    pumping  {"type": "pumping", "time": <unix s>, "duration": <s>, "left_amount": <ml>,
              "right_amount": <ml>, "comment": "..."}  (any one of the three is enough)
    sleep    {"type": "sleep", "time": <unix s, fell asleep>, "duration": <s>, "comment": "..."}
    solids   {"type": "solids", "time": <unix s>, "reaction": "liked" | "disliked" |
              "allergic" (optional), "comment": "..."}
    medication {"type": "medication", "time": <unix s>, "medication_id": "tylenol",
              "amount": <number> (optional), "unit": "ml" | ... (optional), "comment": "..."}
  Custom medication: POST /babies/{baby_uid}/diary/medications {"name": "..."}, answer HTTP 201
      {"medication": {"id": "cmed_<uuid>", "name": ..., "is_custom": true, ...}}
  Delete: DELETE /babies/{baby_uid}/diary/logs/{uid}, answer HTTP 200 with the deleted row
      under "diary_log".
  A body Nanit dislikes gets HTTP 422 with a clojure.spec message naming the problem. A
  nursing entry without right_duration was refused that way (the spec wants the key
  "right-duration"); the app itself stores 0 for a side that was not used.
  "comment" is REQUIRED: a nursing entry without the key was refused on 2026-12-08 (the spec
  wants `contains? "comment"`). The app's own rows carry "" when there is no note, so every
  entry is sent with "comment", "" when there is nothing to say.

STATUS:

    piece                         status
    ----------------------------  ------------------------------------------------
    POST /babies/{uid}/diary/logs confirmed 2026-12-07 (201)
    422 = validation message      confirmed 2026-12-07 (nursing without right_duration)
    bottle_feed body              confirmed 2026-12-07 (29.6 ml stored and shown in the app).
                                  feed_amount must be a float: 35 was refused on 2026-12-08
                                  (422 `float?`), 35.0 accepted
    diaper_change body            confirmed with "pee" (2026-12-07) and with "poo", "mixed"
                                  and "dry" (2026-12-08)
    nursing body                  confirmed 2026-12-07 (both durations required, 0 = unused)
    "comment" for the note        confirmed 2026-12-07; "" for no note confirmed 2026-12-08
                                  for bottle, nursing and diaper; leaving the key out is
                                  refused (422, seen for nursing)
    milk type                     the app's bottle rows have no such field: written into
                                  the comment
    uid in the 201 answer         confirmed 2026-12-07: under "diary_log"
    DELETE .../diary/logs/{uid}   confirmed 2026-12-07 (200)
    "time" in the past            confirmed for 5, 10 and 11 minutes ago; hours or days ago
                                  not yet tried
    pumping body                  confirmed 2026-12-08: duration only, both amounts, one amount,
                                  amounts without a duration. With none of the three Nanit
                                  answers 422 "at least one of duration, left-amount or
                                  right-amount must be greater than zero"
    sleep body                    confirmed 2026-12-08: "duration" is required (422 without
                                  it); Nanit answers with end_time = time + duration. 0 s
                                  and a start 25 hours back were accepted. The camera's own
                                  entries are a different type (auto_sleep) and are not written
    solids body                   confirmed 2026-12-08 with only type, time and comment.
                                  "reaction" is optional: "liked", "disliked" or "allergic"
                                  ("liked" was stored). "foods" exists too: a list of
                                  {"id": ...} objects; where the ids come from is NOT known
                                  ({"id": "banana"} was stored but may not be a food the app
                                  can show), so the food goes into the comment. Refused as
                                  unsupported: food, food_name, name, amount, unit, quantity
    medication body               confirmed 2026-12-08: "medication_id" is required and must
                                  be in the baby's medication list (api.get_medications),
                                  else 422 "unknown medication_id [x]". Ids are lower case.
                                  "amount" (a number) and "unit" are optional; units Nanit
                                  accepted: ml, drops, tsp, oz, tablet, application, spray.
                                  Refused: mg, g, mcg, iu, puff, pill, dose, suppository.
                                  Refused as unsupported fields: dose, dosage, dose_amount,
                                  dose_unit, quantity, name, medication_name, is_custom
    custom medication             confirmed 2026-12-08: POST .../diary/medications with only
                                  "name" (422 without it) answers 201 with a "cmed_" id that
                                  a medication entry then accepts. NO way to delete or rename
                                  one was found (GET, PUT, PATCH and DELETE on
                                  .../diary/medications/{id} all answer 404), so one made by
                                  mistake stays in the list until removed in the Nanit app
    sleep extras                  refused as unsupported: end_time, name, sleep_type, location
    unsupported fields            Nanit names them: 422 "unsupported-fields [type=...]
                                  [fields=#{...}]". Sending a guess next to known-good fields
                                  is how the optional fields above were found
    other entry types             not built, not tried
"""

from __future__ import annotations

import json
import re
from typing import Any

from .api import NanitApi
from .errors import ApiError, UnknownMedication, WriteRejected, WriteUnconfirmed
from .models import (
    DIAPER_TO_NANIT,
    TYPE_BOTTLE,
    TYPE_DIAPER,
    TYPE_NURSING,
    TYPE_PUMPING,
    TYPE_MEDICATION,
    TYPE_SLEEP,
    TYPE_SOLIDS,
    BottleFeed,
    DiaperChange,
    Medication,
    MedicationInfo,
    Nursing,
    Pumping,
    Sleep,
    Solids,
    WireRequest,
    WriteRequest,
)

# An entry uid goes into a URL path, so only a plain token is accepted.
_ENTRY_UID_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
_MILK_WORDS = {"formula": "formula", "breastmilk": "breast milk"}

_REJECTED_422 = (
    "Nanit rejected the {what} (HTTP {status}). Its answer is shown below; "
    "diary_api.{builder} is the place to fix."
)
_FORBIDDEN = (
    "Nanit refused the write (HTTP 403): this account may not be allowed to write care logs "
    "(Nanit offers care logs to Owner and Admin accounts)."
)


# Dose units and solids reactions Nanit accepted on 2026-12-08 (see STATUS above).
MEDICATION_UNITS = ("ml", "drops", "tsp", "oz", "tablet", "application", "spray")
SOLIDS_REACTIONS = ("liked", "disliked", "allergic")


# --- Builders (pure: no network) --------------------------------------------------------


def _amount(ml: float) -> float:
    """Millilitres rounded to 0.1, always a float: Nanit refuses a whole number such as 35
    for a bottle (422, its spec wants `float?`), so 35 ml goes out as 35.0."""
    return float(round(ml, 1))


def _comment(*parts: str | None) -> str | None:
    text = "; ".join(p for p in parts if p)
    return text or None


def build_create(baby_uid: str, request: WriteRequest) -> WireRequest:
    """The request that creates ``request``. See STATUS above for what Nanit has accepted."""
    body: dict[str, Any]
    time = int(request.at.timestamp())
    if isinstance(request, BottleFeed):
        body = {"type": TYPE_BOTTLE, "time": time, "feed_amount": _amount(request.amount_ml)}
        # Nanit's bottle rows have no field for the milk type, so it goes into the note.
        comment = _comment(_MILK_WORDS.get(request.milk or ""), request.note)
    elif isinstance(request, DiaperChange):
        body = {"type": TYPE_DIAPER, "time": time, "change_type": DIAPER_TO_NANIT[request.kind]}
        comment = request.note
    elif isinstance(request, Nursing):
        # Nanit requires both sides in every nursing entry (422 without right_duration);
        # the app sends 0 for a side that was not used.
        body = {
            "type": TYPE_NURSING,
            "time": time,
            "left_duration": int(round(request.left_duration_s or 0)),
            "right_duration": int(round(request.right_duration_s or 0)),
        }
        comment = request.note
    elif isinstance(request, Pumping):
        # Nanit wants at least one of duration, left_amount, right_amount above zero (its own
        # 422 says so). A part that is not known is left out; Nanit stores null for it.
        body = {"type": TYPE_PUMPING, "time": time}
        if request.duration_s:
            body["duration"] = int(round(request.duration_s))
        if request.left_amount_ml:
            body["left_amount"] = _amount(request.left_amount_ml)
        if request.right_amount_ml:
            body["right_amount"] = _amount(request.right_amount_ml)
        if len(body) == 2:
            raise ValueError("A pumping entry needs a duration or an amount")
        comment = request.note
    elif isinstance(request, Sleep):
        body = {"type": TYPE_SLEEP, "time": time, "duration": int(round(request.duration_s))}
        comment = request.note
    elif isinstance(request, Solids):
        # The food is free text; Nanit's own "foods" field wants ids we cannot look up.
        body = {"type": TYPE_SOLIDS, "time": time}
        if request.reaction:
            body["reaction"] = request.reaction
        comment = _comment(request.food, request.note)
    elif isinstance(request, Medication):
        if not request.medication_id:
            raise ValueError("A medication entry needs the medication's id")
        body = {"type": TYPE_MEDICATION, "time": time, "medication_id": request.medication_id}
        if request.amount is not None:
            body["amount"] = round(request.amount, 2)
        if request.unit is not None:
            if request.unit not in MEDICATION_UNITS:
                raise ValueError(f"Nanit does not take the unit {request.unit!r}")
            body["unit"] = request.unit
        comment = request.note
    else:
        raise TypeError(f"not a write request: {type(request).__name__}")
    # Nanit refuses an entry without the "comment" key (422, seen for nursing on 2026-12-08).
    # The app's own rows carry "" when there is no note, so that is what goes out.
    body["comment"] = comment or ""
    return WireRequest(method="POST", path=f"/babies/{baby_uid}/diary/logs", json=body)


def build_create_medication(baby_uid: str, name: str) -> WireRequest:
    """The request that adds a custom medication to the baby's list. See STATUS above."""
    name = " ".join(name.split())
    if not name:
        raise ValueError("A custom medication needs a name")
    return WireRequest(
        method="POST", path=f"/babies/{baby_uid}/diary/medications", json={"name": name}
    )


def build_delete(baby_uid: str, entry_uid: str) -> WireRequest:
    """The request that deletes an entry. Confirmed against Nanit: see STATUS above."""
    if not _ENTRY_UID_RE.fullmatch(entry_uid):
        raise ValueError("Entry id must be letters, digits, '-' or '_' (at most 100)")
    return WireRequest(method="DELETE", path=f"/babies/{baby_uid}/diary/logs/{entry_uid}")


# --- Senders ----------------------------------------------------------------------------


def _uid_from(text: str) -> str | None:
    """The new entry's uid: top-level "uid", or "uid" in a single nested object."""
    try:
        body = json.loads(text)
    except ValueError:
        return None
    if not isinstance(body, dict):
        return None
    if isinstance(body.get("uid"), str) and body["uid"]:
        return body["uid"]
    nested = [value for value in body.values() if isinstance(value, dict)]
    if len(nested) == 1 and isinstance(nested[0].get("uid"), str) and nested[0]["uid"]:
        return nested[0]["uid"]
    return None


_UNCONFIRMED = (
    "Nanit did not give a clear answer ({why}), so the {what} may or may not have happened. "
    "Check the Nanit app before trying again."
)


async def _send(api: NanitApi, access_token: str, wire: WireRequest, what: str) -> tuple[int, str]:
    """Send a write. A timeout, a dropped connection or a 5xx becomes WriteUnconfirmed."""
    try:
        status, text = await api.request(wire.method, wire.path, access_token, wire.json)
    except ApiError as err:
        raise WriteUnconfirmed(_UNCONFIRMED.format(why=err, what=what)) from None
    if status >= 500:
        raise WriteUnconfirmed(_UNCONFIRMED.format(why=f"HTTP {status}", what=what))
    return status, text


def _common_rejections(status: int, text: str, what: str, builder: str) -> None:
    if status == 422 and "unknown medication_id" in text:
        raise UnknownMedication("Nanit does not know that medication.", status, detail=text)
    if status in (400, 422):
        message = _REJECTED_422.format(what=what, status=status, builder=builder)
        raise WriteRejected(message, status, detail=text)
    if status == 403:
        raise WriteRejected(_FORBIDDEN, status, detail=text)


async def create_entry(
    api: NanitApi, access_token: str, baby_uid: str, request: WriteRequest
) -> str | None:
    """Create one entry. Returns its uid when Nanit's answer has one, else None."""
    wire = build_create(baby_uid, request)
    status, text = await _send(api, access_token, wire, "entry")
    if status in (200, 201):
        return _uid_from(text)
    _common_rejections(status, text, "entry", "build_create")
    if status in (404, 405):
        raise WriteRejected(
            f"Nanit did not find the create endpoint (HTTP {status}); "
            "diary_api.build_create holds the path.",
            status,
            detail=text,
        )
    raise ApiError(f"Nanit create entry failed with HTTP {status}")


async def delete_entry(api: NanitApi, access_token: str, baby_uid: str, entry_uid: str) -> None:
    """Delete one entry by uid."""
    wire = build_delete(baby_uid, entry_uid)
    status, text = await _send(api, access_token, wire, "delete")
    if status in (200, 202, 204):
        return
    _common_rejections(status, text, "delete", "build_delete")
    if status in (404, 405):
        raise WriteRejected(
            f"Nanit did not accept the delete (HTTP {status}): the entry may already be "
            "gone, or Nanit changed the delete call. Check the Nanit app.",
            status,
            detail=text,
        )
    raise ApiError(f"Nanit delete entry failed with HTTP {status}")


async def create_medication(
    api: NanitApi, access_token: str, baby_uid: str, name: str
) -> MedicationInfo:
    """Add a custom medication to the baby's list and return it with its new id."""
    wire = build_create_medication(baby_uid, name)
    status, text = await _send(api, access_token, wire, "custom medication")
    if status in (200, 201):
        try:
            row = json.loads(text).get("medication")
        except (ValueError, AttributeError):
            row = None
        if isinstance(row, dict) and isinstance(row.get("id"), str) and row["id"]:
            return MedicationInfo(
                id=row["id"], name=str(row.get("name") or wire.json["name"]), is_custom=True
            )
        raise WriteUnconfirmed(
            _UNCONFIRMED.format(why="no id in the answer", what="custom medication")
        )
    _common_rejections(status, text, "custom medication", "build_create_medication")
    raise ApiError(f"Nanit create medication failed with HTTP {status}")
