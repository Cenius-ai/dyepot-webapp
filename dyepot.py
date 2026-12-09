#!/usr/bin/env python3
"""DyePot - a local journal for natural dyers.

Three things live in one JSON document: an editable mordant ratio reference with
a percent-of-fibre-weight grams calculator, a dyebath exhaustion log, and a
plant harvest inventory organised by species.

Standard library only. No network calls, no telemetry. Every write lands in
$DYEPOT_HOME/dyepot.json (default ~/.dyepot/dyepot.json) through an atomic
replace, so the journal is never left half written.
"""

from __future__ import annotations

import argparse
import getpass
import hashlib
import json
import os
import re
import secrets
import sys
import tempfile
import textwrap
from datetime import date, datetime
from typing import Any, Dict, List, Optional, Sequence, Tuple

VERSION = "1.0.0"
SCHEMA_VERSION = 1
PBKDF2_ITERATIONS = 200_000
SALT_BYTES = 16
DEFAULT_WIDTH = 80
MIN_RULE = 10
MIN_FIBER_G = 0.1
MAX_FIBER_G = 50000.0
MAX_ATTEMPTS = 3
DEFAULT_DISPLAY_NAME = "dyer"
PARTS = ("root", "leaf", "flower", "bark", "stem", "whole")
STRENGTHS = ("light", "standard", "heavy")

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_AUTH = 3
EXIT_DATA = 4

# --------------------------------------------------------------------------
# Committed design direction: calm-precise, terminal surface, ONE accent.
#   accent  #008e9a  ==  oklch(0.58 0.12 203)
#   type    system monospace only, compact density, aligned columns
#   shape   ASCII rules as separators, same treatment on every surface
#   signal  the accent rides on the ">" marker glyph, so a plain pipe (and
#           --plain, and NO_COLOR) reads exactly the same without colour.
# Colour is only ever the accent, and only on a TTY with colour enabled.
# --------------------------------------------------------------------------
THEME = {
    "accent_hex": "#008e9a",
    "accent_oklch": "oklch(0.58 0.12 203)",
    "accent_ansi": "38;2;0;142;154",
    "marker": ">",
    "rule": "-",
    "gutter": 2,
}

USE_COLOUR = False

SEED_MORDANTS: Tuple[Dict[str, Any], ...] = (
    {
        "code": "ALUM",
        "name": "Alum",
        "wof_low": 2.0,
        "wof_default": 4.0,
        "wof_high": 8.0,
        "note": (
            "Potassium aluminium sulfate. The everyday default for wool and "
            "silk; use the low end for pale shades and the high end for deep "
            "cellulose colours."
        ),
    },
    {
        "code": "IRON",
        "name": "Iron",
        "wof_low": 1.0,
        "wof_default": 2.0,
        "wof_high": 4.0,
        "note": (
            "Ferrous sulfate. The saddening agent: pulls colours toward grey "
            "and black. Past 4 percent of fibre weight wool turns brittle, so "
            "stay light and rinse well."
        ),
    },
    {
        "code": "COPPER",
        "name": "Copper",
        "wof_low": 1.0,
        "wof_default": 2.0,
        "wof_high": 3.0,
        "note": (
            "Copper sulfate. Greens and deepens browns; keep the bath cool and "
            "move the fibre for even take-up. Overdone copper dulls protein "
            "fibres."
        ),
    },
    {
        "code": "TIN",
        "name": "Tin",
        "wof_low": 0.5,
        "wof_default": 1.0,
        "wof_high": 2.0,
        "note": (
            "Stannous chloride. Brightens colour but degrades silk and wool "
            "above 1 percent; use on cotton or as a short dip at the top of "
            "the range."
        ),
    },
    {
        "code": "TANNIN",
        "name": "Tannin",
        "wof_low": 5.0,
        "wof_default": 10.0,
        "wof_high": 20.0,
        "note": (
            "Gallnut or sumac extract. Cellulose pretannage before alum; the "
            "high end is for hard plant fibres such as hemp and linen."
        ),
    },
)


# --------------------------------------------------------------------------
# Errors and exit codes
# --------------------------------------------------------------------------


class DyePotError(Exception):
    """An error that maps to a documented exit code."""

    exit_code = EXIT_USAGE


class UsageError(DyePotError):
    """Bad usage or invalid input. Nothing is written."""

    exit_code = EXIT_USAGE


class AuthError(DyePotError):
    """The passphrase was refused. Nothing is written."""

    exit_code = EXIT_AUTH


class DataError(DyePotError):
    """The journal file is missing, unreadable or not valid JSON."""

    exit_code = EXIT_DATA


class DyePotArgumentParser(argparse.ArgumentParser):
    """argparse that reports in one line and raises instead of exiting."""

    def error(self, message: str) -> None:  # type: ignore[override]
        usage = self.format_usage().strip()
        raise UsageError("%s\n%s: error: %s" % (usage, self.prog, message))


# --------------------------------------------------------------------------
# Paths and the JSON document
# --------------------------------------------------------------------------


def data_home() -> str:
    override = os.environ.get("DYEPOT_HOME", "").strip()
    if override:
        return os.path.abspath(os.path.expanduser(override))
    return os.path.join(os.path.expanduser("~"), ".dyepot")


def journal_path() -> str:
    return os.path.join(data_home(), "dyepot.json")


def display_path(path: Optional[str] = None) -> str:
    target = path or journal_path()
    home = os.path.expanduser("~")
    if home and target.startswith(home + os.sep):
        return "~" + target[len(home):]
    return target


def ensure_home() -> str:
    """Create $DYEPOT_HOME with mode 0700."""
    home = data_home()
    try:
        os.makedirs(home, mode=0o700, exist_ok=True)
        os.chmod(home, 0o700)
    except OSError as exc:
        raise DataError("cannot use data directory %s: %s" % (display_path(home), exc))
    return home


def seed_mordants(today: Optional[str] = None) -> List[Dict[str, Any]]:
    stamp = today or date.today().isoformat()
    return [
        {
            "code": row["code"],
            "name": row["name"],
            "wof_low": float(row["wof_low"]),
            "wof_default": float(row["wof_default"]),
            "wof_high": float(row["wof_high"]),
            "note": row["note"],
            "seeded": True,
            "updated_at": stamp,
        }
        for row in SEED_MORDANTS
    ]


def new_journal(display_name: str = DEFAULT_DISPLAY_NAME) -> Dict[str, Any]:
    today = date.today().isoformat()
    return {
        "schema_version": SCHEMA_VERSION,
        "profile": {
            "id": "local",
            "display_name": display_name or DEFAULT_DISPLAY_NAME,
            "passphrase_hash": None,
            "passphrase_salt": None,
            "pbkdf2_iterations": PBKDF2_ITERATIONS,
            "created_at": today,
        },
        "mordants": seed_mordants(today),
        "dyebaths": [],
        "species": [],
        "harvests": [],
        "next_dyebath_id": 1,
        "next_harvest_id": 1,
    }


def _next_id(rows: Sequence[Dict[str, Any]], stored: Any) -> int:
    highest = max((int(row.get("id", 0)) for row in rows), default=0)
    try:
        candidate = int(stored)
    except (TypeError, ValueError):
        candidate = 1
    return max(highest + 1, candidate, 1)


def normalize_journal(raw: Any) -> Dict[str, Any]:
    """Fill in anything a hand-edited journal lost, and refuse future schemas."""
    if not isinstance(raw, dict):
        raise DataError(
            "%s is not a DyePot journal - restore a backup or delete it to start fresh"
            % display_path()
        )
    version = raw.get("schema_version", SCHEMA_VERSION)
    if version != SCHEMA_VERSION:
        raise DataError(
            "%s has schema_version %s; this build reads %s"
            % (display_path(), version, SCHEMA_VERSION)
        )
    doc = dict(raw)
    doc["schema_version"] = SCHEMA_VERSION
    profile = doc.get("profile")
    if not isinstance(profile, dict):
        profile = {}
    profile.setdefault("id", "local")
    profile.setdefault("display_name", DEFAULT_DISPLAY_NAME)
    profile.setdefault("passphrase_hash", None)
    profile.setdefault("passphrase_salt", None)
    profile.setdefault("pbkdf2_iterations", PBKDF2_ITERATIONS)
    profile.setdefault("created_at", date.today().isoformat())
    doc["profile"] = profile
    for key in ("mordants", "dyebaths", "species", "harvests"):
        if not isinstance(doc.get(key), list):
            doc[key] = []
    doc["next_dyebath_id"] = _next_id(doc["dyebaths"], doc.get("next_dyebath_id"))
    doc["next_harvest_id"] = _next_id(doc["harvests"], doc.get("next_harvest_id"))
    return doc


def save_journal(doc: Dict[str, Any]) -> None:
    """Write the document atomically: temp file in the same directory, then replace."""
    home = ensure_home()
    target = journal_path()
    try:
        handle, tmp_path = tempfile.mkstemp(prefix=".dyepot-", suffix=".tmp", dir=home)
    except OSError as exc:
        raise DataError("cannot write to %s: %s" % (display_path(home), exc))
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            json.dump(doc, stream, indent=2)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(tmp_path, 0o600)
        os.replace(tmp_path, target)
    except OSError as exc:
        raise DataError("could not save %s: %s" % (display_path(target), exc))
    finally:
        # os.replace consumes the temp file; a leftover means the write failed.
        if os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def read_journal() -> Tuple[Dict[str, Any], bool]:
    """Load the journal, seeding it on first run. Returns (document, created_now)."""
    path = journal_path()
    if not os.path.exists(path):
        doc = new_journal(prompt_display_name())
        save_journal(doc)
        return doc, True
    try:
        if os.path.getsize(path) > 1_000_000:
            print("reading data file...", file=sys.stderr)
        with open(path, "r", encoding="utf-8") as stream:
            raw = json.load(stream)
    except ValueError as exc:
        line = getattr(exc, "lineno", "?")
        column = getattr(exc, "colno", "?")
        raise DataError(
            "%s is not valid JSON - restore a backup or delete it to start fresh "
            "(line %s, column %s)" % (display_path(path), line, column)
        )
    except OSError as exc:
        raise DataError("cannot read %s: %s" % (display_path(path), exc))
    return normalize_journal(raw), False


# --------------------------------------------------------------------------
# Profile, passphrase and the unlock gate
# --------------------------------------------------------------------------


def prompt_display_name() -> str:
    if not sys.stdin.isatty():
        return DEFAULT_DISPLAY_NAME
    print(
        "Enter a name for this journal (Enter to accept %s): " % DEFAULT_DISPLAY_NAME,
        end="",
        file=sys.stderr,
        flush=True,
    )
    answer = sys.stdin.readline().strip()
    return answer or DEFAULT_DISPLAY_NAME


def read_passphrase(prompt: str = "Passphrase: ") -> str:
    if sys.stdin.isatty():
        try:
            return getpass.getpass(prompt)
        except (EOFError, KeyboardInterrupt):
            return ""
    print(prompt, end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().rstrip("\n")


def hash_passphrase(passphrase: str, salt_hex: str, iterations: int) -> str:
    salt = bytes.fromhex(salt_hex)
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode("utf-8"), salt, iterations).hex()


def verify_passphrase(profile: Dict[str, Any], passphrase: str) -> bool:
    stored = profile.get("passphrase_hash")
    if not stored:
        return True
    try:
        iterations = int(profile.get("pbkdf2_iterations") or PBKDF2_ITERATIONS)
        candidate = hash_passphrase(passphrase, profile.get("passphrase_salt") or "", iterations)
    except ValueError:
        return False
    return secrets.compare_digest(candidate, str(stored))


def unlock(doc: Dict[str, Any], prompt: str = "Passphrase: ") -> None:
    """Ask once per invocation; three refusals exit 3 with the journal untouched."""
    profile = doc["profile"]
    if not profile.get("passphrase_hash"):
        return
    for _ in range(MAX_ATTEMPTS):
        if verify_passphrase(profile, read_passphrase(prompt)):
            return
        print("Wrong passphrase.", file=sys.stderr)
    raise AuthError("Wrong passphrase.")


def ask_new_passphrase() -> str:
    first = read_passphrase("New passphrase: ")
    if not first:
        raise UsageError("passphrase must not be empty - nothing was set")
    if first != read_passphrase("Repeat passphrase: "):
        raise UsageError("passphrases did not match - nothing was set")
    return first


# --------------------------------------------------------------------------
# Output: aligned columns, ASCII rules, wrapping inside the width
# --------------------------------------------------------------------------


def use_colour(raw: bool) -> None:
    global USE_COLOUR
    USE_COLOUR = bool(raw)


def paint(text: str) -> str:
    if not USE_COLOUR:
        return text
    return "\x1b[%sm%s\x1b[0m" % (THEME["accent_ansi"], text)


def rule(width: int) -> str:
    return THEME["rule"] * max(MIN_RULE, width)


def block_header(title: str, width: int) -> List[str]:
    left = "DyePot - %s" % title
    right = "journal: %s" % display_path()
    gap = width - len(left) - len(right)
    first = "%s%s%s" % (paint(left), " " * gap, right) if gap >= 2 else paint(left)
    return [first, rule(width)]


def wrap_hint(text: str, width: int) -> List[str]:
    marker = THEME["marker"] + " "
    body = textwrap.wrap(text, max(24, width - len(marker))) or [""]
    return [paint(marker) + body[0]] + [" " * len(marker) + line for line in body[1:]]


def print_block(
    title: str,
    body: Sequence[str],
    width: int,
    hints: Sequence[str] = (),
    json_payload: Any = None,
) -> None:
    if json_payload is not None:
        print(json.dumps(json_payload, indent=2))
        return
    lines = block_header(title, width)
    for line in body:
        if len(line) <= width or not line.strip():
            lines.append(line)
            continue
        indent = re.match(r"\s*", line).group(0)
        lines.extend(textwrap.wrap(line, width, subsequent_indent=indent))
    if hints:
        lines.append("")
        for hint in hints:
            lines.extend(wrap_hint(hint, width))
    print("\n".join(lines))


def render_table(
    headers: Sequence[str],
    rows: Sequence[Sequence[str]],
    width: int = DEFAULT_WIDTH,
    wrap_index: Optional[int] = None,
    right_align: Sequence[int] = (),
) -> List[str]:
    """Aligned plain-text table; one column may wrap so the table fits the width."""
    if not rows:
        return []
    cols = len(headers)
    cells = [[str(cell) for cell in row] for row in rows]
    widths = [len(headers[i]) for i in range(cols)]
    for row in cells:
        for i in range(cols):
            widths[i] = max(widths[i], len(row[i]))
    gutter = THEME["gutter"] * (cols - 1)
    if wrap_index is not None:
        fixed = sum(widths) - widths[wrap_index] + gutter
        widths[wrap_index] = max(12, min(widths[wrap_index], width - fixed))
    right = set(right_align)

    def join(parts: Sequence[str]) -> str:
        padded = [
            part.rjust(widths[i]) if i in right else part.ljust(widths[i])
            for i, part in enumerate(parts)
        ]
        return "  ".join(padded).rstrip()

    lines = [join(headers), join([THEME["rule"] * w for w in widths])]
    for row in cells:
        chunks: List[List[str]] = []
        for i, cell in enumerate(row):
            if i == wrap_index:
                chunks.append(textwrap.wrap(cell, widths[i]) or [""])
            else:
                chunks.append([cell])
        for line_no in range(max(len(chunk) for chunk in chunks)):
            lines.append(
                join([chunk[line_no] if line_no < len(chunk) else "" for chunk in chunks])
            )
    return lines


def kv_block(pairs: Sequence[Tuple[str, str]]) -> List[str]:
    label_width = max(len(label) for label, _ in pairs)
    return ["%s  %s" % (label.ljust(label_width), value) for label, value in pairs]


def fmt_pct(value: Any) -> str:
    return "%.1f" % float(value)


def fmt_g(value: Any) -> str:
    return "%.2f" % float(value)


def fmt_num(value: Any) -> str:
    number = float(value)
    if number.is_integer():
        return str(int(number))
    return ("%.2f" % number).rstrip("0").rstrip(".")


def plural(count: int, word: str) -> str:
    return "%d %s" % (count, word) if count == 1 else "%d %ss" % (count, word)


# --------------------------------------------------------------------------
# Validation helpers - one wording per field, always exit code 2
# --------------------------------------------------------------------------


def parse_float(raw: Any, field: str) -> float:
    text = str(raw).strip() if raw is not None else ""
    if not text:
        raise UsageError("%s is required" % field)
    try:
        value = float(text)
    except ValueError:
        raise UsageError("%s must be a number, got %r" % (field, text))
    if value != value or value in (float("inf"), float("-inf")):
        raise UsageError("%s must be a finite number" % field)
    return value


def parse_int(raw: Any, field: str) -> int:
    text = str(raw).strip() if raw is not None else ""
    if not text:
        raise UsageError("%s is required" % field)
    try:
        return int(text)
    except ValueError:
        raise UsageError("%s must be a whole number, got %r" % (field, text))


def parse_iso_date(raw: Any, field: str = "date", default_today: bool = False) -> str:
    text = str(raw).strip() if raw is not None else ""
    if not text:
        if default_today:
            return date.today().isoformat()
        raise UsageError("%s is required (YYYY-MM-DD)" % field)
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        raise UsageError("%s must be an ISO date (YYYY-MM-DD), got %r" % (field, text))


def check_fiber_weight(raw: Any) -> float:
    value = parse_float(raw, "fiber weight")
    if not MIN_FIBER_G <= value <= MAX_FIBER_G:
        raise UsageError("fiber weight must be between 0.1 and 50000 g")
    return value


def check_positive(raw: Any, field: str) -> float:
    value = parse_float(raw, field)
    if value <= 0:
        raise UsageError("%s must be greater than 0" % field)
    return value


def normalize_code(raw: Any) -> str:
    text = str(raw).strip().upper() if raw is not None else ""
    if not re.fullmatch(r"[A-Z]{2,8}", text):
        raise UsageError(
            "code must be 2-8 letters A-Z, got %r - for example MYRO" % str(raw)
        )
    return text


def parse_wof_range(raw: Any) -> Tuple[float, float]:
    text = str(raw).strip() if raw is not None else ""
    if not text:
        raise UsageError("%WOF range is required - for example 5:15")
    for separator in (":", "..", "-"):
        if separator in text:
            low_text, _, high_text = text.partition(separator)
            return parse_float(low_text, "%WOF low"), parse_float(high_text, "%WOF high")
    value = parse_float(text, "%WOF")
    return value, value


def validate_wof(low: float, default: float, high: float) -> None:
    if low <= 0:
        raise UsageError("%WOF low must be greater than 0")
    if high > 100:
        raise UsageError("%WOF high must be 100 or less")
    if low > high:
        raise UsageError("%WOF low must be <= high")
    if not low <= default <= high:
        raise UsageError("%WOF default must be between low and high")


def check_note(raw: Any) -> str:
    note = str(raw).strip() if raw is not None else ""
    if len(note) > 200:
        raise UsageError("note must be 200 characters or fewer, got %d" % len(note))
    return note


def check_part(raw: Any) -> str:
    part = str(raw).strip().lower() if raw is not None else ""
    if part not in PARTS:
        raise UsageError("part must be one of %s, got %r" % (", ".join(PARTS), str(raw)))
    return part


def slugify(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
    if not slug:
        raise UsageError(
            "species name must contain at least one letter or digit, got %r" % text
        )
    return slug


def confirm(question: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        raise UsageError("refusing to delete without confirmation - add --yes to confirm")
    print("%s [y/N] " % question, end="", file=sys.stderr, flush=True)
    return sys.stdin.readline().strip().lower() in ("y", "yes")


# --------------------------------------------------------------------------
# Small lookups
# --------------------------------------------------------------------------


def find_mordant(doc: Dict[str, Any], lookup: Any) -> Dict[str, Any]:
    key = str(lookup).strip() if lookup is not None else ""
    if not key:
        raise UsageError("no mordant given - pass --mordant CODE, for example ALUM")
    rows = doc["mordants"]
    for row in rows:
        if str(row.get("code", "")).lower() == key.lower():
            return row
    for row in rows:
        if str(row.get("name", "")).lower() == key.lower():
            return row
    if not rows:
        raise UsageError(
            "No mordant %s. The table is empty - run `dyepot mordants reset` for the "
            "five standards." % key
        )
    raise UsageError(
        "No mordant %s. Known codes: %s"
        % (key, ", ".join(str(row.get("code", "")) for row in rows))
    )


def mordant_label(code: Optional[str]) -> str:
    return code or "-"


def get_dyebath(doc: Dict[str, Any], ident: int) -> Dict[str, Any]:
    for entry in doc["dyebaths"]:
        if int(entry.get("id", 0)) == ident:
            return entry
    raise UsageError(
        "No dyebath #%d. Latest ids: %s."
        % (ident, id_hint([int(e.get("id", 0)) for e in doc["dyebaths"]]))
    )


def get_harvest(doc: Dict[str, Any], ident: int) -> Dict[str, Any]:
    for entry in doc["harvests"]:
        if int(entry.get("id", 0)) == ident:
            return entry
    raise UsageError(
        "No harvest #%d. Latest ids: %s."
        % (ident, id_hint([int(e.get("id", 0)) for e in doc["harvests"]]))
    )


def get_species(doc: Dict[str, Any], lookup: Any) -> Dict[str, Any]:
    key = str(lookup).strip().lower() if lookup is not None else ""
    for entry in doc["species"]:
        if key in (str(entry.get("id", "")), str(entry.get("common_name", "")).lower()):
            return entry
    known = sorted(str(entry.get("id", "")) for entry in doc["species"])
    if not known:
        raise UsageError(
            "No species %s. Nothing recorded yet - run `dyepot harvests species add "
            "Madder` first." % key
        )
    raise UsageError("No species %s. Known: %s" % (key, ", ".join(known)))


def id_hint(ids: Sequence[int]) -> str:
    known = sorted(set(ids))
    if not known:
        return "none logged yet"
    if known == list(range(known[0], known[-1] + 1)):
        return "%d-%d" % (known[0], known[-1])
    return ", ".join(str(value) for value in known[-6:])


def species_totals(
    doc: Dict[str, Any], species_id: str
) -> Tuple[float, int, Optional[str]]:
    rows = [h for h in doc["harvests"] if h.get("species_id") == species_id]
    total = sum(float(h.get("grams", 0)) for h in rows)
    last = max((str(h.get("date", "")) for h in rows), default=None)
    return total, len(rows), last


def sorted_species(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    return sorted(doc["species"], key=lambda s: str(s.get("common_name", "")).lower())


def species_display(row: Dict[str, Any]) -> str:
    name = str(row.get("common_name", ""))
    latin = row.get("latin_name")
    return "%s (%s)" % (name, latin) if latin else name


# --------------------------------------------------------------------------
# mordants
# --------------------------------------------------------------------------


def mordants_table(doc: Dict[str, Any], width: int) -> List[str]:
    headers = ["CODE", "NAME", "LOW %WOF", "DEFAULT", "HIGH %WOF", "NOTE"]
    rows = [
        [
            str(m.get("code", "")),
            str(m.get("name", "")),
            fmt_pct(m.get("wof_low", 0)),
            fmt_pct(m.get("wof_default", 0)),
            fmt_pct(m.get("wof_high", 0)),
            str(m.get("note", "")),
        ]
        for m in doc["mordants"]
    ]
    return render_table(headers, rows, width, wrap_index=5)


def cmd_mordants(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    rows = doc["mordants"]
    if getattr(args, "as_json", False):
        print_block("mordants", [], width, json_payload=rows)
        return EXIT_OK
    if not rows:
        print_block(
            "mordants",
            [
                "No mordants yet - run `dyepot mordants reset` for the five standards "
                "or `dyepot mordants add` for your own"
            ],
            width,
            hints=["dyepot mordants reset"],
        )
        return EXIT_OK
    seeded = sum(1 for row in rows if row.get("seeded"))
    body = mordants_table(doc, width)
    body.append("")
    body.append(
        "%d mordants (%d seeded, %d custom). Percent WOF = percent of dry fibre weight."
        % (len(rows), seeded, len(rows) - seeded)
    )
    print_block(
        "mordants",
        body,
        width,
        hints=[
            "dyepot mordants calc --mordant ALUM --fiber 100 --strength standard",
            "dyepot mordants show TIN",
        ],
    )
    return EXIT_OK


def cmd_mordants_show(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    row = find_mordant(doc, args.lookup)
    if getattr(args, "as_json", False):
        print_block("mordant", [], width, json_payload=row)
        return EXIT_OK
    body = ["%s  %s" % (row["code"], row["name"]), ""]
    body.extend(
        kv_block(
            [
                ("%WOF", "%s - %s %%WOF" % (fmt_pct(row["wof_low"]), fmt_pct(row["wof_high"]))),
                ("default", "%s %%WOF (standard strength)" % fmt_pct(row["wof_default"])),
                ("source", "seeded" if row.get("seeded") else "custom"),
                ("updated", str(row.get("updated_at", ""))),
            ]
        )
    )
    body.append("")
    body.extend(
        textwrap.wrap(
            str(row.get("note", "")) or "-",
            max(24, width - 2),
            initial_indent="  ",
            subsequent_indent="  ",
        )
    )
    print_block(
        "mordant %s" % row["code"],
        body,
        width,
        hints=[
            "dyepot mordants calc --mordant %s --fiber 100" % row["code"],
            "dyepot mordants edit %s --wof %s:%s"
            % (row["code"], fmt_pct(row["wof_low"]), fmt_pct(row["wof_high"])),
        ],
    )
    return EXIT_OK


def cmd_mordants_calc(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    row = find_mordant(doc, args.mordant)
    fiber = check_fiber_weight(args.fiber)
    if args.pct is not None:
        pct = parse_float(args.pct, "pct")
        if not 0 <= pct <= 100:
            raise UsageError("pct must be between 0 and 100")
        descriptor = "%s, --pct override" % row["name"].lower()
    else:
        pct = {
            "light": float(row["wof_low"]),
            "standard": float(row["wof_default"]),
            "heavy": float(row["wof_high"]),
        }[args.strength]
        descriptor = "%s, %s" % (row["name"].lower(), args.strength)
    grams = fiber * pct / 100.0
    result = "%s g fiber x %s %% WOF (%s) = %s g %s" % (
        fmt_pct(fiber),
        fmt_pct(pct),
        descriptor,
        fmt_g(grams),
        row["name"].lower(),
    )
    if getattr(args, "as_json", False):
        print_block(
            "mordants calc",
            [],
            width,
            json_payload={
                "mordant": row["code"],
                "fiber_weight_g": fiber,
                "pct_wof": pct,
                "source": descriptor,
                "range_low": row["wof_low"],
                "range_high": row["wof_high"],
                "grams": round(grams, 2),
            },
        )
        return EXIT_OK
    body = kv_block(
        [
            ("fibre weight", "%s g" % fmt_pct(fiber)),
            ("%WOF used", "%s %% (%s)" % (fmt_pct(pct), descriptor)),
            (
                "source range",
                "%s - %s %%WOF (%s, default %s)"
                % (
                    fmt_pct(row["wof_low"]),
                    fmt_pct(row["wof_high"]),
                    row["code"],
                    fmt_pct(row["wof_default"]),
                ),
            ),
            ("grams", "%s g %s" % (fmt_g(grams), row["name"].lower())),
        ]
    )
    body.append("")
    body.append(result)
    print_block(
        "mordants calc",
        body,
        width,
        hints=[
            "dyepot mordants calc --mordant %s --fiber %s --strength heavy"
            % (row["code"], fmt_num(fiber)),
            "dyepot dyebaths add --dye madder --mordant %s --fiber %s --exhaustion 62"
            % (row["code"], fmt_num(fiber)),
        ],
    )
    return EXIT_OK


def cmd_mordants_add(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    code = normalize_code(args.code)
    if any(str(row.get("code", "")).upper() == code for row in doc["mordants"]):
        raise UsageError("Mordant %s already exists - use `dyepot mordants edit %s`" % (code, code))
    name = str(args.name).strip() if args.name else code.title()
    low, high = parse_wof_range(args.wof)
    default = round((low + high) / 2.0, 1) if args.default is None else parse_float(
        args.default, "default %WOF"
    )
    validate_wof(low, default, high)
    doc["mordants"].append(
        {
            "code": code,
            "name": name,
            "wof_low": low,
            "wof_default": default,
            "wof_high": high,
            "note": check_note(args.note),
            "seeded": False,
            "updated_at": date.today().isoformat(),
        }
    )
    save_journal(doc)
    body = [
        "Added %s %s %s-%s %%WOF (default %s)."
        % (code, name, fmt_pct(low), fmt_pct(high), fmt_pct(default)),
        "",
    ]
    body.extend(mordants_table(doc, width))
    print_block(
        "mordants",
        body,
        width,
        hints=["dyepot mordants calc --mordant %s --fiber 100" % code],
    )
    return EXIT_OK


def describe_mordant_changes(before: Sequence[Any], after: Sequence[Any]) -> List[str]:
    changes: List[str] = []
    if before[2:5] != after[2:5]:
        changes.append(
            "%s-%s -> %s-%s %%WOF"
            % (
                fmt_pct(before[2]),
                fmt_pct(before[4]),
                fmt_pct(after[2]),
                fmt_pct(after[4]),
            )
        )
    if before[3] != after[3]:
        changes.append("default %s -> %s %%WOF" % (fmt_pct(before[3]), fmt_pct(after[3])))
    if before[0] != after[0]:
        changes.append("code %s -> %s" % (before[0], after[0]))
    if before[1] != after[1]:
        changes.append('name "%s" -> "%s"' % (before[1], after[1]))
    if before[5] != after[5]:
        changes.append("note updated")
    return changes


def cmd_mordants_edit(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    row = find_mordant(doc, args.lookup)
    before = (
        row["code"],
        row["name"],
        float(row["wof_low"]),
        float(row["wof_default"]),
        float(row["wof_high"]),
        row.get("note", ""),
    )
    if args.code:
        new_code = normalize_code(args.code)
        if new_code != row["code"] and any(
            str(other.get("code", "")).upper() == new_code for other in doc["mordants"]
        ):
            raise UsageError("Mordant %s already exists" % new_code)
        row["code"] = new_code
    if args.name:
        row["name"] = str(args.name).strip()
    if args.wof:
        row["wof_low"], row["wof_high"] = parse_wof_range(args.wof)
    if args.default is not None:
        row["wof_default"] = parse_float(args.default, "default %WOF")
    validate_wof(float(row["wof_low"]), float(row["wof_default"]), float(row["wof_high"]))
    if args.note is not None:
        row["note"] = check_note(args.note)
    after = (
        row["code"],
        row["name"],
        float(row["wof_low"]),
        float(row["wof_default"]),
        float(row["wof_high"]),
        row.get("note", ""),
    )
    changes = describe_mordant_changes(before, after)
    if not changes:
        print_block(
            "mordant %s" % row["code"],
            [
                "No changes - %s is already %s-%s %%WOF."
                % (row["code"], fmt_pct(row["wof_low"]), fmt_pct(row["wof_high"]))
            ],
            width,
        )
        return EXIT_OK
    row["updated_at"] = date.today().isoformat()
    save_journal(doc)
    body = ["Updated %s: %s" % (before[0], ", ".join(changes)), ""]
    body.extend(mordants_table(doc, width))
    print_block("mordants", body, width)
    return EXIT_OK


def cmd_mordants_delete(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    row = find_mordant(doc, args.lookup)
    if row.get("seeded"):
        raise UsageError(
            "%s is seeded - edit it or run `dyepot mordants reset`" % row["code"]
        )
    in_use = sum(1 for bath in doc["dyebaths"] if bath.get("mordant_code") == row["code"])
    question = "Delete %s (%s)" % (row["code"], row["name"])
    if in_use:
        question += " used by %s" % plural(in_use, "dyebath")
    if not confirm(question, args.yes):
        print("Cancelled - nothing was deleted.")
        return EXIT_OK
    doc["mordants"] = [other for other in doc["mordants"] if other.get("code") != row["code"]]
    for bath in doc["dyebaths"]:
        if bath.get("mordant_code") == row["code"]:
            bath["mordant_code"] = None
    save_journal(doc)
    line = "Deleted %s (%s)." % (row["code"], row["name"])
    if in_use:
        line += " %s now show no mordant." % plural(in_use, "dyebath")
    print_block("mordants", [line], width)
    return EXIT_OK


def cmd_mordants_reset(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    shipped = seed_mordants(date.today().isoformat())
    custom = [row for row in doc["mordants"] if not row.get("seeded")]
    doc["mordants"] = shipped + custom
    save_journal(doc)
    body = [
        "Restored %d seeded mordants (%s); %s kept."
        % (
            len(shipped),
            ", ".join(row["code"] for row in shipped),
            plural(len(custom), "custom row"),
        ),
        "",
    ]
    body.extend(mordants_table(doc, width))
    print_block("mordants reset", body, width)
    return EXIT_OK


# --------------------------------------------------------------------------
# dyebaths
# --------------------------------------------------------------------------


def sorted_dyebaths(doc: Dict[str, Any]) -> List[Dict[str, Any]]:
    return sorted(
        doc["dyebaths"],
        key=lambda b: (str(b.get("date", "")), int(b.get("id", 0))),
        reverse=True,
    )


def dyebath_filter_description(args: argparse.Namespace) -> str:
    parts: List[str] = []
    if getattr(args, "dye", None):
        parts.append("dye~%s" % args.dye)
    if getattr(args, "since", None) or getattr(args, "until", None):
        parts.append("%s..%s" % (args.since or "", args.until or ""))
    return ", ".join(parts)


def dyebath_table(entries: Sequence[Dict[str, Any]], width: int) -> List[str]:
    headers = ["ID", "DATE", "DYE", "MORDANT", "FIBER g", "EXHAUSTION"]
    rows = [
        [
            str(entry.get("id", "")),
            str(entry.get("date", "")),
            str(entry.get("dye_material", "")),
            mordant_label(entry.get("mordant_code")),
            fmt_g(entry.get("fiber_weight_g", 0)),
            "%s %%" % fmt_pct(entry.get("exhaustion_pct", 0)),
        ]
        for entry in entries
    ]
    return render_table(headers, rows, width, wrap_index=2, right_align=(0, 4, 5))


def cmd_dyebaths(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    entries = sorted_dyebaths(doc)
    total = len(entries)
    if args.dye:
        needle = args.dye.lower()
        entries = [e for e in entries if needle in str(e.get("dye_material", "")).lower()]
    if args.since:
        since = parse_iso_date(args.since, "--since")
        entries = [e for e in entries if str(e.get("date", "")) >= since]
    if args.until:
        until = parse_iso_date(args.until, "--until")
        entries = [e for e in entries if str(e.get("date", "")) <= until]
    description = dyebath_filter_description(args)

    if getattr(args, "as_json", False):
        print_block("dyebaths", [], width, json_payload=entries)
        return EXIT_OK
    if not entries:
        if total == 0:
            print_block(
                "dyebaths",
                [
                    "No dyebaths logged yet - run `dyepot dyebaths add --dye madder "
                    "root --fiber 100 --exhaustion 62` to log your first"
                ],
                width,
                hints=["dyepot dyebaths add --dye madder root --fiber 100 --exhaustion 62"],
            )
            return EXIT_OK
        print_block(
            "dyebaths",
            [
                "No dyebaths match %s - %s logged in total. Drop the filter to see all "
                "of them." % (description, plural(total, "dyebath"))
            ],
            width,
            hints=["dyepot dyebaths"],
        )
        return EXIT_OK
    body = dyebath_table(entries, width)
    body.append("")
    if description:
        body.append("Showing %d of %d dyebaths (%s)" % (len(entries), total, description))
    else:
        body.append("Showing %d of %d dyebaths" % (len(entries), total))
    print_block(
        "dyebaths",
        body,
        width,
        hints=[
            "dyepot dyebaths show %s" % entries[0].get("id", 1),
            "dyepot dyebaths --dye madder --since 2025-01-01",
        ],
    )
    return EXIT_OK


def cmd_dyebaths_add(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    dye = str(args.dye).strip() if args.dye else ""
    if not dye:
        raise UsageError("dye material is required - pass --dye, for example 'madder root'")
    fiber = check_positive(args.fiber, "fiber weight")
    exhaustion = parse_float(args.exhaustion, "exhaustion")
    if not 0 <= exhaustion <= 100:
        raise UsageError("exhaustion must be between 0 and 100")
    mordant_code: Optional[str] = None
    if args.mordant:
        mordant_code = str(find_mordant(doc, args.mordant)["code"])
    dyestuff: Optional[float] = None
    if args.dyestuff is not None:
        dyestuff = check_positive(args.dyestuff, "dyestuff weight")
    temp: Optional[int] = None
    if args.temp is not None:
        temp = parse_int(args.temp, "temperature")
        if not 0 <= temp <= 130:
            raise UsageError("temperature must be between 0 and 130 C")
    minutes: Optional[int] = None
    if args.minutes is not None:
        minutes = parse_int(args.minutes, "minutes")
        if minutes <= 0:
            raise UsageError("minutes must be greater than 0")
    entry = {
        "id": int(doc["next_dyebath_id"]),
        "date": parse_iso_date(args.date, "date", default_today=True),
        "dye_material": dye,
        "mordant_code": mordant_code,
        "fiber_type": (str(args.fiber_type).strip() or None) if args.fiber_type else None,
        "fiber_weight_g": fiber,
        "dyestuff_weight_g": dyestuff,
        "exhaustion_pct": exhaustion,
        "temp_c": temp,
        "duration_min": minutes,
        "notes": str(args.notes).strip() if args.notes else "",
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    doc["dyebaths"].append(entry)
    doc["next_dyebath_id"] = entry["id"] + 1
    save_journal(doc)
    print_block(
        "dyebaths",
        [
            "Logged dyebath #%d - %s, %s, %s %% exhausted"
            % (entry["id"], dye, mordant_code or "-", fmt_num(exhaustion))
        ],
        width,
        hints=["dyepot dyebaths show %d" % entry["id"], "dyepot dyebaths"],
    )
    return EXIT_OK


def cmd_dyebaths_show(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    entry = get_dyebath(doc, args.dyebath_id)
    if getattr(args, "as_json", False):
        print_block("dyebath", [], width, json_payload=entry)
        return EXIT_OK
    mordant = entry.get("mordant_code") or "-"
    if entry.get("mordant_code"):
        row = next(
            (m for m in doc["mordants"] if m.get("code") == entry["mordant_code"]), None
        )
        if row:
            mordant = "%s (%s)" % (row["code"], row["name"])
    fibers = "%s g" % fmt_g(entry.get("fiber_weight_g", 0))
    if entry.get("fiber_type"):
        fibers += " %s" % entry["fiber_type"]
    pairs = [
        ("date", str(entry.get("date", ""))),
        ("dye", str(entry.get("dye_material", ""))),
        ("mordant", mordant),
        ("fiber", fibers),
        (
            "dyestuff",
            "%s g" % fmt_g(entry["dyestuff_weight_g"])
            if entry.get("dyestuff_weight_g") is not None
            else "-",
        ),
        ("exhaustion", "%s %%" % fmt_pct(entry.get("exhaustion_pct", 0))),
        ("temp", "%s C" % entry["temp_c"] if entry.get("temp_c") is not None else "-"),
        (
            "duration",
            "%s min" % entry["duration_min"] if entry.get("duration_min") is not None else "-",
        ),
        ("notes", str(entry.get("notes", "")) or "-"),
        ("logged", str(entry.get("created_at", ""))),
    ]
    body = ["Dyebath #%d" % entry["id"], ""]
    body.extend(kv_block(pairs))
    print_block(
        "dyebath #%d" % entry["id"],
        body,
        width,
        hints=[
            "dyepot dyebaths edit %d --exhaustion 71" % entry["id"],
            "dyepot dyebaths delete %d" % entry["id"],
        ],
    )
    return EXIT_OK


def cmd_dyebaths_edit(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    entry = get_dyebath(doc, args.dyebath_id)
    before = dict(entry)
    if args.date:
        entry["date"] = parse_iso_date(args.date, "date")
    if args.dye:
        text = str(args.dye).strip()
        if not text:
            raise UsageError("dye material must not be empty")
        entry["dye_material"] = text
    if args.fiber is not None:
        entry["fiber_weight_g"] = check_positive(args.fiber, "fiber weight")
    if args.dyestuff is not None:
        entry["dyestuff_weight_g"] = check_positive(args.dyestuff, "dyestuff weight")
    if args.exhaustion is not None:
        exhaustion = parse_float(args.exhaustion, "exhaustion")
        if not 0 <= exhaustion <= 100:
            raise UsageError("exhaustion must be between 0 and 100")
        entry["exhaustion_pct"] = exhaustion
    if args.mordant:
        entry["mordant_code"] = str(find_mordant(doc, args.mordant)["code"])
    if args.fiber_type is not None:
        entry["fiber_type"] = str(args.fiber_type).strip() or None
    if args.temp is not None:
        temp = parse_int(args.temp, "temperature")
        if not 0 <= temp <= 130:
            raise UsageError("temperature must be between 0 and 130 C")
        entry["temp_c"] = temp
    if args.minutes is not None:
        minutes = parse_int(args.minutes, "minutes")
        if minutes <= 0:
            raise UsageError("minutes must be greater than 0")
        entry["duration_min"] = minutes
    if args.notes is not None:
        entry["notes"] = str(args.notes).strip()

    changes = [
        "%s %r -> %r" % (key, before.get(key), entry[key])
        for key in entry
        if entry[key] != before.get(key)
    ]
    if not changes:
        print_block(
            "dyebath #%d" % entry["id"],
            ["No changes - dyebath #%d is already as described." % entry["id"]],
            width,
        )
        return EXIT_OK
    save_journal(doc)
    body = ["Updated dyebath #%d: %s" % (entry["id"], ", ".join(changes)), ""]
    body.extend(dyebath_table([entry], width))
    print_block("dyebaths", body, width)
    return EXIT_OK


def cmd_dyebaths_delete(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    entry = get_dyebath(doc, args.dyebath_id)
    question = "Delete dyebath #%d (%s, %s %% exhausted)" % (
        entry["id"],
        entry.get("dye_material", ""),
        fmt_pct(entry.get("exhaustion_pct", 0)),
    )
    if not confirm(question, args.yes):
        print("Cancelled - nothing was deleted.")
        return EXIT_OK
    doc["dyebaths"] = [
        bath for bath in doc["dyebaths"] if int(bath.get("id", 0)) != entry["id"]
    ]
    save_journal(doc)
    remaining = id_hint([int(bath.get("id", 0)) for bath in doc["dyebaths"]])
    print_block(
        "dyebaths",
        ["Deleted dyebath #%d - remaining ids are unchanged (%s)." % (entry["id"], remaining)],
        width,
    )
    return EXIT_OK


# --------------------------------------------------------------------------
# harvests
# --------------------------------------------------------------------------


def cmd_harvests(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    species = sorted_species(doc)
    if getattr(args, "as_json", False):
        payload = []
        for row in species:
            total, count, last = species_totals(doc, str(row.get("id", "")))
            payload.append(
                {
                    "id": row.get("id"),
                    "common_name": row.get("common_name"),
                    "latin_name": row.get("latin_name"),
                    "total_grams": round(total, 2),
                    "harvest_count": count,
                    "last_harvest_date": last,
                }
            )
        print_block("harvests", [], width, json_payload=payload)
        return EXIT_OK
    if not species:
        print_block(
            "harvests",
            ["No species yet - add the plant, then log what you picked."],
            width,
            hints=[
                "dyepot harvests species add Madder --latin 'Rubia tinctorum'",
                "dyepot harvests add --species madder --part root --grams 250",
            ],
        )
        return EXIT_OK
    headers = ["SPECIES", "LATIN", "ON HAND", "HARVESTS", "LAST"]
    rows = []
    for row in species:
        total, count, last = species_totals(doc, str(row.get("id", "")))
        rows.append(
            [
                str(row.get("common_name", "")),
                str(row.get("latin_name") or "-"),
                "%s g" % fmt_g(total),
                str(count),
                last or "-",
            ]
        )
    body = render_table(headers, rows, width, wrap_index=1, right_align=(2, 3))
    body.append("")
    body.append(
        "%d species on the shelf. `dyepot harvests show <species>` lists one ledger."
        % len(species)
    )
    print_block(
        "harvests",
        body,
        width,
        hints=[
            "dyepot harvests show %s" % species[0].get("id", ""),
            "dyepot harvests add --species %s --part root --grams 250"
            % species[0].get("id", ""),
        ],
    )
    return EXIT_OK


def cmd_harvests_show(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    species = get_species(doc, args.species)
    species_id = str(species.get("id", ""))
    total, count, last = species_totals(doc, species_id)
    rows = sorted(
        [h for h in doc["harvests"] if h.get("species_id") == species_id],
        key=lambda h: (str(h.get("date", "")), int(h.get("id", 0))),
        reverse=True,
    )
    if getattr(args, "as_json", False):
        print_block(
            "harvests",
            [],
            width,
            json_payload={
                "species": species,
                "total_grams": round(total, 2),
                "harvest_count": count,
                "last_harvest_date": last,
                "harvests": rows,
            },
        )
        return EXIT_OK
    body = [
        "%s - %s g on hand across %s"
        % (species_display(species), fmt_num(total), plural(count, "harvest"))
    ]
    if species.get("notes"):
        body.append(str(species["notes"]))
    body.append("")
    if not rows:
        body.append(
            "No harvests recorded yet - run `dyepot harvests add --species %s --part "
            "root --grams 250`" % species_id
        )
        print_block("harvests %s" % species_id, body, width)
        return EXIT_OK
    headers = ["ID", "DATE", "PART", "GRAMS", "PLOT", "NOTES"]
    table_rows = [
        [
            str(h.get("id", "")),
            str(h.get("date", "")),
            str(h.get("part", "")),
            fmt_g(h.get("grams", 0)),
            str(h.get("plot") or "-"),
            str(h.get("notes", "")),
        ]
        for h in rows
    ]
    body.extend(render_table(headers, table_rows, width, wrap_index=5, right_align=(0, 3)))
    print_block(
        "harvests %s" % species_id,
        body,
        width,
        hints=["dyepot harvests add --species %s --part leaf --grams 120" % species_id],
    )
    return EXIT_OK


def cmd_harvests_add(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    species = get_species(doc, args.species)
    part = check_part(args.part)
    grams = parse_float(args.grams, "grams")
    if grams <= 0:
        raise UsageError("grams must be greater than 0")
    entry = {
        "id": int(doc["next_harvest_id"]),
        "species_id": str(species.get("id", "")),
        "date": parse_iso_date(args.date, "date", default_today=True),
        "part": part,
        "grams": grams,
        "plot": (str(args.plot).strip() or None) if args.plot else None,
        "notes": str(args.notes).strip() if args.notes else "",
        "created_at": datetime.now().isoformat(timespec="seconds"),
    }
    doc["harvests"].append(entry)
    doc["next_harvest_id"] = entry["id"] + 1
    save_journal(doc)
    total, count, _ = species_totals(doc, entry["species_id"])
    print_block(
        "harvests",
        [
            "Logged harvest #%d - %s, %s, %s g on %s"
            % (entry["id"], species["common_name"], part, fmt_g(grams), entry["date"]),
            "",
            "%s now %s g on hand across %s."
            % (species["common_name"], fmt_num(total), plural(count, "harvest")),
        ],
        width,
        hints=["dyepot harvests show %s" % entry["species_id"], "dyepot harvests"],
    )
    return EXIT_OK


def cmd_harvests_edit(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    entry = get_harvest(doc, args.harvest_id)
    before = dict(entry)
    if args.species:
        entry["species_id"] = str(get_species(doc, args.species).get("id", ""))
    if args.part:
        entry["part"] = check_part(args.part)
    if args.grams is not None:
        grams = parse_float(args.grams, "grams")
        if grams <= 0:
            raise UsageError("grams must be greater than 0")
        entry["grams"] = grams
    if args.date:
        entry["date"] = parse_iso_date(args.date, "date")
    if args.plot is not None:
        entry["plot"] = str(args.plot).strip() or None
    if args.notes is not None:
        entry["notes"] = str(args.notes).strip()
    changes = [
        "%s %r -> %r" % (key, before.get(key), entry[key])
        for key in entry
        if entry[key] != before.get(key)
    ]
    if not changes:
        print_block(
            "harvest #%d" % entry["id"],
            ["No changes - harvest #%d is already as described." % entry["id"]],
            width,
        )
        return EXIT_OK
    save_journal(doc)
    total, count, _ = species_totals(doc, entry["species_id"])
    species = next((s for s in doc["species"] if s.get("id") == entry["species_id"]), None)
    name = species["common_name"] if species else entry["species_id"]
    print_block(
        "harvests",
        [
            "Updated harvest #%d: %s" % (entry["id"], ", ".join(changes)),
            "",
            "%s now %s g on hand across %s."
            % (name, fmt_num(total), plural(count, "harvest")),
        ],
        width,
    )
    return EXIT_OK


def cmd_harvests_delete(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    entry = get_harvest(doc, args.harvest_id)
    question = "Delete harvest #%d (%s, %s g, %s)" % (
        entry["id"],
        entry.get("part", ""),
        fmt_g(entry.get("grams", 0)),
        entry.get("date", ""),
    )
    if not confirm(question, args.yes):
        print("Cancelled - nothing was deleted.")
        return EXIT_OK
    doc["harvests"] = [
        h for h in doc["harvests"] if int(h.get("id", 0)) != entry["id"]
    ]
    save_journal(doc)
    total, count, _ = species_totals(doc, str(entry.get("species_id", "")))
    print_block(
        "harvests",
        [
            "Deleted harvest #%d - %s now %s g on hand across %s."
            % (entry["id"], entry["species_id"], fmt_num(total), plural(count, "harvest"))
        ],
        width,
    )
    return EXIT_OK


def cmd_species_add(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    common_name = str(args.name).strip() if args.name else ""
    species_id = slugify(common_name)
    if any(entry.get("id") == species_id for entry in doc["species"]):
        raise UsageError("Species %s already exists" % species_id)
    doc["species"].append(
        {
            "id": species_id,
            "common_name": common_name,
            "latin_name": (str(args.latin).strip() or None) if args.latin else None,
            "notes": str(args.notes).strip() if args.notes else "",
            "created_at": date.today().isoformat(),
        }
    )
    save_journal(doc)
    print_block(
        "harvests species",
        [
            "Added species %s - %s." % (species_id, species_display(doc["species"][-1])),
            "",
            "Next: `dyepot harvests add --species %s --part root --grams 250`" % species_id,
        ],
        width,
    )
    return EXIT_OK


def cmd_species_edit(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    species = get_species(doc, args.species)
    before = dict(species)
    if args.name:
        species["common_name"] = str(args.name).strip()
    if args.latin is not None:
        species["latin_name"] = str(args.latin).strip() or None
    if args.notes is not None:
        species["notes"] = str(args.notes).strip()
    changes = [
        "%s %r -> %r" % (key, before.get(key), species[key])
        for key in species
        if species[key] != before.get(key)
    ]
    if not changes:
        print_block(
            "species %s" % species["id"],
            ["No changes - %s is already as described." % species["id"]],
            width,
        )
        return EXIT_OK
    save_journal(doc)
    print_block(
        "species %s" % species["id"],
        ["Updated species %s: %s" % (species["id"], ", ".join(changes))],
        width,
    )
    return EXIT_OK


def cmd_species_delete(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    species = get_species(doc, args.species)
    species_id = str(species.get("id", ""))
    _, count, _ = species_totals(doc, species_id)
    if count:
        raise UsageError(
            "Cannot delete %s: %s still reference it" % (species_id, plural(count, "harvest"))
        )
    if not confirm(
        "Delete species %s (%s)" % (species_id, species["common_name"]), args.yes
    ):
        print("Cancelled - nothing was deleted.")
        return EXIT_OK
    doc["species"] = [s for s in doc["species"] if s.get("id") != species_id]
    save_journal(doc)
    print_block(
        "harvests species",
        ["Deleted species %s (%s)." % (species_id, species["common_name"])],
        width,
    )
    return EXIT_OK


# --------------------------------------------------------------------------
# auth
# --------------------------------------------------------------------------


def cmd_auth_status(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    profile = doc["profile"]
    state = "set" if profile.get("passphrase_hash") else "not set"
    try:
        file_mode = oct(os.stat(journal_path()).st_mode & 0o777)[2:]
        dir_mode = oct(os.stat(data_home()).st_mode & 0o777)[2:]
    except OSError:
        file_mode = dir_mode = "unknown"
    body = [
        "%s - passphrase: %s - %s" % (profile["display_name"], state, display_path()),
        "",
    ]
    body.extend(
        kv_block(
            [
                ("display name", str(profile["display_name"])),
                ("passphrase", state),
                ("journal", display_path()),
                ("file mode", file_mode),
                ("dir mode", dir_mode),
                ("mordants", str(len(doc["mordants"]))),
                ("dyebaths", str(len(doc["dyebaths"]))),
                ("species", str(len(doc["species"]))),
                ("harvests", str(len(doc["harvests"]))),
            ]
        )
    )
    print_block(
        "auth status",
        body,
        width,
        hints=["dyepot auth set", "dyepot mordants", "dyepot harvests"],
    )
    return EXIT_OK


def cmd_auth_set(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    profile = doc["profile"]
    if profile.get("passphrase_hash"):
        raise UsageError("A passphrase is already set - use `dyepot auth change`")
    passphrase = args.passphrase or ask_new_passphrase()
    if not passphrase:
        raise UsageError("passphrase must not be empty - nothing was set")
    salt = secrets.token_bytes(SALT_BYTES).hex()
    profile["passphrase_salt"] = salt
    profile["passphrase_hash"] = hash_passphrase(passphrase, salt, PBKDF2_ITERATIONS)
    profile["pbkdf2_iterations"] = PBKDF2_ITERATIONS
    save_journal(doc)
    print_block(
        "auth set",
        [
            "Passphrase set. It is asked once before any command that reads the journal.",
            "Three wrong attempts exit with code 3 and leave the journal untouched.",
        ],
        width,
    )
    return EXIT_OK


def cmd_auth_change(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    profile = doc["profile"]
    if not profile.get("passphrase_hash"):
        raise UsageError("No passphrase is set - use `dyepot auth set`")
    unlock(doc, "Current passphrase: ")
    passphrase = args.passphrase or ask_new_passphrase()
    if not passphrase:
        raise UsageError("passphrase must not be empty - nothing was changed")
    salt = secrets.token_bytes(SALT_BYTES).hex()
    profile["passphrase_salt"] = salt
    profile["passphrase_hash"] = hash_passphrase(passphrase, salt, PBKDF2_ITERATIONS)
    profile["pbkdf2_iterations"] = PBKDF2_ITERATIONS
    save_journal(doc)
    print_block("auth change", ["Passphrase changed."], width)
    return EXIT_OK


def cmd_auth_clear(doc: Dict[str, Any], args: argparse.Namespace, width: int) -> int:
    profile = doc["profile"]
    if not profile.get("passphrase_hash"):
        print_block("auth clear", ["No passphrase is set - nothing to clear."], width)
        return EXIT_OK
    unlock(doc, "Current passphrase: ")
    if not confirm("Remove the passphrase from this journal", args.yes):
        print("Cancelled - the passphrase is still set.")
        return EXIT_OK
    profile["passphrase_hash"] = None
    profile["passphrase_salt"] = None
    save_journal(doc)
    print_block(
        "auth clear", ["Passphrase cleared. Later commands prompt for nothing."], width
    )
    return EXIT_OK


# --------------------------------------------------------------------------
# Argument parsing
# --------------------------------------------------------------------------

EXIT_CODES = """\
exit codes:
  0  success
  2  bad usage or invalid input - nothing was written
  3  passphrase refused after three attempts - nothing was written
  4  the journal file is unreadable, corrupt or a newer schema"""


def epilog(*examples: str) -> str:
    lines = ["examples:"]
    lines.extend("  " + example for example in examples)
    lines.append("")
    lines.append(EXIT_CODES)
    return "\n".join(lines)


def resolve_width(args: argparse.Namespace) -> int:
    try:
        width = int(getattr(args, "width", DEFAULT_WIDTH))
    except (TypeError, ValueError):
        raise UsageError("--width must be a whole number between 40 and 200")
    if not 40 <= width <= 200:
        raise UsageError("--width must be between 40 and 200")
    return width


def colour_enabled(args: argparse.Namespace) -> bool:
    if getattr(args, "plain", False) or os.environ.get("NO_COLOR"):
        return False
    if os.environ.get("TERM") == "dumb":
        return False
    return sys.stdout.isatty()


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--width",
        type=int,
        default=argparse.SUPPRESS,
        help="wrap output at this many columns (40-200, default 80)",
    )
    common.add_argument(
        "--plain",
        action="store_true",
        default=argparse.SUPPRESS,
        help="plain ASCII output; the default, accepted so scripts can be explicit",
    )
    common.add_argument(
        "--json",
        dest="as_json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="print machine-readable JSON instead of the table",
    )

    parser = DyePotArgumentParser(
        prog="dyepot",
        description=(
            "DyePot - mordant ratios, dyebath exhaustion and harvest stock in one "
            "local journal. Runs offline; the journal lives at $DYEPOT_HOME/dyepot.json "
            "(default ~/.dyepot/dyepot.json)."
        ),
        epilog=epilog(
            "dyepot mordants",
            "dyepot mordants calc --mordant ALUM --fiber 100 --strength heavy",
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        parents=[common],
    )
    parser.set_defaults(width=DEFAULT_WIDTH, plain=False, as_json=False)
    parser.add_argument(
        "--version", action="store_true", help="print the version and exit"
    )

    subs = parser.add_subparsers(dest="command", metavar="{mordants,dyebaths,harvests,auth}")

    def add(
        container: argparse._SubParsersAction,
        name: str,
        summary: str,
        examples: Sequence[str],
        handler: Any,
    ) -> argparse.ArgumentParser:
        child = container.add_parser(
            name,
            parents=[common],
            help=summary,
            description=summary,
            epilog=epilog(*examples),
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        child.set_defaults(handler=handler)
        return child

    # -- mordants ---------------------------------------------------------
    mordants = add(
        subs,
        "mordants",
        "mordant percent-WOF reference and the grams calculator",
        [
            "dyepot mordants",
            "dyepot mordants calc --mordant ALUM --fiber 100 --strength heavy",
        ],
        cmd_mordants,
    )
    msub = mordants.add_subparsers(
        dest="mordants_command", metavar="{show,calc,add,edit,delete,reset}"
    )
    m_show = add(
        msub,
        "show",
        "print one mordant row, looked up by code or name",
        ["dyepot mordants show tin", "dyepot mordants show ALUM"],
        cmd_mordants_show,
    )
    m_show.add_argument("lookup", metavar="CODE", help="mordant code or name")

    m_calc = add(
        msub,
        "calc",
        "turn fibre weight plus light/standard/heavy into grams of mordant",
        [
            "dyepot mordants calc --mordant alum --fiber 100",
            "dyepot mordants calc --mordant tannin --fiber 250 --pct 8",
        ],
        cmd_mordants_calc,
    )
    m_calc.add_argument("--mordant", required=True, metavar="CODE", help="mordant code or name")
    m_calc.add_argument(
        "--fiber", required=True, metavar="GRAMS", help="dry fibre weight in grams (0.1-50000)"
    )
    m_calc.add_argument(
        "--strength",
        choices=STRENGTHS,
        default="standard",
        help="which end of the stored range to use (default standard)",
    )
    m_calc.add_argument(
        "--pct", metavar="PCT", help="explicit percent WOF from another source, 0-100"
    )

    m_add = add(
        msub,
        "add",
        "add a custom mordant row",
        [
            "dyepot mordants add --code MYRO --name Myrobalan --wof 5:15 --default 10",
            "dyepot mordants add --code COCH --name Cochineal --wof 2:6",
        ],
        cmd_mordants_add,
    )
    m_add.add_argument("--code", required=True, metavar="CODE", help="2-8 letters, for example MYRO")
    m_add.add_argument("--name", metavar="NAME", help="display name, for example Myrobalan")
    m_add.add_argument("--wof", required=True, metavar="LOW:HIGH", help="range, for example 5:15")
    m_add.add_argument("--default", metavar="PCT", help="default percent WOF (midpoint if omitted)")
    m_add.add_argument("--note", metavar="TEXT", help="one-line fibre guidance, at most 200 chars")

    m_edit = add(
        msub,
        "edit",
        "change any row, seeded rows included",
        [
            "dyepot mordants edit ALUM --wof 1:6",
            "dyepot mordants edit MYRO --default 12 --note 'Top end for silk'",
        ],
        cmd_mordants_edit,
    )
    m_edit.add_argument("lookup", metavar="CODE", help="mordant code or name")
    m_edit.add_argument("--code", metavar="CODE", help="new code")
    m_edit.add_argument("--name", metavar="NAME", help="new display name")
    m_edit.add_argument("--wof", metavar="LOW:HIGH", help="new range, for example 1:6")
    m_edit.add_argument("--default", metavar="PCT", help="new default percent WOF")
    m_edit.add_argument("--note", metavar="TEXT", help="new note")

    m_delete = add(
        msub,
        "delete",
        "delete a custom row; seeded rows are protected",
        ["dyepot mordants delete MYRO", "dyepot mordants delete MYRO --yes"],
        cmd_mordants_delete,
    )
    m_delete.add_argument("lookup", metavar="CODE", help="mordant code or name")
    m_delete.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    add(
        msub,
        "reset",
        "restore the five shipped rows, keeping custom rows",
        ["dyepot mordants reset", "dyepot mordants reset && dyepot mordants"],
        cmd_mordants_reset,
    )

    # -- dyebaths ---------------------------------------------------------
    dyebaths = add(
        subs,
        "dyebaths",
        "dyebath exhaustion log",
        [
            "dyepot dyebaths",
            "dyepot dyebaths --dye madder --since 2025-01-01 --until 2025-12-31",
        ],
        cmd_dyebaths,
    )
    dyebaths.add_argument("--dye", metavar="TEXT", help="only entries whose dye matches this text")
    dyebaths.add_argument("--since", metavar="DATE", help="only entries on or after this ISO date")
    dyebaths.add_argument("--until", metavar="DATE", help="only entries on or before this ISO date")

    dsub = dyebaths.add_subparsers(dest="dyebaths_command", metavar="{add,show,edit,delete}")
    d_add = add(
        dsub,
        "add",
        "log a dyebath and the exhaustion you read",
        [
            "dyepot dyebaths add --dye 'madder root' --mordant ALUM --fiber 100 --exhaustion 62",
            "dyepot dyebaths add --dye walnut --fiber 200 --exhaustion 40 --date 2025-09-14",
        ],
        cmd_dyebaths_add,
    )
    d_add.add_argument("--dye", required=True, metavar="TEXT", help="dye material, for example 'madder root'")
    d_add.add_argument("--fiber", required=True, metavar="GRAMS", help="dry fibre weight in grams")
    d_add.add_argument("--exhaustion", required=True, metavar="PCT", help="exhaustion read, 0-100")
    d_add.add_argument("--date", metavar="DATE", help="ISO date, defaults to today")
    d_add.add_argument("--mordant", metavar="CODE", help="mordant code from the table (optional)")
    d_add.add_argument("--dyestuff", metavar="GRAMS", help="dyestuff weight in grams (optional)")
    d_add.add_argument("--fiber-type", metavar="TEXT", help="for example wool, silk, cotton")
    d_add.add_argument("--temp", metavar="CELSIUS", help="bath temperature in degrees C")
    d_add.add_argument("--minutes", metavar="MIN", help="minutes in the bath")
    d_add.add_argument("--notes", metavar="TEXT", help="free-text note")

    d_show = add(
        dsub,
        "show",
        "print one dyebath",
        ["dyepot dyebaths show 3", "dyepot dyebaths show 3 --json"],
        cmd_dyebaths_show,
    )
    d_show.add_argument("dyebath_id", type=int, metavar="ID", help="dyebath id")

    d_edit = add(
        dsub,
        "edit",
        "change fields of one dyebath; ids never renumber",
        [
            "dyepot dyebaths edit 3 --exhaustion 71",
            "dyepot dyebaths edit 3 --notes 'Rinsed twice, slight crock'",
        ],
        cmd_dyebaths_edit,
    )
    d_edit.add_argument("dyebath_id", type=int, metavar="ID", help="dyebath id")
    d_edit.add_argument("--date", metavar="DATE", help="new ISO date")
    d_edit.add_argument("--dye", metavar="TEXT", help="new dye material")
    d_edit.add_argument("--fiber", metavar="GRAMS", help="new fibre weight in grams")
    d_edit.add_argument("--mordant", metavar="CODE", help="new mordant code")
    d_edit.add_argument("--dyestuff", metavar="GRAMS", help="new dyestuff weight in grams")
    d_edit.add_argument("--fiber-type", metavar="TEXT", help="new fibre type")
    d_edit.add_argument("--exhaustion", metavar="PCT", help="new exhaustion, 0-100")
    d_edit.add_argument("--temp", metavar="CELSIUS", help="new bath temperature")
    d_edit.add_argument("--minutes", metavar="MIN", help="new duration in minutes")
    d_edit.add_argument("--notes", metavar="TEXT", help="new note")

    d_delete = add(
        dsub,
        "delete",
        "delete one dyebath after a confirmation",
        ["dyepot dyebaths delete 3", "dyepot dyebaths delete 3 --yes"],
        cmd_dyebaths_delete,
    )
    d_delete.add_argument("dyebath_id", type=int, metavar="ID", help="dyebath id")
    d_delete.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    # -- harvests ---------------------------------------------------------
    harvests = add(
        subs,
        "harvests",
        "plant harvest inventory by species",
        [
            "dyepot harvests",
            "dyepot harvests add --species madder --part root --grams 250",
        ],
        cmd_harvests,
    )
    hsub = harvests.add_subparsers(
        dest="harvests_command", metavar="{show,add,edit,delete,species}"
    )
    h_show = add(
        hsub,
        "show",
        "one species ledger, newest harvest first",
        ["dyepot harvests show madder", "dyepot harvests show madder --json"],
        cmd_harvests_show,
    )
    h_show.add_argument("species", metavar="SPECIES", help="species id or common name")

    h_add = add(
        hsub,
        "add",
        "record a harvest against a species",
        [
            "dyepot harvests add --species madder --part root --grams 250 --plot 'bed 3'",
            "dyepot harvests add --species woad --part leaf --grams 80 --date 2025-07-02",
        ],
        cmd_harvests_add,
    )
    h_add.add_argument("--species", required=True, metavar="SPECIES", help="species id or common name")
    h_add.add_argument(
        "--part", required=True, metavar="PART", help="one of " + ", ".join(PARTS)
    )
    h_add.add_argument("--grams", required=True, metavar="GRAMS", help="fresh weight in grams")
    h_add.add_argument("--date", metavar="DATE", help="ISO date, defaults to today")
    h_add.add_argument("--plot", metavar="TEXT", help="where it came from, for example 'bed 3'")
    h_add.add_argument("--notes", metavar="TEXT", help="free-text note")

    h_edit = add(
        hsub,
        "edit",
        "change one harvest; species totals recompute",
        [
            "dyepot harvests edit 4 --grams 200",
            "dyepot harvests edit 4 --part leaf --notes 'Second flush'",
        ],
        cmd_harvests_edit,
    )
    h_edit.add_argument("harvest_id", type=int, metavar="ID", help="harvest id")
    h_edit.add_argument("--species", metavar="SPECIES", help="move it to another species")
    h_edit.add_argument("--part", metavar="PART", help="one of " + ", ".join(PARTS))
    h_edit.add_argument("--grams", metavar="GRAMS", help="new weight in grams")
    h_edit.add_argument("--date", metavar="DATE", help="new ISO date")
    h_edit.add_argument("--plot", metavar="TEXT", help="new plot")
    h_edit.add_argument("--notes", metavar="TEXT", help="new note")

    h_delete = add(
        hsub,
        "delete",
        "delete one harvest after a confirmation",
        ["dyepot harvests delete 4", "dyepot harvests delete 4 --yes"],
        cmd_harvests_delete,
    )
    h_delete.add_argument("harvest_id", type=int, metavar="ID", help="harvest id")
    h_delete.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    species_p = add(
        hsub,
        "species",
        "manage the species list",
        ["dyepot harvests species add Madder --latin 'Rubia tinctorum'", "dyepot harvests species"],
        cmd_harvests,
    )
    ssub = species_p.add_subparsers(dest="species_command", metavar="{add,edit,delete}")
    s_add = add(
        ssub,
        "add",
        "add a species to the inventory",
        [
            "dyepot harvests species add Madder --latin 'Rubia tinctorum'",
            "dyepot harvests species add Woad --latin 'Isatis tinctoria'",
        ],
        cmd_species_add,
    )
    s_add.add_argument("name", metavar="NAME", help="common name, for example Madder")
    s_add.add_argument("--latin", metavar="NAME", help="latin name")
    s_add.add_argument("--notes", metavar="TEXT", help="free-text note")

    s_edit = add(
        ssub,
        "edit",
        "change a species name, latin name or note",
        [
            "dyepot harvests species edit madder --latin 'Rubia tinctorum'",
            "dyepot harvests species edit madder --notes 'Bed 3, sown 2022'",
        ],
        cmd_species_edit,
    )
    s_edit.add_argument("species", metavar="SPECIES", help="species id or common name")
    s_edit.add_argument("--name", metavar="NAME", help="new common name")
    s_edit.add_argument("--latin", metavar="NAME", help="new latin name")
    s_edit.add_argument("--notes", metavar="TEXT", help="new note")

    s_delete = add(
        ssub,
        "delete",
        "delete a species, refused while it still has harvests",
        ["dyepot harvests species delete woad", "dyepot harvests species delete woad --yes"],
        cmd_species_delete,
    )
    s_delete.add_argument("species", metavar="SPECIES", help="species id or common name")
    s_delete.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    # -- auth -------------------------------------------------------------
    auth = add(
        subs,
        "auth",
        "local profile and the optional passphrase",
        ["dyepot auth status", "dyepot auth set"],
        cmd_auth_status,
    )
    asub = auth.add_subparsers(dest="auth_command", metavar="{status,set,change,clear}")
    add(
        asub,
        "status",
        "display name, whether a passphrase is set, and the journal path",
        [
            "dyepot auth status",
            "DYEPOT_HOME=/srv/dyepot dyepot auth status",
        ],
        cmd_auth_status,
    )
    a_set = add(
        asub,
        "set",
        "set an optional passphrase (PBKDF2-HMAC-SHA256)",
        ["dyepot auth set", "dyepot auth set --passphrase 'a long dev phrase'"],
        cmd_auth_set,
    )
    a_set.add_argument("--passphrase", metavar="TEXT", help="set it from a flag instead of the prompt")
    a_change = add(
        asub,
        "change",
        "replace the current passphrase",
        [
            "dyepot auth change",
            "printf 'old phrase\\n' | dyepot auth change --passphrase 'new phrase'",
        ],
        cmd_auth_change,
    )
    a_change.add_argument("--passphrase", metavar="TEXT", help="set it from a flag instead of the prompt")
    a_clear = add(
        asub,
        "clear",
        "remove the passphrase after confirming",
        ["dyepot auth clear", "dyepot auth clear --yes"],
        cmd_auth_clear,
    )
    a_clear.add_argument("--yes", action="store_true", help="skip the confirmation prompt")

    return parser


# --------------------------------------------------------------------------
# Entry point
# --------------------------------------------------------------------------


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = build_parser()
    try:
        args = parser.parse_args(list(argv) if argv is not None else None)
    except UsageError as exc:
        print(str(exc), file=sys.stderr)
        return EXIT_USAGE
    if getattr(args, "version", False):
        print("dyepot %s" % VERSION)
        return EXIT_OK
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return EXIT_OK
    try:
        width = resolve_width(args)
        use_colour(colour_enabled(args))
        doc, created = read_journal()
        if created:
            print(
                "Created journal at %s (display name: %s)."
                % (display_path(), doc["profile"]["display_name"]),
                file=sys.stderr,
            )
        elif getattr(args, "command", "") != "auth":
            unlock(doc)
        return handler(doc, args, width) or EXIT_OK
    except AuthError as exc:
        # unlock() already printed one "Wrong passphrase." per attempt.
        return exc.exit_code
    except DyePotError as exc:
        print(str(exc), file=sys.stderr)
        return exc.exit_code
    except BrokenPipeError:
        return EXIT_OK


if __name__ == "__main__":
    sys.exit(main())
