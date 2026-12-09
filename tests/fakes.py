"""An in-memory stand-in for NanitService, for testing the CLI, HTTP server and MCP server.

It follows the contract in src/nanit_logger/service.py and never touches the network.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from nanit_logger.errors import BabyNotFound, NanitError
from nanit_logger.models import (
    DIAPER_TO_NANIT,
    TYPE_BOTTLE,
    TYPE_DIAPER,
    TYPE_NURSING,
    TYPE_PUMPING,
    Baby,
    BottleFeed,
    DiaperChange,
    Entry,
    Nursing,
    Medication,
    MedicationInfo,
    Pumping,
    Sleep,
    Solids,
    WriteRequest,
    WriteResult,
)

ROBIN = Baby(uid="baby-robin", name="Robin")

# A few rows of Nanit's real medication list (2026-12-08), enough to test the matching.
MEDICATIONS = [
    MedicationInfo("tylenol", "Tylenol", "Acetaminophen (paracetamol)"),
    MedicationInfo("calpol", "Calpol", "Acetaminophen (paracetamol)"),
    MedicationInfo("advil", "Advil", "Ibuprofen"),
    MedicationInfo("motrin", "Motrin", "Ibuprofen"),
    MedicationInfo("mylicon", "Mylicon", "Simethicone"),
    MedicationInfo("gripe_water", "Gripe Water", "Sodium bicarbonate + herbal (varies)"),
    MedicationInfo("d_vi_sol", "D-Vi-Sol", "Vitamin D3 (cholecalciferol)"),
    MedicationInfo("vitamin_d_drops", "Vitamin D drops", "Vitamin D3"),
]


def entry_from_request(uid: str, baby_uid: str, request: WriteRequest) -> Entry:
    """The Entry a successful write would read back as."""
    time = request.at.astimezone(UTC)
    if isinstance(request, BottleFeed):
        return Entry(
            uid=uid,
            type=TYPE_BOTTLE,
            time=time,
            baby_uid=baby_uid,
            feed_amount_ml=request.amount_ml,
            comment=request.note,
        )
    if isinstance(request, Nursing):
        return Entry(
            uid=uid,
            type=TYPE_NURSING,
            time=time,
            baby_uid=baby_uid,
            left_duration_s=request.left_duration_s,
            right_duration_s=request.right_duration_s,
            comment=request.note,
        )
    if isinstance(request, DiaperChange):
        return Entry(
            uid=uid,
            type=TYPE_DIAPER,
            time=time,
            baby_uid=baby_uid,
            change_type=DIAPER_TO_NANIT[request.kind],
            comment=request.note,
        )
    if isinstance(request, Pumping):
        return Entry(
            uid=uid,
            type=TYPE_PUMPING,
            time=time,
            baby_uid=baby_uid,
            duration_s=request.duration_s,
            left_amount_ml=request.left_amount_ml,
            right_amount_ml=request.right_amount_ml,
            comment=request.note,
        )
    if isinstance(request, Sleep):
        return Entry(
            uid=uid, type="sleep", time=time, baby_uid=baby_uid,
            duration_s=request.duration_s, comment=request.note,
        )  # fmt: skip
    if isinstance(request, Solids):
        comment = "; ".join(p for p in (request.food, request.note) if p) or None
        return Entry(
            uid=uid, type="solids", time=time, baby_uid=baby_uid,
            reaction=request.reaction, comment=comment,
        )  # fmt: skip
    if isinstance(request, Medication):
        return Entry(
            uid=uid, type="medication", time=time, baby_uid=baby_uid,
            medication_name=request.name, dose_amount=request.amount, dose_unit=request.unit,
            comment=request.note,
        )  # fmt: skip
    raise TypeError(f"not a write request: {request!r}")


class FakeService:
    """Same methods as NanitService. Inspect ``logged`` and ``deleted`` after a test.

    Set ``fail_with`` to an exception to make every call raise it (e.g. AuthError).
    """

    def __init__(
        self,
        config=None,
        *,
        babies: list[Baby] | None = None,
        entries: list[Entry] | None = None,
        fail_with: NanitError | None = None,
    ) -> None:
        self.config = config
        self._babies = [ROBIN] if babies is None else babies
        self._entries: list[Entry] = list(entries or [])
        self.fail_with = fail_with
        self.logged: list[WriteRequest] = []  # real (non-dry-run) writes, in order
        self.deleted: list[str] = []  # uids really deleted, in order
        self._next_id = 1
        self.raw_requests: list[tuple[str, str, dict | None]] = []  # raw_request calls
        self.medication_list = list(MEDICATIONS)
        self.created_medications: list[str] = []  # names really added, in order

    async def __aenter__(self) -> FakeService:
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    def _check(self) -> None:
        if self.fail_with is not None:
            raise self.fail_with

    async def babies(self) -> list[Baby]:
        self._check()
        return list(self._babies)

    async def medications(self, baby: str | None = None) -> list[MedicationInfo]:
        self._check()
        return list(self.medication_list)

    async def create_medication(self, name: str, baby: str | None = None) -> MedicationInfo:
        self._check()
        made = MedicationInfo(id=f"cmed_{len(self.created_medications) + 1}", name=name, is_custom=True)
        self.created_medications.append(name)
        self.medication_list.append(made)
        return made

    async def baby(self, name_or_uid: str | None = None) -> Baby:
        self._check()
        wanted = name_or_uid or (self.config.baby if self.config else None)
        if wanted:
            for baby in self._babies:
                if baby.uid == wanted or baby.name.lower() == wanted.lower():
                    return baby
            raise BabyNotFound(f"No baby named {wanted!r} on this account")
        if len(self._babies) == 1:
            return self._babies[0]
        raise BabyNotFound("Several babies on this account: set NANIT_BABY")

    async def entries(self, start: datetime, end: datetime, baby: str | None = None) -> list[Entry]:
        self._check()
        chosen = await self.baby(baby)
        return sorted(
            (e for e in self._entries if e.baby_uid == chosen.uid and start <= e.time <= end),
            key=lambda e: e.time,
        )

    async def find_entry(self, entry_uid: str, baby: str | None = None) -> Entry | None:
        self._check()
        now = datetime.now(UTC)
        for entry in await self.entries(now - timedelta(days=30), now + timedelta(days=1), baby):
            if entry.uid == entry_uid:
                return entry
        return None

    async def log(
        self, request: WriteRequest, *, dry_run: bool = False, baby: str | None = None
    ) -> WriteResult:
        self._check()
        chosen = await self.baby(baby)
        if dry_run:
            return WriteResult(dry_run=True, request=request)
        uid = f"fake-{self._next_id}"
        self._next_id += 1
        self.logged.append(request)
        entry = entry_from_request(uid, chosen.uid, request)
        self._entries.append(entry)
        return WriteResult(dry_run=False, entry_uid=uid, request=request, entry=entry)

    async def delete(
        self, entry_uid: str, *, dry_run: bool = False, baby: str | None = None
    ) -> WriteResult:
        self._check()
        await self.baby(baby)
        found = next((e for e in self._entries if e.uid == entry_uid), None)
        if dry_run:
            return WriteResult(dry_run=True, entry_uid=entry_uid, entry=found)
        if found is not None:
            self._entries.remove(found)
        self.deleted.append(entry_uid)
        return WriteResult(dry_run=False, entry_uid=entry_uid, entry=found)

    async def raw_request(self, method: str, path: str, json: dict | None = None) -> tuple[int, str]:
        self._check()
        chosen = await self.baby()
        self.raw_requests.append((method.upper(), path.replace("{baby}", chosen.uid), json))
        return 200, "{}"
