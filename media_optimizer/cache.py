"""Per-stage caches: files that need no work on the next run.

Each stage keeps one text file in its working directory:

    .img_cache.txt  .gif_cache.txt  .clip_cache.txt  .video_conversion_cache.txt

Only outcomes that leave no output to find next time are recorded
(discarded as larger, unsupported, not selected, probe without gain) plus,
for video, every handled file, because its checks (ffprobe, probe encodes)
are expensive. Failures are never cached: they are tried again.

FORMAT (v2)
    # media-optimizer cache v2
    <size>\t<mtime_ns>\t<fingerprint>\t<outcome>\t<path>

An entry only counts when size and modification time still match, so a file
replaced under the same name is handled again, and when the fingerprint
matches: a short hash of the settings the result depends on (changing the
PNG quality retries the PNGs that were discarded as larger). Later lines win;
the file is compacted when it is loaded.

Paths are compared after resolving symlinks in their folders (``canonical``):
the same folder reached through a symlink (~/Videos/Link -> /mnt/disk/Videos)
is the same folder. Entries are written resolved; older entries written
under a symlinked path are resolved when they are read.

Entries follow files that were moved or copied (``relocate``): a file with
no entry of its own takes over the entry of a file of the same name, size
and modification time (in nanoseconds) that the cache knows under another
path: outside the source folder (another disk, a renamed mount, also when
the old copy is still there) or a path that is gone. A subfolder's cache
offers only entries of gone files: one whose file is still there was left
out on purpose (a run into another target). Outcomes that depend
on the files next to it (``PLACE_BOUND``) don't move along. Entries of gone
files are removed only after that, so an interrupted scan loses none.

ORIGINS: a second kind of line says which file an output was made from, as
the name and the modification time alone can't (foo.jpg and foo.png of the
same moment):
    <size>\t<mtime_ns>\tfrom\t<source's size>:<source's name, quoted>\t<path>
Size, time and path are the output's; the path is relative to the cache
file's folder, so the line holds on another computer and after a move. It is
only asked about outputs that are there (``made_from``); one that is gone or
was changed has no origin. Without one, callers go by the older checks.

The video cache of the Bash version holds bare paths.
It is converted to v2 only after asking (``find_legacy``, ``convert``);
converted entries get the fingerprint "*" (matches any settings), because
the settings of that run are unknown. Declined, the old file stays untouched
and is used as before: matched by path only, new entries appended as paths.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import threading
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

from . import files, ui
from .ui import StyleUI as S
from .i18n import tr

HEADER = "# media-optimizer cache v2"
ANY = "*"
ORIGIN = "from"
VIDEO_CACHE = ".video_conversion_cache.txt"
# Outcomes that say something about the folder, not the file: an output was
# found next to it (video "existing", the image stage's "taken-over" and
# "jxl-failed"). A file that moved without it has to be looked at again.
PLACE_BOUND = frozenset({"existing", "taken-over", "jxl-failed"})


_real_dirs: dict[str, str] = {}


def canonical(path: Path | str) -> str:
    """The path with symlinks in its folders resolved. The folder part is
    memoized: thousands of entries share a few folders, and resolving walks
    every component (slow on a network mount). The file name itself is kept,
    so a symlinked file stays an entry of its own."""
    p = os.path.abspath(str(path))
    folder, name = os.path.split(p)
    real = _real_dirs.get(folder)
    if real is None:
        real = _real_dirs[folder] = os.path.realpath(folder)
    return os.path.join(real, name)


def fingerprints(settings, names: tuple[str, ...], optional: tuple[str, ...] = ()) -> tuple[str, ...]:
    """Short hash of the settings a stage's results depend on, then an older
    one that stays valid, if there is one. ``optional`` names count only when
    they differ from their default: settings added to a stage's list later, so
    that the caches of everyone who never changed them stay valid.

    x265's ``asm`` only picks the processor's instructions, the video is the
    same: it doesn't count, or two computers with one folder would each check
    the other's videos again. Up to 1.2.1 it did count: the second hash."""
    defaults = type(settings)()
    values = {n: _as_default_type(getattr(settings, n), getattr(defaults, n)) for n in names}
    values.update({n: _as_default_type(getattr(settings, n), getattr(defaults, n))
                   for n in optional if getattr(settings, n) != getattr(defaults, n)})
    former = _hash(values)
    if "cpu_x265_params" in values:
        values["cpu_x265_params"] = ":".join(p for p in str(values["cpu_x265_params"]).split(":")
                                             if p.partition("=")[0].strip() not in ("asm", "no-asm"))
    return tuple(dict.fromkeys((_hash(values), former)))


def _hash(values: dict) -> str:
    return hashlib.sha1(json.dumps(values, sort_keys=True).encode()).hexdigest()[:10]


def fingerprint(settings, names: tuple[str, ...], optional: tuple[str, ...] = ()) -> str:
    """The one new entries get (fingerprints)."""
    return fingerprints(settings, names, optional)[0]


def _as_default_type(value, default):
    """A number in the type of its default: the browser page and the
    environment give 22.0 where a config file gives 22, and the hash must
    not see a different setting (a page run checked every cached video
    again). Values of the default's own type stay as they are, so existing
    caches keep their fingerprints."""
    numeric = (int, float)
    if (isinstance(value, numeric) and isinstance(default, numeric) and not isinstance(value, bool)
            and not isinstance(default, bool) and type(value) is not type(default)
            and type(default)(value) == value):
        return type(default)(value)
    return value


def _read_lines(path: Path) -> list[str]:
    try:
        return path.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except OSError:
        return []


def is_legacy(path: Path) -> bool:
    """A cache file with content but without the v2 header."""
    for line in _read_lines(path):
        if line.strip():
            return line.strip() != HEADER
    return False


def find_legacy(work_dir: Path, include_hidden: bool) -> list[Path]:
    """Old-format video caches in the working directory and its subfolders."""
    found = [work_dir / VIDEO_CACHE] if (work_dir / VIDEO_CACHE).is_file() else []
    found += files.find_state_files(work_dir, VIDEO_CACHE, include_hidden=include_hidden)
    return [p for p in found if is_legacy(p)]


def _stat(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


def _maker(src: Path, size: int) -> str:
    """An output's source, by size and name. Quoted: a name may hold tabs."""
    return f"{size}:{quote(os.fsencode(src.name))}"


def convert(path: Path) -> tuple[int, int]:
    """Rewrite an old cache in v2 format, keeping a copy as <name>.v1.bak.
    Entries for files that exist now get their current size and time.
    Returns (kept, dropped)."""
    kept: dict[str, str] = {}
    dropped = 0
    for line in _read_lines(path):
        if not line or line.startswith("#"):
            continue
        st = _stat(line)
        if st is None:
            dropped += 1
            continue
        key = canonical(line)
        kept[key] = f"{st[0]}\t{st[1]}\t{ANY}\tdone\t{key}"
    shutil.copy2(path, path.with_name(path.name + ".v1.bak"))
    _write(path, [HEADER, *kept.values()])
    return len(kept), dropped


def _write(path: Path, lines: list[str]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("".join(f"{line}\n" for line in lines), encoding="utf-8", errors="surrogateescape")
    os.replace(tmp, path)


def prune(path: Path, remove: set[str]) -> int:
    """Remove the entries for the given paths (verify --fix), in either
    format, keeping a .bak. Returns the number of removed entries."""
    lines = _read_lines(path)
    remove = {canonical(p) for p in remove}
    keep, removed = [], 0
    for line in lines:
        if not line or line.startswith("#"):
            keep.append(line)
            continue
        entry_path = line.split("\t", 4)[4] if line.count("\t") >= 4 else line
        if canonical(entry_path) in remove:
            removed += 1
        else:
            keep.append(line)
    shutil.copy2(path, path.with_name(path.name + ".bak"))
    _write(path, keep)
    return removed


def announce_convert(paths: list[Path]) -> None:
    """Old caches are converted; what that means, once."""
    entries = sum(1 for p in paths for line in _read_lines(p) if line and not line.startswith("#"))
    ui.say("CACHE", S.YELLOW, tr("{n} video cache file(s) in the old format ({entries} entries, paths only):",
                                 n=len(paths), entries=entries))
    for p in paths[:5]:
        ui.out(f"          {p}")
    if len(paths) > 5:
        ui.out("          ... " + tr("and {n} more", n=len(paths) - 5))
    ui.out("          " + tr("The new format also stores size, modification time and the settings a "
                             "result\n          depends on, so a replaced file or changed settings are noticed. "
                             "The old\n          files are kept as .v1.bak; the Bash version cannot read the new "
                             "format."))
    ui.out(f"          {S.CYAN}" + tr("Converting.") + f"{S.RESET}")


@dataclass
class Entry:
    size: int
    mtime: int
    fingerprint: str
    outcome: str


class StageCache:
    """read_only: only looked at (the browser page's folder picker): never
    compacted or written, no messages. record False (cache_write): read as
    usual, but this run's outcomes stay in memory, for this run only.
    formerly: older fingerprints of the same settings, whose entries count too."""

    def __init__(self, path: Path, *, enabled: bool, dry_run: bool, fingerprint: str, read_only: bool = False,
                 record: bool = True, formerly: tuple[str, ...] = ()):
        self.path = path
        self.enabled = enabled
        self.read_only = read_only
        self.record = record
        self.dry_run = dry_run or read_only
        self.fp = fingerprint
        self.valid = (ANY, fingerprint, *formerly)
        self.entries: dict[str, Entry] = {}
        self.legacy: set[str] | None = None      # old format, used as before
        self._elsewhere: list[tuple[str, Entry]] = []   # gone or left out: for relocate
        self._stale = 0                                  # gone, removed by relocate
        self.hits = 0
        self.origins: dict[str, tuple[int, int, str]] = {}   # output -> its size and time, its source
        self._lock = threading.Lock()

    # --- loading -------------------------------------------------------------------
    def load(self) -> None:
        _real_dirs.clear()          # a symlink may point elsewhere than at the last run
        if not self.path.is_file():
            return
        if not self.enabled:            # only what its outputs were made from: that holds for any run
            if not is_legacy(self.path):
                for line in _read_lines(self.path):
                    self._read_origin(line)
            return
        if is_legacy(self.path):
            # Not converted (declined, or a dry run): matched by path only.
            self.legacy = {canonical(line) for line in _read_lines(self.path)
                           if line and not line.startswith("#") and os.path.exists(line)}
            return
        stale = count = aliased = 0
        for line in _read_lines(self.path):
            if not line or line.startswith("#") or self._read_origin(line):
                continue
            count += 1
            parsed = self._parse(line)
            if parsed is None:
                stale += 1
                continue
            path, entry = parsed
            if not os.path.exists(path):
                stale += 1
                self._elsewhere.append((path, entry))
                continue
            key = canonical(path)
            aliased += key != path
            self.entries[key] = entry
        superseded = count - stale - len(self.entries)
        if stale:
            # Removed in relocate, after files that moved took their entries:
            # compacted now, a stop during its scan would lose them.
            self._stale = stale
        elif (superseded or aliased) and not self.dry_run:  # also off when read_only
            self._compact()

    @staticmethod
    def _parse(line: str) -> tuple[str, Entry] | None:
        parts = line.split("\t", 4)
        if len(parts) != 5:
            return None
        try:
            return parts[4], Entry(int(parts[0]), int(parts[1]), parts[2], parts[3])
        except ValueError:
            return None

    # --- what the outputs were made from ------------------------------------------------
    def _read_origin(self, line: str, folder: str = "") -> bool:
        """Takes an origin's line in; False for any other. folder: the
        cache's, relative to this one's."""
        parts = line.split("\t", 4)
        if len(parts) != 5 or parts[2] != ORIGIN:
            return False
        try:
            self.origins[os.path.normpath(os.path.join(folder, parts[4]))] = (int(parts[0]), int(parts[1]), parts[3])
        except ValueError:
            pass
        return True

    def _key(self, output: Path) -> str:
        return os.path.relpath(canonical(output), os.path.realpath(self.path.parent))

    def made(self, output: Path, src: Path, src_size: int) -> None:
        """Remember that *output*, just put in place, was made from *src*.
        Without a cache file to write (use_cache, cache_write) for this run."""
        st = _stat(str(output))
        if st is None:
            return
        key, maker = self._key(output), _maker(src, src_size)
        with self._lock:
            self.origins[key] = (*st, maker)
            if self.enabled and self.record and not self.dry_run and self.legacy is None:
                self._append_entry(f"{st[0]}\t{st[1]}\t{ORIGIN}\t{maker}\t{key}")

    def made_from(self, output: Path, src: Path) -> bool | None:
        """Whether *output* was made from *src* as it is now. None: unknown."""
        found = self.origins.get(self._key(output))
        if found is None or _stat(str(output)) != found[:2]:
            return None
        st = _stat(str(src))
        if st is None:
            return None
        if found[2] != _maker(src, st[0]):
            return False
        return True if files.about_same_time(src, output) else None

    def made_from_name(self, output: Path, src: Path) -> bool:
        """Whether *output* was made from a file called as *src*, which may have changed since."""
        found = self.origins.get(self._key(output))
        return found is not None and found[2].partition(":")[2] == _maker(src, 0).partition(":")[2]

    def _compact(self) -> None:
        try:
            _write(self.path, [HEADER] + [f"{e.size}\t{e.mtime}\t{e.fingerprint}\t{e.outcome}\t{p}"
                                          for p, e in sorted(self.entries.items())]
                   + [f"{size}\t{mtime}\t{ORIGIN}\t{maker}\t{p}"
                      for p, (size, mtime, maker) in sorted(self.origins.items())])
        except OSError:
            pass

    def merge_subfolders(self, work_dir: Path, source: Path, include_hidden: bool) -> None:
        """Caches left in subfolders by earlier runs on a subfolder are taken
        over. A cache in <work>/<sub> describes sources in <source>/<sub>;
        anything else came from a run with a different source or target and
        is left out. The subfolder caches are only read."""
        if not self.enabled:
            return
        taken = caches = 0
        for sub in files.find_state_files(work_dir, self.path.name, include_hidden=include_hidden):
            prefix = os.path.realpath(source / sub.parent.relative_to(work_dir)) + os.sep
            legacy = is_legacy(sub)
            # Later lines win, as in load: a file listed twice got its older line.
            found: dict[str, Entry] = {}
            own = dict(self.origins)
            for line in _read_lines(sub):
                if not line or line.startswith("#"):
                    continue
                if legacy:
                    st = _stat(line)
                    if st is None:
                        continue
                    path, entry = line, Entry(st[0], st[1], ANY, "done")
                elif self._read_origin(line, str(sub.parent.relative_to(work_dir))):
                    continue
                else:
                    parsed = self._parse(line)
                    if parsed is None:
                        continue
                    path, entry = parsed
                found[canonical(path)] = entry
            self.origins.update(own)           # this cache's own say more about the same output
            n = 0
            for path, entry in found.items():
                if path in self.entries:
                    continue
                if not os.path.exists(path):
                    if self.legacy is None:
                        self._elsewhere.append((path, entry))     # a moved file may take it
                    continue
                if not path.startswith(prefix):
                    continue      # another source or target: on purpose, not a move
                if self.legacy is not None:
                    # The working directory's own cache is still in the old
                    # format (conversion declined): add it the old way.
                    if path not in self.legacy:
                        self.legacy.add(path)
                        if not self.dry_run:          # also off when read_only
                            self._append(path)
                        n += 1
                    continue
                self._store(path, entry)
                n += 1
            if n:
                taken += n
                caches += 1
        if taken and not self.read_only:
            ui.say("CACHE", S.CYAN, tr("{taken} entries taken over from {caches} {name} file(s) in subfolders.",
                                       taken=taken, caches=caches, name=self.path.name))

    def relocate(self, source: Path, candidates: Callable[[], Iterable[Path]]) -> None:
        """Entries follow files that were moved or copied into *source*: a
        candidate without an entry of its own takes over the entry of a file
        with the same name, size and modification time that the cache knows
        under another path (outside source, or gone). candidates: the stage's
        files, listed only when there are such entries. Then entries of gone
        files are removed and the cache is rewritten once. Call it after
        load and merge_subfolders, before the first lookup."""
        if not self.enabled or self.legacy is not None:
            return
        inside = os.path.realpath(source) + os.sep
        pool = self._elsewhere + [(p, e) for p, e in self.entries.items() if not p.startswith(inside)]
        stale, self._stale, self._elsewhere = self._stale, 0, []
        index: dict[tuple[str, int, int], list[Entry]] = {}
        for path, entry in pool:
            if entry.outcome not in PLACE_BOUND:
                index.setdefault((os.path.basename(path), entry.size, entry.mtime), []).append(entry)
        moved = 0
        if index:
            for path in candidates():
                key = canonical(path)
                if key in self.entries:
                    continue
                st = _stat(key)
                entry = self._pick(index.get((os.path.basename(key), *st), [])) if st else None
                if entry is not None:
                    self.entries[key] = entry
                    moved += 1
        if (moved or stale) and not self.dry_run:           # also off when read_only
            self._compact()
        if self.read_only:
            return
        if moved:
            ui.say("CACHE", S.CYAN, tr("{name}: {moved} moved file(s) recognised by name, size and time.",
                                       name=self.path.name, moved=moved))
        if stale:
            ui.say("CACHE", S.CYAN, tr("{name}: {stale} stale entries removed.", name=self.path.name, stale=stale))

    def _pick(self, found: list[Entry]) -> Entry | None:
        """The entry a moved file takes: one for this stage's settings if
        there is one; none when copies of it ended differently."""
        fitting = [e for e in found if e.fingerprint in self.valid] or found
        if len({e.outcome for e in fitting}) != 1:
            return None
        return fitting[-1]

    # --- use -------------------------------------------------------------------------
    def lookup(self, path: Path, prints: tuple[str, ...] | None = None) -> str | None:
        """The cached outcome, or None when the file needs handling.
        prints: of other settings than the stage's own (the page's form)."""
        if not self.enabled:
            return None
        key = canonical(path)
        if self.legacy is not None:
            if key in self.legacy:
                with self._lock:
                    self.hits += 1
                return "done"
            return None
        entry = self.entries.get(key)
        if entry is None:
            return None
        st = _stat(key)
        if st is None or st != (entry.size, entry.mtime):
            return None
        if entry.fingerprint not in (self.valid if prints is None else (ANY, *prints)):
            return None
        with self._lock:
            self.hits += 1
        return entry.outcome

    def add(self, path: Path | str, outcome: str, *, any_settings: bool = False) -> None:
        """any_settings: the outcome holds whatever the settings are."""
        if not self.enabled or self.dry_run:
            return
        key = canonical(path)
        if self.legacy is not None:
            with self._lock:
                if key in self.legacy:
                    return
                self.legacy.add(key)
                if self.record:
                    self._append(key)
            return
        st = _stat(key)
        if st is None:
            return
        entry = Entry(st[0], st[1], ANY if any_settings else self.fp, outcome)
        if self.record:
            self._store(key, entry)
        else:
            with self._lock:
                self.entries[key] = entry

    def _store(self, key: str, entry: Entry) -> None:
        with self._lock:
            if self.entries.get(key) == entry or self.dry_run:
                self.entries[key] = entry
                return
            self.entries[key] = entry
            self._append_entry(f"{entry.size}\t{entry.mtime}\t{entry.fingerprint}\t{entry.outcome}\t{key}")

    def _append_entry(self, line: str) -> None:
        if not self.path.exists() or self.path.stat().st_size == 0:
            self._append(HEADER)
        self._append(line)

    def _append(self, line: str) -> None:
        try:
            with open(self.path, "a", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write(line + "\n")
        except OSError:
            pass
