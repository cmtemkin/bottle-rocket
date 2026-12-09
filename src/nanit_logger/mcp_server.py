"""MCP server: lets Claude (or ChatGPT, later) read and write the baby's Nanit care logs.

Layout, so it is easy to move to a remote connector later:

* The tool logic lives in ``tools.py`` and imports nothing from ``mcp``.
* ``build_server`` registers thin wrappers around it (the only place the SDK is used).
* ``run`` starts the server over stdio.
* ``http_handler`` answers the same tools over HTTP, for a Claude or ChatGPT connector
  (server.py puts it at /mcp/<NANIT_MCP_SECRET>).

With stdio, stdout belongs to the protocol: never print, and log to stderr only.
"""

import logging
import sys
from collections.abc import Callable
from typing import Annotated, Any, Literal

from pydantic import Field

from .config import Config
from .service import NanitService
from .tools import (
    ENTRY_TYPES,
    NOTHING_DELETED,
    NOTHING_LOGGED,
    delete_log,
    explain_error,
    export_logs,
    get_recent_logs,
    get_summary,
    log_bottle,
    log_diaper,
    log_nursing,
    log_medication,
    log_pumping,
    log_sleep,
    log_solids,
)

log = logging.getLogger("nanit_logger")

# --- the MCP server (the only part that uses the SDK) ---------------------------------------

REAL = (
    "This writes a real entry to the family's actual Nanit account; it appears in the Nanit app "
    "and cannot be undone except with delete_log. "
)
DRY_RUN = (
    "`note` is optional free text shown on the entry in the Nanit app; only set it when the "
    "person gives one. dry_run=true checks the request and says what would be logged without "
    "sending anything to Nanit: use it when unsure. test=true tags the entry with the note TEST "
    "so it is easy to spot and delete. "
)
ASK = (
    "Do not guess missing details: if the person has not said {what}, ask them first. "
)
AT = (
    "`at` is when it happened: '10 minutes ago', '4:52pm', or an ISO timestamp (at most 7 days "
    "back, not in the future). Leave it out for 'just now'. "
)

DESCRIPTIONS = {
    "get_recent_logs": (
        "List the baby's recent care-log entries from the family's Nanit account, newest first "
        "(bottles, nursing, diapers, pumping, sleep, solids and medications). Each entry "
        "has an id, type, a human description, local time and minutes_ago, plus a one-line text "
        "summary. Use it to answer 'when was the last feed?' and to find the id that delete_log "
        "needs. Read only. `hours` is how far back to look (default 24, at most 720); "
        "`entry_type` optionally narrows to one of: " + ", ".join(ENTRY_TYPES) + " (feed means "
        "bottle plus nursing)."
    ),
    "get_summary": (
        "Summarise the baby's last day from Nanit: the last feed and last diaper (what, when, "
        "minutes ago), counts for the last 24 hours and since midnight (feeds, diapers, wet, "
        "dirty, bottle ml), and a plain English sentence. Read only. Good for 'how is the day "
        "going?'."
    ),
    "export_logs": (
        "Export every entry between two dates (inclusive, local time) as text, for a pediatrician "
        "or a spreadsheet. `from_date` and `to_date` are YYYY-MM-DD (or 'today' / 'yesterday'); "
        "at most 366 days. `format` is 'csv' (default) or 'json' (CSV columns plus Nanit's raw "
        "row). Read only; returns the file content as text."
    ),
    "log_bottle": (
        "Log one bottle feed. " + REAL + ASK.format(what="the amount") + "If no amount was "
        "given, ask for it (and the unit, oz or ml); do not assume one. `milk` is optional: "
        "'breastmilk' or 'formula' only if said. " + AT + DRY_RUN + "Returns a confirmation "
        "sentence and the entry_id."
    ),
    "log_nursing": (
        "Log one nursing session. " + REAL + ASK.format(what="which side (left, right or both)")
        + "Ask the person for the side if it is missing. Durations are optional: give either one "
        "`duration_minutes` (for 'both' it is split evenly between the sides) or "
        "`left_minutes` and/or `right_minutes`, not both kinds. With a duration and no `at`, the "
        "session is logged as having started that long ago (it is assumed to have just ended); "
        "with `at`, `at` is the START of the session ('10 minutes ago', '4:52pm' or an ISO "
        "timestamp; at most 7 days back, not in the future). " + DRY_RUN + "Returns a confirmation sentence and the entry_id."
    ),
    "log_diaper": (
        "Log one diaper change. " + REAL + ASK.format(what="whether it was wet, dirty, both or dry")
        + "Ask for the kind if it is missing. `dry` is a change with nothing in the diaper. " + AT + DRY_RUN + "Returns a confirmation "
        "sentence and the entry_id."
    ),
    "log_pumping": (
        "Log one breast pumping session (milk pumped, not fed to the baby; a bottle of pumped "
        "milk is log_bottle). " + REAL + "Give what the person said, at least one of: "
        "`duration_minutes`; `left_amount` and/or `right_amount`; or one `total_amount`, which "
        "is split evenly between the sides. Amounts are in `unit` (oz or ml): "
        + ASK.format(what="the unit of an amount")
        + "With a duration and no `at`, the session is logged as having started that long ago; "
        "with `at`, `at` is the START ('10 minutes ago', '4:52pm' or an ISO timestamp; at most "
        "7 days back, not in the future). " + DRY_RUN + "Returns a confirmation sentence and "
        "the entry_id."
    ),
    "log_sleep": (
        "Log one nap or night sleep by hand. " + REAL + "A Nanit camera logs sleep on its own, "
        "so use this only when the person asks for it (a nap in the car, at daycare, in a "
        "stroller). " + ASK.format(what="how long the baby slept")
        + "Ask for it if it is missing; from a start and an end, work out `duration_minutes`. "
        "With no `at`, the sleep is logged as having started that long ago (the baby just woke "
        "up); with `at`, `at` is when the baby FELL ASLEEP ('2 hours ago', '1:15pm' or an ISO "
        "timestamp; at most 7 days back, not in the future). " + DRY_RUN
        + "Returns a confirmation sentence and the entry_id."
    ),
    "log_solids": (
        "Log one meal of solid food. " + REAL + "`food` is optional free text with what was "
        "eaten and how much, in the person's words ('half a banana', 'oatmeal, 2 spoons'); "
        "Nanit stores it as the entry's note. Do not guess a food: leave it out if none was said. "
        "`reaction` is optional and only when the person said it: 'liked', 'disliked' or "
        "'allergic'. " + AT + DRY_RUN + "Returns a confirmation sentence and the entry_id."
    ),
    "log_medication": (
        "Log one dose of a medication. " + REAL + ASK.format(what="which medication")
        + "`name` is the medication as the person said it. It is looked up in the baby's "
        "medication list in Nanit (about 100 common infant medications such as Tylenol, Motrin, "
        "Mylicon, Vitamin D drops, plus the family's own custom ones), by name or active "
        "ingredient. If several match (for 'ibuprofen': Advil, Motrin, ...) the tool lists them: "
        "ask the person which one, never pick for them. If none matches, ask the person "
        "whether to add it as a custom medication, and only after a yes call again with "
        "create_custom=true; a custom medication stays in the family's Nanit list and cannot "
        "be removed from here. `amount` and `unit` are the dose exactly as said; unit is one of "
        "ml, drops, tsp, oz, tablet, application, spray. Nanit takes no other unit: for mg or "
        "anything else leave both out and put the dose in `note`. Never work out, convert or "
        "suggest a dose. " + AT + DRY_RUN + "Returns a confirmation sentence, the entry_id and "
        "the medication name Nanit stored."
    ),
    "delete_log": (
        "Delete one entry from the family's real Nanit account by its id. The id must come from "
        "get_recent_logs (never invent one); confirm with the person which entry they mean "
        "before deleting, and prefer dry_run=true first, which looks the entry up and says what "
        "would be deleted without deleting it. Deleting cannot be undone. There is no edit: to "
        "correct an entry, log the corrected one first, then delete the old one."
    ),
}


def build_server(config: Config, service_factory: Callable = NanitService):
    """Create the MCP server with the eleven tools. Returns it without running it."""
    from mcp_types import ToolAnnotations

    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError

    server = MCPServer(
        "nanit-voice-logger",
        instructions=(
            "Read and write one family's baby care log (bottles, nursing, diapers, pumping, sleep, "
            "solids, medications) in Nanit. Writes are real. Never guess an amount, side, diaper "
            "kind, duration, medication or dose: ask the person."
        ),
        # The tool list never changes, so there is nothing to subscribe to. Left on, a client's
        # subscriptions/listen request holds a stream open until the host kills it.
        subscriptions=False,
    )

    async def run_tool(name: str, call, after: str):
        """Await ``call``; turn any failure into a tool error with a speakable message."""
        try:
            result = await call
        except Exception as exc:
            _, message = explain_error(exc, after=after)
            log.info("tool %s failed: %s", name, message)
            raise ToolError(message) from None
        if isinstance(result, dict):
            log.info("tool %s: %s", name, result.get("message"))
        return result

    read_only = ToolAnnotations(readOnlyHint=True, openWorldHint=True)
    writes = ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True)
    deletes = ToolAnnotations(readOnlyHint=False, destructiveHint=True, openWorldHint=True)

    @server.tool(name="get_recent_logs", description=DESCRIPTIONS["get_recent_logs"], annotations=read_only)
    async def get_recent_logs_tool(
        hours: Annotated[float, Field(description="How many hours back to look.")] = 24,
        entry_type: Annotated[
            str | None, Field(description="Only this type: " + ", ".join(ENTRY_TYPES))
        ] = None,
    ) -> dict[str, Any]:
        return await run_tool(
            "get_recent_logs", get_recent_logs(config, service_factory, hours, entry_type), ""
        )

    @server.tool(name="get_summary", description=DESCRIPTIONS["get_summary"], annotations=read_only)
    async def get_summary_tool() -> dict[str, Any]:
        return await run_tool("get_summary", get_summary(config, service_factory), "")

    @server.tool(name="export_logs", description=DESCRIPTIONS["export_logs"], annotations=read_only)
    async def export_logs_tool(
        from_date: Annotated[str, Field(description="First day, YYYY-MM-DD.")],
        to_date: Annotated[str, Field(description="Last day, YYYY-MM-DD, inclusive.")],
        format: Annotated[Literal["csv", "json"], Field(description="Output format.")] = "csv",
    ) -> str:
        return await run_tool(
            "export_logs", export_logs(config, service_factory, from_date, to_date, format), ""
        )

    @server.tool(name="log_bottle", description=DESCRIPTIONS["log_bottle"], annotations=writes)
    async def log_bottle_tool(
        amount: Annotated[float, Field(description="How much milk, in `unit`.")],
        unit: Annotated[Literal["oz", "ml"], Field(description="Unit of amount.")] = "oz",
        milk: Annotated[
            Literal["breastmilk", "formula"] | None,
            Field(description="Only if the person said which."),
        ] = None,
        at: Annotated[str | None, Field(description="When it happened; omit for now.")] = None,
        dry_run: Annotated[bool, Field(description="True: send nothing to Nanit.")] = False,
        test: Annotated[bool, Field(description="True: tag the entry with the note TEST.")] = False,
        note: Annotated[str | None, Field(description="Optional note for the entry.")] = None,
    ) -> dict[str, Any]:
        return await run_tool(
            "log_bottle",
            log_bottle(config, service_factory, amount, unit, milk, at, dry_run, test, note),
            NOTHING_LOGGED,
        )

    @server.tool(name="log_nursing", description=DESCRIPTIONS["log_nursing"], annotations=writes)
    async def log_nursing_tool(
        side: Annotated[Literal["left", "right", "both"], Field(description="Which side.")],
        duration_minutes: Annotated[
            float | None, Field(description="Total minutes; split evenly for both sides.")
        ] = None,
        left_minutes: Annotated[float | None, Field(description="Minutes on the left.")] = None,
        right_minutes: Annotated[float | None, Field(description="Minutes on the right.")] = None,
        at: Annotated[str | None, Field(description="When the session STARTED; omit for now.")] = None,
        dry_run: Annotated[bool, Field(description="True: send nothing to Nanit.")] = False,
        test: Annotated[bool, Field(description="True: tag the entry with the note TEST.")] = False,
        note: Annotated[str | None, Field(description="Optional note for the entry.")] = None,
    ) -> dict[str, Any]:
        return await run_tool(
            "log_nursing",
            log_nursing(
                config, service_factory, side, duration_minutes, left_minutes, right_minutes,
                at, dry_run, test, note,
            ),  # fmt: skip
            NOTHING_LOGGED,
        )

    @server.tool(name="log_diaper", description=DESCRIPTIONS["log_diaper"], annotations=writes)
    async def log_diaper_tool(
        kind: Annotated[
            Literal["wet", "dirty", "both", "dry"],
            Field(description="What was in it; dry means nothing."),
        ],
        at: Annotated[str | None, Field(description="When it happened; omit for now.")] = None,
        dry_run: Annotated[bool, Field(description="True: send nothing to Nanit.")] = False,
        test: Annotated[bool, Field(description="True: tag the entry with the note TEST.")] = False,
        note: Annotated[str | None, Field(description="Optional note for the entry.")] = None,
    ) -> dict[str, Any]:
        return await run_tool(
            "log_diaper",
            log_diaper(config, service_factory, kind, at, dry_run, test, note),
            NOTHING_LOGGED,
        )

    @server.tool(name="log_pumping", description=DESCRIPTIONS["log_pumping"], annotations=writes)
    async def log_pumping_tool(
        duration_minutes: Annotated[
            float | None, Field(description="How long the session lasted, in minutes.")
        ] = None,
        left_amount: Annotated[float | None, Field(description="Pumped from the left, in `unit`.")] = None,
        right_amount: Annotated[float | None, Field(description="Pumped from the right, in `unit`.")] = None,
        total_amount: Annotated[
            float | None, Field(description="Total pumped when the sides were not given; split evenly.")
        ] = None,
        unit: Annotated[Literal["oz", "ml"], Field(description="Unit of the amounts.")] = "oz",
        at: Annotated[str | None, Field(description="When the session STARTED; omit for now.")] = None,
        dry_run: Annotated[bool, Field(description="True: send nothing to Nanit.")] = False,
        test: Annotated[bool, Field(description="True: tag the entry with the note TEST.")] = False,
        note: Annotated[str | None, Field(description="Optional note for the entry.")] = None,
    ) -> dict[str, Any]:
        return await run_tool(
            "log_pumping",
            log_pumping(
                config, service_factory, duration_minutes, left_amount, right_amount,
                total_amount, unit, at, dry_run, test, note,
            ),  # fmt: skip
            NOTHING_LOGGED,
        )

    @server.tool(name="log_sleep", description=DESCRIPTIONS["log_sleep"], annotations=writes)
    async def log_sleep_tool(
        duration_minutes: Annotated[float, Field(description="How long the baby slept, in minutes.")],
        at: Annotated[str | None, Field(description="When the baby FELL ASLEEP; omit if just woke.")] = None,
        dry_run: Annotated[bool, Field(description="True: send nothing to Nanit.")] = False,
        test: Annotated[bool, Field(description="True: tag the entry with the note TEST.")] = False,
        note: Annotated[str | None, Field(description="Optional note for the entry.")] = None,
    ) -> dict[str, Any]:
        return await run_tool(
            "log_sleep",
            log_sleep(config, service_factory, duration_minutes, at, dry_run, test, note),
            NOTHING_LOGGED,
        )

    @server.tool(name="log_solids", description=DESCRIPTIONS["log_solids"], annotations=writes)
    async def log_solids_tool(
        food: Annotated[str | None, Field(description="What was eaten, in the person's words.")] = None,
        reaction: Annotated[
            Literal["liked", "disliked", "allergic"] | None,
            Field(description="How the baby took it, only if said."),
        ] = None,
        at: Annotated[str | None, Field(description="When it happened; omit for now.")] = None,
        dry_run: Annotated[bool, Field(description="True: send nothing to Nanit.")] = False,
        test: Annotated[bool, Field(description="True: tag the entry with the note TEST.")] = False,
        note: Annotated[str | None, Field(description="Optional note for the entry.")] = None,
    ) -> dict[str, Any]:
        return await run_tool(
            "log_solids",
            log_solids(config, service_factory, food, at, dry_run, test, note, reaction),
            NOTHING_LOGGED,
        )

    @server.tool(
        name="log_medication", description=DESCRIPTIONS["log_medication"], annotations=writes
    )
    async def log_medication_tool(
        name: Annotated[str, Field(description="The medication, as the person said it.")],
        amount: Annotated[float | None, Field(description="The dose amount, exactly as said.")] = None,
        unit: Annotated[
            Literal["ml", "drops", "tsp", "oz", "tablet", "application", "spray"] | None,
            Field(description="Unit of the amount."),
        ] = None,
        create_custom: Annotated[
            bool,
            Field(description="True only after the person agreed to add a new custom medication."),
        ] = False,
        at: Annotated[str | None, Field(description="When it was given; omit for now.")] = None,
        dry_run: Annotated[bool, Field(description="True: send nothing to Nanit.")] = False,
        test: Annotated[bool, Field(description="True: tag the entry with the note TEST.")] = False,
        note: Annotated[str | None, Field(description="Optional note for the entry.")] = None,
    ) -> dict[str, Any]:
        return await run_tool(
            "log_medication",
            log_medication(
                config, service_factory, name, amount, unit, create_custom, at, dry_run, test, note
            ),
            NOTHING_LOGGED,
        )

    @server.tool(name="delete_log", description=DESCRIPTIONS["delete_log"], annotations=deletes)
    async def delete_log_tool(
        entry_id: Annotated[str, Field(description="The id of an entry from get_recent_logs.")],
        dry_run: Annotated[bool, Field(description="True: delete nothing, just look it up.")] = False,
    ) -> dict[str, Any]:
        return await run_tool(
            "delete_log", delete_log(config, service_factory, entry_id, dry_run), NOTHING_DELETED
        )

    return server


def http_handler(config: Config, service_factory: Callable = NanitService):
    """An ASGI app that answers MCP over HTTP: one request in, one JSON answer out.

    Nothing is kept between requests (no sessions, no startup step), so it works on Vercel,
    where each request may land on a fresh process. It does no access check of its own:
    server.py only lets a request through when the address carries the secret.
    """
    server = build_server(config, service_factory)

    async def handle(scope, receive, send) -> None:
        # A session manager can only be started once, so each request gets a fresh one.
        server.streamable_http_app(json_response=True, stateless_http=True, host="0.0.0.0")
        manager = server.session_manager
        async with manager.run():
            await manager.handle_request(scope, receive, send)

    return handle


def run(config: Config) -> None:
    """Serve over stdio until the client disconnects (this is what `nanit mcp` runs)."""
    # Logs go to stderr: stdout carries the protocol.
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(levelname)s %(name)s: %(message)s"
    )
    build_server(config).run("stdio")
