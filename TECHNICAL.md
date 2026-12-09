# Nanit Voice Logger

A personal tool for one family: read and write baby care logs (bottles, nursing, diapers)
in your own Nanit account from the command line, by voice through an iPhone Shortcut, and
from an AI assistant through MCP. Nanit stays the single source of truth; this tool only
talks to Nanit's cloud, the same way the Nanit app does.

Not affiliated with Nanit. Nanit has no official API, so any app update on their side can
break this. See [NOTICE.md](NOTICE.md) for where the API knowledge comes from.

## Status: what is solid and what is not

| Part | Status |
|---|---|
| Login with MFA (texted code), session file | **Works against real Nanit** (first login 2026-12-07). Adapted from the open-source `aionanit` client. |
| Token refresh | **Works against real Nanit** (2026-12-07): a refresh rotates both tokens, and the Mac and the deployed server both carried on with the new pair. An access token lasts 3 hours. How long a session lasts before Nanit wants a new login is still unknown. |
| Reading: babies, care logs, summary | **Works against real Nanit** (2026-12-07). Same `GET /babies/{uid}/calendar` call `ha-nanit` uses. |
| **Writing entries** (bottle, diaper, nursing, pumping, sleep, solids, medication) | **Works against real Nanit** (2026-12-07): `POST /babies/{uid}/diary/logs` answers 201 with the stored row. Each type was written with the note TEST, seen in the Nanit app and deleted. On 2026-12-08 a nursing entry with no note was refused (Nanit wants a `comment` in every entry); every entry now carries one, empty when there is no note, and bottle, nursing and all four diaper kinds (wet, dirty, both, dry) were written that way and deleted. The same day every shape found in the family's own entries was written and deleted: nursing on one side, both sides and uneven sides, whole-millilitre bottles (Nanit refuses a bottle amount that is not a decimal, so 35 goes out as 35.0), entries with a note, pumping (duration only, with amounts, with a total), and times 90 minutes, 6 hours and 2 days back. Later that day sleep (a nap entered by hand), solids and medication were added through the connector, each written with the note TEST, read back and deleted. Medications come from the baby's own list in Nanit (`GET /babies/{uid}/diary/medications`: about 100 common ones plus the family's custom ones), matched by name or active ingredient; a dose can carry an amount and a unit (ml, drops, tsp, oz, tablet, application, spray; Nanit refuses mg). A medication that is not in the list can be added as a custom one (`POST .../diary/medications`), only when the person says so, because no way to remove one from outside the Nanit app was found: a test one named "TEST delete me" is still in the list from that day. Solids can carry a reaction (liked, disliked, allergic); the food itself is kept in the entry's note, because Nanit's food list could not be found. These three are connector tools only: not in the CLI, the voice endpoint or the shortcuts. |
| **Deleting entries** | **Works against real Nanit** (2026-12-07): `DELETE /babies/{uid}/diary/logs/{id}` answers 200. |
| HTTP server (`/log`, `/summary`, `/health`) | **Works against real Nanit** (2026-12-07), run on this Mac: a spoken-style sentence was logged, seen in the app and deleted. Not yet tried from a phone. |
| MCP server | **Works against real Nanit** (2026-12-07) for `get_summary` and a dry-run `log_bottle`, registered in Claude Code. Real writes go through the same code as the CLI. |
| Vercel deployment | **Works** (2026-12-07) at `https://your-copy.vercel.app`: `/health`, `/summary` and a TEST entry through `/log` that reached Nanit and was deleted. The session is in a private Blob store shared with the Mac. |
| Connector for Claude and ChatGPT (`/mcp/<secret>`) | **Works** (2026-12-07) on the Vercel deployment, checked with an MCP client: tool list, `get_summary` and a dry-run `log_bottle` against real Nanit. Added in the Claude app on 2026-12-07: reads worked from the phone. The first real writes asked for there failed (a nursing entry with no note, and a dry diaper, which the tool did not offer); both are fixed. Not yet added in ChatGPT. |
| Siri shortcuts (`shortcuts/make_shortcuts.py`) | **Built, not yet run.** Eight signed shortcut files; what each one sends is covered by tests, but none has been added to a phone and run yet. |
| Voice/text parser | Rule-based; tested locally. |

Nanit has no official API, so "works" means "worked on that date". Everything about writes
lives in one file, [`src/nanit_logger/diary_api.py`](src/nanit_logger/diary_api.py), with
the exact request shapes Nanit accepted and a status table at the top. When Nanit refuses a
write it answers with a validation message that says what it expected; this tool shows that
message word for word. See [If Nanit rejects a write](#if-nanit-rejects-a-write).

## Install (Mac)

Needs Python 3.11 or newer (`python3 --version`).

```sh
cd nanit-voice-logger
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # then edit .env
pytest -q                   # optional: everything should pass
```

`.env` holds settings, never your Nanit password. The important ones:

| Setting | Meaning |
|---|---|
| `NANIT_EMAIL` | Account email. `nanit login` asks when unset. |
| `NANIT_BABY` | Baby name or id. Only needed with more than one baby on the account. |
| `NANIT_TZ` | Timezone for "now" and for display. Default `America/New_York`. |
| `NANIT_UNITS` | `oz` or `ml` for display. Default `oz`. |
| `NANIT_SERVER_TOKEN` | Bearer token for the HTTP server. Generate: `python3 -c "import secrets; print(secrets.token_urlsafe(32))"` |
| `NANIT_MCP_SECRET` | Optional. Turns on the connector address `/mcp/<secret>` for Claude and ChatGPT (at least 32 characters; generate it the same way). Unset = no connector. |
| `NANIT_TOKEN_FILE` | Where the session is stored. Default `~/.config/nanit-logger/session.json`. |

Settings are read from real environment variables first, then from `./.env` (or the file
named by `NANIT_ENV_FILE`).

## Test plan for tonight

Run these in order. Each step says what you should see. Steps 1 to 10 passed against real
Nanit on 2026-12-07 (step 10 with a dry run only).

1. **Log in.** `nanit login` asks for email (unless `NANIT_EMAIL` is set), password (hidden,
   never stored) and the MFA code Nanit sends. It prints when the tokens expire.
   Then `nanit status` shows the stored session without touching the network.
2. **List babies.** `nanit babies` should show Robin.
3. **Read logs.** `nanit logs --since 24h`, then `nanit summary`.
   If you have ever logged anything in the Nanit app, also run `nanit logs --since 7d --raw`
   and keep the output: it shows Nanit's real field names, which is the best reference if
   a write is refused later.
4. **Dry run.** `nanit log bottle --amount 1oz --test --dry-run` prints the sentence and
   the exact request that would be sent. Nothing is sent.
5. **Write one TEST bottle.** `nanit log bottle --amount 1oz --test`
   - Success looks like `Logged a 1 oz bottle at 9:14 PM.` followed by `id: ...`.
   - If instead you see `Nanit rejected the entry (HTTP 422)` with Nanit's message below
     it, go to [If Nanit rejects a write](#if-nanit-rejects-a-write).
6. **Check the Nanit app.** The bottle should appear under today's care logs with the note
   `TEST`. Check the amount and time are right.
7. **Delete it.** `nanit delete <id> --dry-run`, then `nanit delete <id>`. Confirm it is
   gone in the app. If the delete is refused, delete the entry in the app (tap the three
   dots on the entry) and see the section below.
8. **Repeat for the other types.** `nanit log diaper --kind wet --test` and
   `nanit log nurse --side left --duration 5m --test`, checking and deleting each.
9. **Through the HTTP endpoint.** Start `nanit serve` in one terminal. In another:
   ```sh
   TOKEN=...   # the NANIT_SERVER_TOKEN from .env
   curl -s localhost:8765/health
   curl -s -X POST localhost:8765/log -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" \
     -d '{"text": "bottle 1 ounce 10 minutes ago", "test": true, "dry_run": true}'
   curl -s -X POST localhost:8765/log -H "Authorization: Bearer $TOKEN" \
     -H "Content-Type: application/json" -d '{"text": "bottle 1 ounce", "test": true}'
   curl -s localhost:8765/summary -H "Authorization: Bearer $TOKEN"
   ```
   Check the app, then delete with `nanit delete <entry_id from the reply>`.
10. **Through MCP.** Set up Claude Desktop or Claude Code as described in
    [MCP server](#mcp-server), then ask: "When was the last feed?", "Do a dry run of logging
    a 1 oz bottle", "Log a 1 oz test bottle", "Delete that entry".

## Commands

```
nanit login                     sign in (email, hidden password, MFA code)
nanit status                    stored session and token expiry, no network
nanit logout                    delete the stored session
nanit babies                    babies on the account
nanit logs --since 24h          recent entries (feeds, nursing, diapers, sleep, anything Nanit returns)
nanit summary                   last feed, last diaper, counts for the last 24 hours
nanit export --from 2026-12-04 --to 2026-12-31 --format csv --out robin.csv
nanit log bottle --amount 3oz [--type breastmilk|formula] [--at "10 min ago"]
nanit log nurse --side left|right|both [--duration 15m] [--at ...]
nanit log diaper --kind wet|dirty|both|dry [--at ...]
nanit log pump [--duration 15m] [--left 1oz] [--right 30ml] [--at ...]   # at least one of the three
nanit say "bottle 3 ounces 10 minutes ago"     the same parser the voice endpoint uses
nanit delete <entry-id>
nanit api GET '/babies/{baby}/calendar?start=...&end=...'    raw API call, for discovery
nanit serve [--host 0.0.0.0] [--port 8765]     HTTP server for voice/text
nanit mcp                       MCP server over stdio
```

- Every write takes `--dry-run` (shows the exact request, sends nothing) and `--test` (sets
  the note to `TEST` so the entry is easy to find and delete). The three `nanit log`
  commands also take `--note "text"`.
- Exit codes: 0 done, 2 the command or sentence was not understood (nothing sent), 1 any
  other failure, 3 Nanit accepted the write but what it stored could not be confirmed or
  differs from what was asked (look at the entry in the app).
- If a write times out or Nanit answers with a server error, the tool says it **could not
  confirm** the write and to check the Nanit app. It does not say "nothing was logged",
  because Nanit may have stored the entry: look before repeating it.
- Times: `--at` takes `"10 min ago"`, `"an hour ago"`, `4:52pm`, `16:52` or an ISO time.
  Without `--at`, the time is the moment the command runs, in `NANIT_TZ`. Nanit's calendar
  stores a start time per entry, so past times are sent as that start time.
- Nursing: the entry's time is the **start** of the session. With `--duration 15m` and no
  `--at`, the start is 15 minutes before now, because people log after the feed ends.
  `--side both --duration 20m` is split into 10 minutes per side.
- Bottle type: the bottle entries the Nanit app stores have no field for breast milk vs
  formula, so `--type` is written into the entry's note (`formula` or `breast milk`).
- `-v` shows token refresh and expiry log lines, and tracebacks on errors.
- `nanit logs --json` gives readable JSON; `--raw` gives Nanit's rows untouched.

## Voice: HTTP server and iPhone Shortcut

### The server

```sh
nanit serve                      # this Mac only (127.0.0.1:8765)
nanit serve --host 0.0.0.0       # reachable from your phone on the same Wi-Fi
```

| Endpoint | What it does |
|---|---|
| `POST /log` with `{"text": "bottle 3 ounces 10 minutes ago"}` | Parses the sentence, logs it, answers `{"ok": true, "message": "Logged a 3 oz bottle at 4:42 PM.", "entry_id": "..."}`. Optional `"dry_run": true` and `"test": true`. |
| `GET /summary` | `{"message": "Last feed: ... Last diaper: ... In the last 24 hours: ..."}` plus the numbers. |
| `GET /health` | `{"ok": true}`, no token needed. For checking the phone can reach the Mac. |

Everything except `/health` needs the header `Authorization: Bearer <NANIT_SERVER_TOKEN>`.
Every `/log` and `/summary` reply, including errors, has a `message` that is one sentence fit
to be spoken. The entry is timestamped at the moment the request arrives unless the sentence
says otherwise.

What the parser understands (rule-based, no AI):

- Bottles: "bottle 3 ounces", "fed him 90 ml an hour ago", "three ounce bottle of formula"
- Nursing: "nursed left 15 minutes", "breastfed both sides", "nursed left 10 minutes right 5 minutes"
- Diapers: "wet diaper", "poopy diaper", "pee and poop", "dirty diaper at 4:30pm", "dry diaper"
- Times: "10 minutes ago", "an hour ago", "at 4:52 pm", "yesterday at 11:45 pm"
- Amounts: "3.5", "three and a half", "3 1/2", "3½", ".5"

It rejects instead of guessing. "diaper" alone asks wet or dirty; "feed" alone asks bottle
or nursing; "bottle" alone asks how much; a clock time without am/pm, two things in one
sentence, or words like "maybe" and "or" are refused with a short spoken reason. One entry
per sentence. Some choices worth knowing:

- A clock time means today. "at 11:45 pm" said after midnight is refused as being in the
  future, with the hint to say "yesterday at 11:45 pm".
- Nursing with a duration and no time is logged as having started that long ago. With a
  time, the time is the start; a session that would end in the future is refused.
- "nursed both sides 20 minutes" is 10 a side; "20 minutes each" is 20 a side.
- Amounts over a hundred must be said in digits ("120 ml", not "a hundred and twenty").

### Reaching the Mac from your phone

Start with the same Wi-Fi:

1. Find the Mac's local name: System Settings → General → Sharing → Local hostname (for
   example `your-mac.local`), or run `scutil --get LocalHostName`. The IP address
   also works: `ipconfig getifaddr en0`.
2. Run `nanit serve --host 0.0.0.0`. macOS may ask whether Python may accept incoming
   connections: allow it.
3. On the phone, open `http://your-mac.local:8765/health` in Safari. You should
   see `{"ok":true}`.
4. The Mac has to be awake. `caffeinate -s nanit serve --host 0.0.0.0` keeps it awake while
   plugged in.

The traffic is plain HTTP inside your home network, protected by the bearer token. Do not
forward the port on your router. For use away from home, or for HTTPS, the simple option
later is [Tailscale](https://tailscale.com) on the Mac and both phones: the Shortcut then
uses the Mac's Tailscale name, and nothing is exposed to the internet. If the laptop turns
out to be asleep too often at 3 a.m., see [Running on Vercel](#running-on-vercel-optional):
the same server, always on, reachable from anywhere.

### Siri shortcuts

`shortcuts/make_shortcuts.py` builds eight ready-made shortcuts, so nothing has to be
assembled by hand on the phone:

| Shortcut | What it does |
|---|---|
| **Wet Diaper**, **Dirty Diaper**, **Wet and Dirty Diaper**, **Dry Diaper** | Log that diaper, now. No questions. |
| **Log Bottle** | Asks "How much?"; answer with the unit, like "30 ml" or "1 ounce". |
| **Log Nursing** | Asks which side (Left, Right, Both), then how many minutes. |
| **Log Robin** | Listens, then logs whatever you say: "bottle 35 ml ten minutes ago". |
| **Robin Summary** | Reads out the last feed, last diaper and today's counts. Changes nothing. |

Each one sends plain words to `POST /log` (or a `GET /summary`) with the bearer token, then
shows the server's `message`; Siri reads it aloud. Say "Hey Siri, wet diaper", or put them
on the Home Screen, in a widget, or on the Action Button.

```sh
python3 shortcuts/make_shortcuts.py https://your-copy.vercel.app
```

writes signed `.shortcut` files into `shortcuts/out/` (git-ignored: every file holds the
token). To install one, open the file on the iPhone or the Mac and choose **Add Shortcut**;
with iCloud sync on, a shortcut added on one device appears on the others. A simple way to
get the files to the phone is a folder in iCloud Drive, opened from the Files app. Delete
the files once the shortcuts are added. The first run of each shortcut asks to allow
connecting to the server: choose Always Allow.

`--dry-run` builds copies named "Dry Run ..." that log nothing (the server answers "Dry
run: would log ..."), for trying a change. To add a shortcut or change its words, edit
`SHORTCUTS` in that file. After changing `NANIT_SERVER_TOKEN`, build and add them again
and delete the old ones. Share a shortcut with your partner from the Shortcuts app.

Google Home and native Siri integration are not built. `/log` is plain text in, one
sentence out, so anything that can make an HTTP POST can use it later.

## MCP server

`nanit mcp` runs an MCP server over stdio with these tools: `get_recent_logs`,
`get_summary`, `export_logs`, `log_bottle`, `log_nursing`, `log_diaper`, `log_pumping`,
`log_sleep`, `log_solids`, `log_medication`, `delete_log`. Each log tool takes an optional `note`. There is no edit tool: to correct an
entry, log the corrected one and delete the old one.
The write tools take `dry_run` and `test`, like the CLI.

**Claude Code:**

```sh
claude mcp add nanit --env NANIT_ENV_FILE=/full/path/to/nanit-voice-logger/.env \
  -- /full/path/to/nanit-voice-logger/.venv/bin/nanit mcp
```

**Claude Desktop:** Settings → Developer → Edit Config, then add:

```json
{
  "mcpServers": {
    "nanit": {
      "command": "/full/path/to/nanit-voice-logger/.venv/bin/nanit",
      "args": ["mcp"],
      "env": { "NANIT_ENV_FILE": "/full/path/to/nanit-voice-logger/.env" }
    }
  }
}
```

Use full paths: the assistant does not start the server from this folder, so `NANIT_ENV_FILE`
tells it where the settings are. Restart Claude Desktop afterwards. The session file from
`nanit login` is shared, so log in once from the terminal first.

The tool logic lives in `tools.py` and knows nothing about MCP; `mcp_server.py` only wires
it up, for stdio and for the connector below.

### Connector for Claude and ChatGPT (phone included)

The HTTP server also answers the same eleven tools at one extra address when
`NANIT_MCP_SECRET` is set:

```
https://your-copy.vercel.app/mcp/<NANIT_MCP_SECRET>
```

Claude and ChatGPT cannot send a bearer header to a custom connector, so the secret is part
of the address. A wrong address gets the same 404 as any unknown one, and only POST is
answered. Each request stands alone (no sessions), which is what lets it run on Vercel.

Copy the address without showing it on screen:

```sh
printf 'https://your-copy.vercel.app/mcp/%s' "$(grep '^NANIT_MCP_SECRET=' .env | cut -d= -f2-)" | pbcopy
```

- **Claude:** claude.ai → Settings → Connectors → Add custom connector. Paste the address;
  leave the OAuth fields empty.
- **ChatGPT:** chatgpt.com → Settings → Apps & Connectors → turn on Developer mode →
  Create. Paste the address; authentication: none.

A connector added on the web is available in the phone app on the same account. Then just
say what happened: "Robin had 35 ml ten minutes ago", "when was the last feed?", "delete
that last diaper". The tool descriptions tell the assistant to ask rather than guess an
amount, side or diaper kind.

To cut every connector off, change `NANIT_MCP_SECRET` (in `.env` and in the Vercel project,
then redeploy) and add the new address again.

## Running on Vercel (optional)

**Deployed on 2026-12-07** as the Vercel project `nanit-voice-logger` (team
`your-team`) at `https://your-copy.vercel.app`, with the private Blob
store `nanit-session`. `/health`, `/summary` and a real TEST write through `/log` were checked
there. The steps below are how it was set up, for doing it again.

Why: the server then runs all the time at an HTTPS address, so the Shortcut works when the
Mac is asleep and away from home. The price: the Nanit session (the two tokens, never the
password) is kept in Vercel's storage instead of only on your Mac, and the endpoint is on
the public internet, protected only by the bearer token.

How it fits together: Vercel has no disk that lasts between requests, so the session lives
in one file in a **private** Vercel Blob store. The Mac's CLI and the deployed server both
read and write that one copy (Nanit replaces the refresh token on every refresh, so two
copies would knock each other out). Logging in, with password and MFA, still happens only
on the Mac.

One-time setup, on the Mac, in this folder (needs Node.js for the Vercel CLI):

```sh
npm install -g vercel
vercel link                      # log in, pick your team, create project "nanit-voice-logger"
vercel blob create-store nanit-session --access private --yes --environment production
python3 -c "import secrets; print(secrets.token_urlsafe(32))"    # copy the output...
vercel env add NANIT_SERVER_TOKEN production --sensitive         # ...and paste it here
vercel env add NANIT_MCP_SECRET production --sensitive           # optional: the connector secret
vercel --prod                    # deploy; prints the address
vercel env pull .env.vercel --environment production   # the project's settings, including BLOB_READ_WRITE_TOKEN
```

Then put two lines into `.env` (copy the token's value from `.env.vercel`, then delete
`.env.vercel`; both files are git-ignored):

```
NANIT_SESSION_STORE=vercel-blob
BLOB_READ_WRITE_TOKEN=vercel_blob_rw_...
```

and log in again so the session is written to the Blob store:

```sh
nanit login
nanit status          # "Session stored in: Vercel Blob store ..."
curl -s https://<your-project>.vercel.app/health
curl -s https://<your-project>.vercel.app/summary -H "Authorization: Bearer <NANIT_SERVER_TOKEN>"
```

In the Shortcut, use `https://<your-project>.vercel.app/log` as the URL and the new token.
Use the project's main address, not the long per-deployment address: Vercel puts its own
login page in front of those.

Things to know:

- `app.py` is the entry point Vercel looks for. On Vercel it refuses to start without the
  Blob store and the server token; `vercel logs` shows why.
- `vercel link` connected the GitHub repository, so every push to `main` deploys to
  production by itself. `vercel --prod` deploys the folder as it is, without a push.
- The deployed server and the Mac currently use the same `NANIT_SERVER_TOKEN`. To change it:
  `vercel env rm NANIT_SERVER_TOKEN production`, add the new one, deploy, and update `.env`
  and the Shortcut.
- Timezones worked on Vercel without `tzdata`. If a request ever fails with
  `ZoneInfoNotFoundError` in `vercel logs`, add `"tzdata"` to `dependencies` in
  `pyproject.toml` and deploy again.
- Vercel's logs will contain the sentences sent to `/log`.
- To go back to Mac-only: remove the two lines from `.env`, run `nanit login`, and delete the
  Vercel project and Blob store in the Vercel dashboard. The old session in the store dies
  with the next refresh on the Mac.
- If the Mac and the server ever refresh in the same instant, the loser reads the store
  again and uses the winner's tokens. If a session is lost anyway, `nanit login` fixes it.

## If Nanit rejects a write

The write shapes in `diary_api.py` were accepted by Nanit on 2026-12-07, but Nanit can change
them. It happened twice in the first two days: a nursing entry without `right_duration` was
refused, then one without `comment`, and each time the message said so. The server logs
Nanit's answer (`vercel logs`, the line starting "Nanit rejected a write").

1. The error shows the HTTP status and Nanit's own answer, for example a validation message
   naming a missing or unexpected field. Keep that text.
2. Try a corrected body directly, without changing code:
   ```sh
   nanit api POST '/babies/{baby}/diary/logs' \
     --json '{"type": "diaper_change", "time": 1796500000, "change_type": "pee", "comment": "TEST"}'
   ```
   `{baby}` is filled in for you. It asks before sending anything that is not a GET. Use a
   current Unix time (`date +%s`). Change one thing at a time until Nanit answers 201, then
   delete the entry (the answer shows its `uid`) with `nanit delete <uid>`.
3. Put the working shape into `build_create` (or `build_delete`) in
   `src/nanit_logger/diary_api.py`, update the status table at the top of that file, and
   run `pytest -q`. The tests pin the exact bodies, so update them to match.
4. `nanit logs --raw` shows how Nanit stores entries you made in the app, which is the best
   hint for field names (including whether bottles carry a breast milk/formula field).

If the messages do not get you there, the reliable fallback is to capture one request from
the real app with a proxy such as mitmproxy or Proxyman (log one bottle, one diaper and one
delete), and copy the shapes from there.

Pasting Nanit's error text to Claude along with `diary_api.py` is the quickest way to get
the fix written.

## Sessions and re-login

- The session (access token and refresh token) is stored in `~/.config/nanit-logger/session.json`
  with permissions 0600 (or in a private Vercel Blob store when
  [running on Vercel](#running-on-vercel-optional)). The password is never stored.
- The access token is refreshed automatically shortly before it expires (it lasts 3
  hours) and after any rejected call. The CLI, HTTP server and MCP server share the file and
  take a lock so they do not trip over each other's refresh.
- MFA is only asked for again when the refresh token itself stops working. Then every
  command says `Session expired. Run: nanit login`, and the server answers
  "The Nanit session has expired. Run nanit login on the Mac."
- How long a session lasts is not documented anywhere. To learn it: `nanit status` shows
  when you logged in and both expiry times when the tokens reveal them, and when a session
  finally dies a warning line says how long it lasted since login.
- **Switching to a caregiver/service account later:** set `NANIT_EMAIL` to the new account
  (and optionally a separate `NANIT_TOKEN_FILE`), then `nanit login`. Nothing else is tied
  to the account. One caution from the upstream project's notes: Nanit offers care logs to
  Owner and Admin accounts, so check that the invited account's role can see and add care
  logs before relying on it. A 403 from Nanit is reported as exactly that.

## Security notes

- `.env`, session files and exports are in `.gitignore`. Do not commit them.
- The HTTP server refuses to start without a token of at least 16 characters and binds to
  127.0.0.1 unless told otherwise. With the token it offers `/log`, `/summary` and `/health`
  only: no delete, export or raw API calls.
- The connector address (`/mcp/<NANIT_MCP_SECRET>`) is different: whoever has the full
  address can read, add, **delete and export** entries, with no other check. It is stored
  by Claude and ChatGPT in the connector settings and appears in Vercel's request logs.
  Treat it like a password, and leave `NANIT_MCP_SECRET` unset if you do not use it.
- The built shortcut files and the shortcuts themselves hold the bearer token.
- Anyone with the bearer token and network access to the server can add entries to your
  care log and read the summary. Treat the token like a password; change it in `.env` (or
  in the Vercel project) and in the Shortcut if a phone is lost.
- On Vercel all of these are on the public internet, and the Nanit tokens sit
  in Vercel's Blob storage, readable by anyone with access to your Vercel account or the
  `BLOB_READ_WRITE_TOKEN`.
- Exports contain your baby's data. `nanit export --out` writes wherever you point it.

## Development

```sh
pytest -q
```

All tests run with the Nanit API faked (`tests/nanit_server.py`, `tests/fakes.py`). They
prove this code's behaviour, not Nanit's. Layout:

| File | Role |
|---|---|
| `api.py` | HTTP calls to Nanit: login, refresh, babies, calendar |
| `net.py` | Opens every HTTP session; falls back to the system CA bundle when Python has none |
| `shortcuts/make_shortcuts.py` | Builds the signed Siri shortcut files (outside the package; Mac only) |
| `diary_api.py` | The only place that knows what a write looks like |
| `tokens.py`, `auth.py` | Session file, refresh locking, login |
| `stores.py` | Where the session is kept: the local file, or a Vercel Blob |
| `service.py` | What the CLI, HTTP server and MCP server all call |
| `tools.py` | Shared logic behind the HTTP endpoints and the MCP tools |
| `parser.py`, `timeparse.py`, `units.py` | Sentence, time and amount parsing |
| `phrases.py`, `summary.py`, `export.py` | Confirmation sentences, summary, CSV/JSON |
| `cli.py`, `server.py`, `mcp_server.py` | The three front ends |
| `app.py` (top level) | Entry point for Vercel only |

## License

MIT. See [LICENSE](LICENSE) and [NOTICE.md](NOTICE.md).
