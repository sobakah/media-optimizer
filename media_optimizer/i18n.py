"""The program's texts in other languages, from translations/<code>.po.

Knows nothing of lyrembed, so cdport, keepbest and media-optimizer can copy
it. The catalogues are gettext's .po files, which every translation program
edits, but they are read as they are: there is nothing to compile, and the
page gets the same texts (page_catalogue, static/i18n.js). Adding a language
is adding its file; tools/translations.py makes one and keeps all in step.

In the source a text is written in English inside tr() or trn(), whole
sentences with {names} for what changes. Until a language is chosen
everything is English, which is what the interfaces for programs (D-Bus,
romanize --stdio) rely on: they never choose one.
"""

from __future__ import annotations

import contextvars
import gettext
import json
import os
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

FOLDER = Path(__file__).with_name("translations")
SOURCE = "en"
SOURCE_NAME = "English"
# The setting's value for "follow the system".
SYSTEM = "system"


# --- catalogues --------------------------------------------------------------
@dataclass
class Entry:
    """One text of a .po file. *notes* are the translator's comments,
    *comments* the source's, *previous* the text before it changed (fuzzy)."""

    id: str
    plural: str = ""
    strings: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    comments: list[str] = field(default_factory=list)
    places: list[str] = field(default_factory=list)
    fuzzy: bool = False
    previous: str = ""


_ESCAPES = {"n": "\n", "t": "\t", '"': '"', "\\": "\\"}
_LINE = re.compile(r'(?:(msgid_plural|msgid|msgstr)(?:\[\d+\])?\s+)?"(.*)"$')


def parse_po(text: str) -> list[Entry]:
    """The entries of a .po file; the first one (id "") is its header."""
    entries: list[Entry] = []
    entry, last = Entry(""), ""
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#~"):
            continue
        # A comment, or msgid without one before it, starts the next entry.
        if last == "msgstr" and (line.startswith("#") or line.startswith("msgid ")):
            entries.append(entry)
            entry, last = Entry(""), ""
        if line.startswith("#"):
            kind, rest = line[:2], line[2:].strip()
            if kind == "#.":
                entry.comments.append(rest)
            elif kind == "#:":
                entry.places += rest.split()
            elif kind == "#,":
                entry.fuzzy = entry.fuzzy or "fuzzy" in rest
            elif kind == "#|":
                entry.previous += _unquoted(rest.removeprefix("msgid").strip())
            else:
                entry.notes.append(line[1:].strip())
            continue
        match = _LINE.match(line)
        if not match:
            raise ValueError(f"not a line of a .po file: {line}")
        last = match.group(1) or last
        value = _unquoted(f'"{match.group(2)}"')
        if last == "msgid":
            entry.id += value
        elif last == "msgid_plural":
            entry.plural += value
        elif match.group(1):
            entry.strings.append(value)
        else:
            entry.strings[-1] += value
    if last == "msgstr":
        entries.append(entry)
    return entries


def _unquoted(text: str) -> str:
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m.group(1), m.group(1)), text.strip()[1:-1])


@dataclass
class Catalogue:
    language: str
    name: str
    messages: dict[str, list[str]] = field(default_factory=dict)
    # Which of a text's plural forms goes with a number.
    plural: Callable[[int], int] = lambda n: int(n != 1)


def header(entries: list[Entry]) -> dict[str, str]:
    lines = entries[0].strings[0].splitlines() if entries and not entries[0].id else []
    return {key.strip(): value.strip() for key, _, value in (line.partition(":") for line in lines)}


@lru_cache(maxsize=None)
def catalogue(language: str) -> Catalogue:
    if language == SOURCE:
        return Catalogue(SOURCE, SOURCE_NAME)
    entries = parse_po((FOLDER / f"{language}.po").read_text(encoding="utf-8"))
    fields = header(entries)
    rule = re.search(r"plural=([^;]+)", fields.get("Plural-Forms", ""))
    return Catalogue(
        language, fields.get("X-Language-Name") or language,
        # A fuzzy translation belongs to an older text: better the English one.
        {e.id: e.strings for e in entries if e.id and all(e.strings) and not e.fuzzy},
        gettext.c2py(rule.group(1).strip()) if rule else Catalogue.plural)


@lru_cache(maxsize=1)
def languages() -> dict[str, str]:
    """What can be chosen: code and the language's own name, English first."""
    codes = sorted(path.stem for path in FOLDER.glob("*.po"))
    return {code: catalogue(code).name for code in (SOURCE, *codes)}


def page_catalogue(language: str) -> str:
    """The catalogue as JSON for the page's HTML (static/i18n.js reads it).

    The plural rule goes as a table, since the page's policy forbids
    evaluating one: every rule gettext knows depends on the number itself
    up to 200 and on its last two digits above.
    """
    found = catalogue(language)
    data = {"language": language.replace("_", "-"), "messages": found.messages,
            "plural": [found.plural(n) for n in range(200)]}
    # "<" could end the script element the JSON stands in.
    return json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")


# --- which language ----------------------------------------------------------
_default = SOURCE
_own: contextvars.ContextVar[str] = contextvars.ContextVar("language", default="")


def language() -> str:
    return _own.get() or _default


def set_default(code: str) -> None:
    """The program's language, for every thread without one of its own."""
    global _default
    _default = code


def use(code: str) -> None:
    """The language of this thread alone: a server answers each browser in its own."""
    _own.set(code)


def bound(function: Callable) -> Callable:
    """*function* for another thread, in the language of the one starting it."""
    context = contextvars.copy_context()
    return lambda *args, **kwargs: context.run(function, *args, **kwargs)


def environment() -> list[str]:
    """The languages the environment asks for, best first, as gettext reads
    it. Empty when it says nothing, as in a container, on Windows or for a
    program started from the Finder."""
    value = next((v for v in (os.environ.get(k, "") for k in ("LC_ALL", "LC_MESSAGES", "LANG")) if v), "")
    code = re.split(r"[.@]", value)[0]
    if code in ("", "C", "POSIX"):
        return []
    return [c for c in os.environ.get("LANGUAGE", "").split(":") if c] + [code]


def accepted(value: str) -> list[str]:
    """The languages of a browser's Accept-Language header, best first."""
    wanted = []
    for part in value.split(","):
        code, _, quality = part.strip().partition(";q=")
        try:
            weight = float(quality or 1)
        except ValueError:
            weight = 0.0
        if code and code != "*" and weight > 0:
            wanted.append((-weight, len(wanted), code))
    return [code for _, _, code in sorted(wanted)]


def _available(wanted: str) -> str | None:
    """The catalogue for a language such as "de_AT" or "pt-BR", or None."""
    wanted = wanted.replace("-", "_").lower()
    base = wanted.split("_")[0]
    codes = {code.lower(): code for code in languages()}
    return codes.get(wanted) or codes.get(base) or next(
        (code for low, code in codes.items() if low.split("_")[0] == base), None)


def choose(setting: str, *wishes: list[str]) -> str:
    """The language to use: the one set, else the first of the *wishes*
    (environment(), accepted()) there is a catalogue for, else English."""
    if setting in languages():
        return setting
    for wanted in (code for wish in wishes for code in wish):
        if found := _available(wanted):
            return found
    return SOURCE


# --- texts -------------------------------------------------------------------
def tr(message: str, /, **values) -> str:
    """*message* in the language in use, with its {names} filled in."""
    found = catalogue(language()).messages.get(message)
    return _filled(found[0] if found else message, message, values)


def trn(one: str, many: str, n: int, /, **values) -> str:
    """As tr(), for a text that depends on a number, which is {n} in it."""
    values = {"n": n, **values}
    current = catalogue(language())
    original = one if n == 1 else many
    forms = current.messages.get(one)
    index = current.plural(n)
    return _filled(forms[index] if forms and index < len(forms) else original, original, values)


def mark(texts):
    """Marks texts for the catalogues where they can't be translated yet (a
    module's constants, read before a language is chosen): a string, or a
    dict's values. Returns them unchanged; tr() them when used."""
    return texts


def _filled(text: str, original: str, values: dict) -> str:
    if not values:
        return text
    try:
        return text.format(**values)
    except (KeyError, IndexError, ValueError):
        return original.format(**values)   # a wrong translation is no reason to fail
