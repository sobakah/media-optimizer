#!/usr/bin/env python3
"""Keeps the catalogues in media_optimizer/translations/ in step with the source.

translations.py                  updates every <code>.po: new texts come in
                                 untranslated, changed ones marked "fuzzy" with
                                 their old translation, ones no longer used go
translations.py --new CODE NAME  starts a language: --new fr Français
translations.py --check          fails if a text isn't in a catalogue or not
                                 translated, lost a {placeholder}, or stands in
                                 the page's code outside tr()
translations.py --compare        fails if a text that keepbest, media-optimizer
                                 or lyrembed has too is translated differently
                                 there; reads the checkouts beside this one. A
                                 note "# Differs: why" in the entry allows it

Needs nothing but Python, so the test suite runs the check everywhere. The
texts are those in tr(), trn() and mark() in the Python files, the settings'
docs, questions and presets there (MARKED), in tr() and trn() in static/*.js,
and in {{...}} in static/*.html. A comment beginning
with "Translators:" above a text is shown to whoever translates it.
"""

from __future__ import annotations

import argparse
import ast
import difflib
import json
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from media_optimizer import i18n  # noqa: E402
from media_optimizer.i18n import Entry, header, parse_po  # noqa: E402

PACKAGE = ROOT / "media_optimizer"
PLACEHOLDER = re.compile(r"\{(\w+)\}")
# Words on the page that are the same in every language, and --trash-days.
SAME = {"media", "optimizer", "keepbest", "trash", "days"}
# Calls whose texts are translated where the page shows them, and the places of
# those texts among the arguments: config.py's and questions.py's tables.
MARKED = {"_setting": (2,), "Question": (1,), "Section": (0, "hint"), "Preset": (1, 2)}
PLURALS = {
    "nplurals=2; plural=(n != 1);": "de nl sv da nb nn fi es it pt el hu et bg ca eo",
    "nplurals=1; plural=0;": "ja ko zh zh_CN zh_TW yue th vi id",
    "nplurals=2; plural=(n > 1);": "fr pt_BR tr",
    "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<12 || n%100>14) ? 1 : 2);":
        "ru uk be sr hr bs",
    "nplurals=3; plural=(n==1 ? 0 : n%10>=2 && n%10<=4 && (n%100<12 || n%100>14) ? 1 : 2);": "pl",
    "nplurals=3; plural=(n==1) ? 0 : (n>=2 && n<=4) ? 1 : 2;": "cs sk",
}


FAMILY = ("keepbest", "media-optimizer", "lyrembed")   # the programs with the same words


class Problem(Exception):
    """Something in the source the tool can't work with."""


# --- texts in the source -----------------------------------------------------
@dataclass
class Text:
    id: str
    plural: str = ""
    comments: list[str] = field(default_factory=list)
    places: list[str] = field(default_factory=list)


def python_texts(path: Path):
    """(text, plural, comment) of each call in a Python file, in their order."""
    source = path.read_text(encoding="utf-8")
    lines = source.splitlines()
    calls = [n for n in ast.walk(ast.parse(source)) if isinstance(n, ast.Call) and isinstance(n.func, ast.Name)
             and n.func.id in ("tr", "trn", "mark", *MARKED)]
    for call in sorted(calls, key=lambda n: (n.lineno, n.col_offset)):
        where, name = f"{path.name}:{call.lineno}", call.func.id
        literals = [a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else None for a in call.args]
        comment = translators_comment(lines, call.lineno - 1, "#")
        if name in MARKED:
            named = {k.arg: k.value for k in call.keywords}
            for place in MARKED[name]:
                node = named.get(place) if isinstance(place, str) else call.args[place]
                # A constant's name: mark() stands where it is defined.
                if isinstance(node, ast.Constant):
                    yield node.value, "", comment
        elif name == "mark":
            for text in marked(call.args[0], where):
                yield text, "", comment
        elif name == "trn":
            if len(literals) < 3 or None in literals[:2]:
                raise Problem(f"{where}: trn() takes two texts written out, then the number")
            yield literals[0], literals[1], comment
        elif literals and literals[0] is not None:
            yield literals[0], "", comment
        elif literals and isinstance(call.args[0], ast.JoinedStr):
            raise Problem(f"{where}: tr() can't look up an f-string; use {{names}} and pass their values")
        # Anything else is a text marked elsewhere: tr(label).


def marked(node: ast.expr, where: str):
    """The strings in mark()'s argument: one, or a dict's values."""
    values = node.values if isinstance(node, ast.Dict) else [node]
    for value in values:
        if not (isinstance(value, ast.Constant) and isinstance(value.value, str)):
            raise Problem(f"{where}: mark() takes a text written out or a dict of them")
        yield value.value


def translators_comment(lines: list[str], line: int, sign: str) -> list[str]:
    """The "Translators:" comment in the lines right above a call."""
    found: list[str] = []
    while line > 0 and lines[line - 1].lstrip().startswith(sign):
        line -= 1
        found.insert(0, lines[line].lstrip().lstrip(sign).strip())
    start = next((i for i, text in enumerate(found) if text.startswith("Translators:")), None)
    return [] if start is None else found[start:]


class Script:
    """A JavaScript file read just far enough: strings, comments, regular
    expressions and templates inside templates. Collects the tr() and trn()
    texts (*texts*) and those that should be in one (*outside*)."""

    def __init__(self, path: Path) -> None:
        self.name = path.name
        self.source = path.read_text(encoding="utf-8")
        self.texts: list[tuple[str, str, list[str]]] = []
        self.outside: list[str] = []
        self.comment: list[str] = []
        self.code(0)

    def where(self, at: int) -> str:
        return f"{self.name}:{self.source.count(chr(10), 0, at) + 1}"

    def code(self, at: int, depth: int = 0) -> int:
        """Reads code up to the "}" that ends a template's ${...}."""
        source, before, braces = self.source, "", 0
        while at < len(source):
            char = source[at]
            if char.isspace():
                at += 1
                continue
            if source.startswith("//", at):
                at = source.find("\n", at) % (len(source) + 1)
                continue
            if source.startswith("/*", at):
                end = source.index("*/", at) + 2
                note = " ".join(source[at + 2:end - 2].split())
                self.comment = [note] if note.startswith("Translators:") else []
                at = end
                continue
            if char in "'\"":
                text, end = self.string(at)
                self.look(text, at)
                at, before = end, '"'
                continue
            if char == "`":
                at, before = self.template(at, before == "html"), "`"
                continue
            if char == "/" and (not before or before[-1] in "(,=:[!&|?{};+" or before == "return"):
                at, before = re.compile(r"/(?:[^/\\\[\n]|\\.|\[(?:[^\]\\\n]|\\.)*\])+/\w*").match(source, at).end(), "/"
                continue
            if word := re.compile(r"[\w$]+").match(source, at):
                before, at = word.group(), word.end()
                if before in ("tr", "trn") and source[at] == "(":
                    at = self.call(before, at + 1)
                continue
            if char == "{":
                braces += 1
            elif char == "}":
                if depth and not braces:
                    return at + 1
                braces -= 1
            before, at = char, at + 1
        return at

    def string(self, at: int) -> tuple[str, int]:
        match = re.compile(r"'((?:[^'\\\n]|\\.)*)'|\"((?:[^\"\\\n]|\\.)*)\"").match(self.source, at)
        if not match:
            raise Problem(f"{self.where(at)}: a string without an end")
        text = match.group(1) if match.group(1) is not None else match.group(2)
        return re.sub(r"\\(.)", lambda m: {"n": "\n", "t": "\t"}.get(m.group(1), m.group(1)), text), match.end()

    def call(self, name: str, at: int) -> int:
        """tr('...' + '...', ...): its texts; the rest is code like any other."""
        texts, start = [], at
        for _ in range(2 if name == "trn" else 1):
            parts = []
            while True:
                at = re.compile(r"\s*").match(self.source, at).end()
                if self.source[at] not in "'\"":
                    raise Problem(f"{self.where(start)}: {name}() needs its text written out")
                part, at = self.string(at)
                parts.append(part)
                more = re.compile(r"\s*([+,]?)\s*").match(self.source, at)
                at = more.end()
                if more.group(1) != "+":
                    break
            texts.append("".join(parts))
        self.texts.append((texts[0], texts[1] if name == "trn" else "", self.comment))
        self.comment = []
        return at

    def template(self, at: int, is_html: bool) -> int:
        start, text = at, ""
        at += 1
        while self.source[at] != "`":
            if self.source.startswith("${", at):
                at, text = self.code(at + 2, 1), text + "\0"
            elif self.source[at] == "\\":
                at, text = at + 2, text + self.source[at + 1]
            else:
                at, text = at + 1, text + self.source[at]
        if is_html:
            shown = re.findall(r'\s(?:title|aria-label|placeholder|alt)="([^"]*)"', text)
            for part in [*shown, *re.split(r"<[^>]*>|\0", text)]:
                if [word for word in re.findall(r"[^\W\d_]{2,}", part) if word not in SAME]:
                    self.outside.append(f"{self.where(start)}: “{' '.join(part.split())}”")
        else:
            self.look(text, start)
        return at + 1

    def look(self, text: str, at: int) -> None:
        """A sentence in the code is most likely one for the reader."""
        if re.match(r"[A-Z][a-z]+ \w", text) or re.match(r"[A-Z][a-z]+ \0", text):
            self.outside.append(f"{self.where(at)}: “{text.replace(chr(0), '…')}”")


def source_texts() -> tuple[dict[str, Text], list[str]]:
    """Every text in the source by its English wording, and those found
    outside tr()."""
    texts: dict[str, Text] = {}
    outside: list[str] = []

    def add(path: Path, text: str, plural: str, comment: list[str]) -> None:
        place = path.relative_to(PACKAGE).as_posix()
        known = texts.setdefault(text, Text(text, plural))
        if plural and known.plural and known.plural != plural:
            raise Problem(f"{place}: “{text}” has two different plurals")
        known.plural = known.plural or plural
        known.places += [place] if place not in known.places else []
        known.comments += [c for c in comment if c not in known.comments]

    for path in sorted(PACKAGE.rglob("*.py")):
        if path.name != "i18n.py":
            for found in python_texts(path):
                add(path, *found)
    for path in sorted((PACKAGE / "static").glob("*.js")):
        if path.name != "i18n.js":
            script = Script(path)
            outside += script.outside
            for found in script.texts:
                add(path, *found)
    for path in sorted((PACKAGE / "static").glob("*.html")):
        for text in re.findall(r"\{\{(.+?)\}\}", path.read_text(encoding="utf-8")):
            add(path, text, "", [])
    return texts, outside


# --- catalogues --------------------------------------------------------------
def quoted(keyword: str, text: str, width: int = 98) -> str:
    """keyword "text", over several lines when it is long or has several."""
    escaped = [json.dumps(line, ensure_ascii=False)[1:-1] for line in text.splitlines(keepends=True)] or [""]
    if len(escaped) == 1 and len(keyword) + len(escaped[0]) + 3 <= width:
        return f'{keyword} "{escaped[0]}"'
    lines = []
    for line in escaped:
        current = ""
        for word in re.findall(r"\S*\s*", line):
            if current and len(current) + len(word) > width - 2:
                lines.append(current)
                current = ""
            current += word
        lines.append(current)
    return "\n".join([f'{keyword} ""', *(f'"{line}"' for line in lines if line)])


def written(entry: Entry) -> str:
    out = [f"# {note}".rstrip() for note in entry.notes]
    out += [f"#. {comment}" for comment in entry.comments]
    if entry.places:
        out.append("#: " + " ".join(entry.places))
    if entry.fuzzy:
        out.append("#, fuzzy")
        out += [f"#| {line}" for line in quoted("msgid", entry.previous, 95).splitlines()] if entry.previous else []
    out.append(quoted("msgid", entry.id))
    if entry.plural:
        out.append(quoted("msgid_plural", entry.plural))
        out += [quoted(f"msgstr[{i}]", text) for i, text in enumerate(entry.strings)]
    else:
        out.append(quoted("msgstr", entry.strings[0]))
    return "\n".join(out) + "\n"


def forms(entries: list[Entry]) -> int:
    count = re.search(r"nplurals=(\d+)", header(entries).get("Plural-Forms", ""))
    return int(count.group(1)) if count else 2


def updated(entries: list[Entry], texts: dict[str, Text]) -> list[Entry]:
    """The catalogue with exactly the source's texts, in their order. A new
    text much like one that went takes its translation over as fuzzy."""
    known = {e.id: e for e in entries[1:]}
    gone = [e.id for e in entries[1:] if e.id not in texts and any(e.strings)]
    result = entries[:1]
    for text in texts.values():
        count = forms(entries) if text.plural else 1
        entry = known.get(text.id)
        if entry is None or (entry.plural != text.plural and any(entry.strings)):
            like = [text.id] if entry else difflib.get_close_matches(text.id, gone, 1, 0.75)
            entry = Entry(text.id, strings=[])
            if like:
                old = known[like[0]]
                entry = Entry(text.id, strings=list(old.strings), notes=old.notes, fuzzy=True,
                              previous=old.previous or old.id)
        entry.plural, entry.comments, entry.places = text.plural, text.comments, text.places
        entry.strings = (entry.strings + [""] * count)[:count]
        result.append(entry)
    return result


def wrong(entry: Entry) -> str:
    """What is wrong with an entry's translation, or ""."""
    if entry.fuzzy:
        return "is out of date (fuzzy)"
    if not all(entry.strings):
        return "isn't translated"
    singular, plural = set(PLACEHOLDER.findall(entry.id)), set(PLACEHOLDER.findall(entry.plural or entry.id))
    for form, text in enumerate(entry.strings):
        there = set(PLACEHOLDER.findall(text))
        # The form for one thing may say "one" instead of {n}.
        spare = {"n"} if entry.plural and form == 0 and len(entry.strings) > 1 else set()
        if not (singular & plural | (plural & {"n"})) - spare <= there <= singular | plural:
            return f"needs the placeholders {sorted(singular | plural)}, as in the original"
        if (text[0] == " ") != (entry.id[0] == " ") or (text[-1] == " ") != (entry.id[-1] == " "):
            return "needs a space at its start or end where the original has one"
    return ""


def problems() -> list[str]:
    """Everything --check complains about."""
    texts, outside = source_texts()
    found = [f"static/{place} isn't in tr()" for place in outside]
    for path in sorted(i18n.FOLDER.glob("*.po")):
        entries = parse_po(path.read_text(encoding="utf-8"))
        known = {e.id: e for e in entries[1:]}
        for text in texts.values():
            entry = known.get(text.id)
            if entry is None or entry.plural != text.plural:
                found.append(f"{path.name}: “{text.id}” isn't in the catalogue")
            elif len(entry.strings) != (forms(entries) if text.plural else 1):
                found.append(f"{path.name}: “{text.id}” has the wrong number of plural forms")
            elif problem := wrong(entry):
                found.append(f"{path.name}: “{text.id}” {problem}")
        found += [f"{path.name}: “{id}” is no longer in the source" for id in known if id not in texts]
    return found


def update() -> None:
    texts, outside = source_texts()
    for place in outside:
        print(f"static/{place} isn't in tr()")
    for path in sorted(i18n.FOLDER.glob("*.po")):
        entries = updated(parse_po(path.read_text(encoding="utf-8")), texts)
        path.write_text("\n".join(written(e) for e in entries), encoding="utf-8")
        todo = [e for e in entries[1:] if wrong(e)]
        print(f"{path.relative_to(ROOT)}: {len(entries) - 1} texts, {len(todo)} to translate or check")
        for entry in todo[:20]:
            print(f"  {wrong(entry)}: {entry.id[:90]}")


def common(text: str, tokens: dict[str, str], name: str) -> str:
    """*text* without what differs between the programs: their own name and the
    names of placeholders, numbered as they come (*tokens*, filled from the original)."""
    return re.sub(r"\{\w+\}|" + re.escape(name), lambda m: tokens.setdefault(m.group(), f"<{len(tokens) + 1}>"), text)


def differences() -> list[str]:
    """Texts translated differently in another program of the family, except those
    whose entry has a note "# Differs: why"."""
    found, own = [], PACKAGE.name.replace("_", "-")
    for path in sorted(i18n.FOLDER.glob("*.po")):
        known: dict[tuple[str, str], tuple[str, list[list[str]]]] = {}   # by text: the first program with it
        for name in sorted(FAMILY, key=lambda n: n != own):
            # This checkout's folder can have another name (a worktree).
            other = path if name == own else ROOT.parent / name / name.replace("-", "_") / path.relative_to(PACKAGE)
            if not other.exists():
                print(f"{name}: no {path.name} beside this checkout")
                continue
            for entry in parse_po(other.read_text(encoding="utf-8"))[1:]:
                if any(note.startswith("Differs:") for note in entry.notes):
                    continue
                tokens: dict[str, str] = {}
                key = (common(entry.id, tokens, name), common(entry.plural, tokens, name))
                strings = [common(text, tokens, name) for text in entry.strings]
                first, translations = known.setdefault(key, (name, []))
                if first == name:
                    translations.append(strings)
                elif strings not in translations:
                    found.append(f"{path.name}: “{entry.id}”\n  {first}: {' | '.join(translations[0])}\n"
                                 f"  {name}: {' | '.join(strings)}")
    return found


def start(code: str, name: str) -> None:
    path = i18n.FOLDER / f"{code}.po"
    if code == i18n.SOURCE or path.exists():
        raise Problem(f"There is a catalogue for {code} already.")
    rule = next((r for r, codes in PLURALS.items() if code in codes.split()), None)
    fields = [f"Language: {code}", f"X-Language-Name: {name}", "MIME-Version: 1.0",
              "Content-Type: text/plain; charset=UTF-8", "Content-Transfer-Encoding: 8bit",
              f"Plural-Forms: {rule or 'nplurals=2; plural=(n != 1);'}"]
    path.write_text(written(Entry("", strings=["\n".join(fields) + "\n"])), encoding="utf-8")
    if rule is None:
        print(f"Plural-Forms in {path.name} is a guess, English's: check that it is right for {name}.")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--check", action="store_true", help="only say what is missing or wrong")
    parser.add_argument("--compare", action="store_true", help="only say what the other programs translate differently")
    parser.add_argument("--new", nargs=2, metavar=("CODE", "NAME"), help="start a language: --new fr Français")
    args = parser.parse_args()
    try:
        if args.check:
            found = problems()
            print("\n".join([*found, "Run tools/translations.py, then translate what is missing."])
                  if found else "Every text is translated.")
            return 1 if found else 0
        if args.compare:
            found = differences()
            print("\n".join(found) or "The programs translate the same texts alike.")
            return 1 if found else 0
        if args.new:
            start(*args.new)
        update()
    except Problem as exc:
        print(exc, file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
