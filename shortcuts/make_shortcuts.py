"""Build the Siri shortcuts that talk to the voice server. Run on a Mac.

    python3 shortcuts/make_shortcuts.py https://your-copy.vercel.app

writes one signed .shortcut file per shortcut into shortcuts/out/ (git-ignored: every file
holds NANIT_SERVER_TOKEN). Open a file on the Mac or the iPhone and choose Add Shortcut; with
iCloud sync on, a shortcut added on one appears on the other. Delete the files afterwards.

--dry-run builds copies named "Dry Run ..." that send dry_run=true, so the server answers
"Dry run: would log ..." and nothing reaches Nanit. Use them to try a change, then delete them.

--shareable builds the two shortcuts anyone can add (shortcuts/share/, committed): they hold
no address and no token. Shortcuts asks for both when the shortcut is added, and the answers
stay on that person's phone. No address argument is needed for these.

Everything a shortcut sends is plain text to POST /log (the same text you could say), or a
GET /summary. To add a shortcut, add an entry to SHORTCUTS below.
"""

from __future__ import annotations

import argparse
import plistlib
import subprocess
import sys
import uuid
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
OUT = Path(__file__).resolve().parent / "out"
OBJECT = "￼"  # stands for a variable inside a Shortcuts text


# --- small builders for the Shortcuts file format --------------------------------------


def new_id() -> str:
    return str(uuid.uuid4()).upper()


def text(template: str, **variables: dict) -> dict:
    """A Shortcuts text. ``{name}`` in the template is replaced by that variable."""
    string, attachments = "", {}
    rest = template
    while "{" in rest:
        before, _, after = rest.partition("{")
        name, _, rest = after.partition("}")
        string += before
        attachments[f"{{{len(string)}, 1}}"] = variables[name]
        string += OBJECT
    string += rest
    value: dict = {"string": string}
    if attachments:
        value["attachmentsByRange"] = attachments
    return {"Value": value, "WFSerializationType": "WFTextTokenString"}


def output_of(action: dict, name: str) -> dict:
    """A reference to what an earlier action produced."""
    return {
        "OutputUUID": action["WFWorkflowActionParameters"]["UUID"],
        "Type": "ActionOutput",
        "OutputName": name,
    }


def as_input(variable: dict) -> dict:
    return {"Value": variable, "WFSerializationType": "WFTextTokenAttachment"}


def action(identifier: str, **parameters) -> dict:
    return {
        "WFWorkflowActionIdentifier": f"is.workflow.actions.{identifier}",
        "WFWorkflowActionParameters": {"UUID": new_id(), **parameters},
    }


def dictionary(items: list[dict]) -> dict:
    return {
        "Value": {"WFDictionaryFieldValueItems": items},
        "WFSerializationType": "WFDictionaryFieldValue",
    }


def text_item(key: str, value: dict) -> dict:
    return {"WFItemType": 0, "WFKey": text(key), "WFValue": value}


def true_item(key: str) -> dict:
    return {
        "WFItemType": 4,
        "WFKey": text(key),
        "WFValue": {"Value": True, "WFSerializationType": "WFNumberSubstitutableState"},
    }


# --- the pieces every shortcut shares ---------------------------------------------------


def ask(prompt: str, kind: str = "Text") -> dict:
    return action("ask", WFAskActionPrompt=prompt, WFInputType=kind)


def choose(prompt: str, options: list[str]) -> list[dict]:
    options_list = action("list", WFItems=options)
    chosen = action(
        "choosefromlist",
        WFInput=as_input(output_of(options_list, "List")),
        WFChooseFromListActionPrompt=text(prompt),
    )
    return [options_list, chosen]


def _url(base, path: str):
    """The address to call. ``base`` is a plain address, or a reference to an earlier action."""
    return f"{base}{path}" if isinstance(base, str) else text("{base}" + path, base=base)


def _bearer(token) -> dict:
    """The Authorization value. ``token`` is the token itself, or a reference to an action."""
    return text(f"Bearer {token}") if isinstance(token, str) else text("Bearer {token}", token=token)


def call_server(url, token, body: list[dict] | None) -> dict:
    """Get Contents of URL with the bearer token. ``body`` None means a plain GET."""
    parameters = {
        "WFURL": url,
        "ShowHeaders": True,
        "WFHTTPHeaders": dictionary([text_item("Authorization", _bearer(token))]),
    }
    if body is not None:
        parameters |= {
            "WFHTTPMethod": "POST",
            "WFHTTPBodyType": "JSON",
            "WFJSONValues": dictionary(body),
        }
    return action("downloadurl", **parameters)


def show_message(response: dict) -> list[dict]:
    """Pull ``message`` out of the server's answer and show it (Siri reads it aloud)."""
    message = action(
        "getvalueforkey",
        WFInput=as_input(output_of(response, "Contents of URL")),
        WFDictionaryKey="message",
    )
    shown = action("showresult", Text=text("{m}", m=output_of(message, "Dictionary Value")))
    return [message, shown]


def log_shortcut(base, token, dry_run: bool, before: list[dict], said: dict) -> list:
    body = [text_item("text", said)]
    if dry_run:
        body.append(true_item("dry_run"))
    response = call_server(_url(base, "/log"), token, body)
    return [*before, response, *show_message(response)]


# --- the shortcuts ----------------------------------------------------------------------
# name -> (icon colour, function building the actions)


def fixed(words: str):
    return lambda base, token, dry: log_shortcut(base, token, dry, [], text(words))


def bottle(base, token, dry):
    amount = ask("How much? Say the unit too, like 30 ml or 1 ounce.")
    said = text("bottle {a}", a=output_of(amount, "Provided Input"))
    return log_shortcut(base, token, dry, [amount], said)


def nursing(base, token, dry):
    options, side = choose("Which side?", ["Left", "Right", "Both"])
    minutes = ask("How many minutes?", "Number")
    said = text(
        "nursed {s} {m} minutes",
        s=output_of(side, "Chosen Item"),
        m=output_of(minutes, "Provided Input"),
    )
    return log_shortcut(base, token, dry, [options, side, minutes], said)


def dictated(base, token, dry):
    heard = action("dictatetext")
    said = text("{t}", t=output_of(heard, "Dictated Text"))
    return log_shortcut(base, token, dry, [heard], said)


def summary(base, token, dry):
    response = call_server(_url(base, "/summary"), token, None)
    return [response, *show_message(response)]


BLUE, YELLOW, ORANGE, PINK, TEAL, PURPLE, GREEN, GREY = (
    463140863, 4274264319, 4271458815, 3980825855, 431817727, 2071128575, 4292093695, 2846468607,
)  # fmt: skip
GLYPH = 59511
SHORTCUTS = {
    "Wet Diaper": (BLUE, fixed("wet diaper")),
    "Dirty Diaper": (ORANGE, fixed("dirty diaper")),
    "Wet and Dirty Diaper": (YELLOW, fixed("wet and dirty diaper")),
    "Dry Diaper": (GREY, fixed("dry diaper")),
    "Log Bottle": (TEAL, bottle),
    "Log Nursing": (PINK, nursing),
    "Log Robin": (PURPLE, dictated),
    "Robin Summary": (GREEN, summary),
}


# The shortcuts anyone can add: say anything, or hear how the day is going.
SHAREABLE = {
    "Log Baby": (PURPLE, dictated),
    "Baby Summary": (GREEN, summary),
}
ADDRESS_QUESTION = (
    "Your Bottle Rocket address, with no slash at the end. "
    "Copy it from the Siri section of your copy's page."
)
TOKEN_QUESTION = "Your voice token. Copy it from the Siri section of your copy's page."
SHARE = Path(__file__).resolve().parent / "share"


def shareable_file(colour: int, build) -> bytes:
    """A shortcut with no address or token inside: Shortcuts asks for both when it is added.

    The first two actions are plain Text actions that hold the answers; everything after
    refers to them. The questions name those actions by position, so they must stay first.
    """
    address = action("gettext", WFTextActionText="https://")
    token = action("gettext", WFTextActionText="")
    rest = build(output_of(address, "Text"), output_of(token, "Text"), False)
    questions = [
        {
            "ActionIndex": index,
            "Category": "Parameter",
            "DefaultValue": default,
            "ParameterKey": "WFTextActionText",
            "Text": question,
        }
        for index, (question, default) in enumerate(
            [(ADDRESS_QUESTION, "https://"), (TOKEN_QUESTION, "")]
        )
    ]
    return shortcut_file(colour, [address, token, *rest], questions)


def shortcut_file(colour: int, actions: list[dict], questions: list[dict] | None = None) -> bytes:
    return plistlib.dumps(
        {
            "WFWorkflowClientVersion": "2607.0.2",
            "WFWorkflowMinimumClientVersion": 900,
            "WFWorkflowMinimumClientVersionString": "900",
            "WFWorkflowIcon": {
                "WFWorkflowIconStartColor": colour,
                "WFWorkflowIconGlyphNumber": GLYPH,
            },
            "WFWorkflowImportQuestions": questions or [],
            "WFWorkflowTypes": ["Watch"],
            "WFWorkflowInputContentItemClasses": [],
            "WFWorkflowHasShortcutInputVariables": False,
            "WFWorkflowActions": actions,
        },
        fmt=plistlib.FMT_BINARY,
    )


def read_token() -> str:
    sys.path.insert(0, str(REPO / "src"))
    from nanit_logger.config import read_env_file

    token = read_env_file(REPO / ".env").get("NANIT_SERVER_TOKEN", "")
    if len(token) < 16:
        raise SystemExit("NANIT_SERVER_TOKEN is missing from .env")
    return token


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("base", nargs="?", help="the server address, e.g. https://name.vercel.app")
    parser.add_argument("--dry-run", action="store_true", help='build "Dry Run ..." copies')
    parser.add_argument("--only", action="append", help="build just this shortcut (repeatable)")
    parser.add_argument("--shareable", action="store_true", help="build the ask-on-add shortcuts")
    args = parser.parse_args()

    if args.shareable:
        files = {name: (SHARE, shareable_file(colour, build)) for name, (colour, build) in SHAREABLE.items()}
    else:
        if not args.base:
            parser.error("the server address is required (or use --shareable)")
        base, token = args.base.rstrip("/"), read_token()
        files = {}
        for name, (colour, build) in SHORTCUTS.items():
            if args.only and name not in args.only:
                continue
            if args.dry_run and build is summary:
                continue  # reads only: nothing to dry-run
            title = f"Dry Run {name}" if args.dry_run else name
            files[title] = (OUT, shortcut_file(colour, build(base, token, args.dry_run)))
    for title, (folder, content) in files.items():
        folder.mkdir(exist_ok=True)
        unsigned = folder / f"unsigned-{title}.shortcut"  # `shortcuts sign` wants this ending
        signed = folder / f"{title}.shortcut"
        unsigned.write_bytes(content)
        result = subprocess.run(
            ["shortcuts", "sign", "--mode", "anyone", "--input", unsigned, "--output", signed],
            capture_output=True,
            text=True,
        )
        unsigned.unlink()
        if result.returncode or not signed.exists():
            raise SystemExit(f"Could not sign {title}: {result.stderr.strip()[-300:]}")
        print(f"built {signed.relative_to(REPO)}")


if __name__ == "__main__":
    main()
