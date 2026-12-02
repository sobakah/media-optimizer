"""The trash of the folder a server shows, for the page's Trash view.

Copied unchanged into keepbest and media-optimizer: it knows nothing of the
program it serves. Only server mode uses it (servermode.py): on a NAS the
files these programs move to the trash land in a freedesktop.org trash
folder the NAS's own recycle bin doesn't know, at the top of the
container's mount (.Trash-<uid>, or .Trash/<uid>) or in the user's home
trash when that is on the same device. A root with several shares mounted
below it has such a trash at the top of each. Without a desktop to open it, the
page is the only way to get a file back.

The view lists what lies in those trash folders and came from inside the
root (the program's own and the other photo program's), restores a file to
where it was, unless something is there again, and deletes files from the
trash for good (the page asks first). Nothing here moves a file into the
trash: the programs do that as before.
"""

from __future__ import annotations

import hashlib
import os
import shutil
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

INFO_SUFFIX = ".trashinfo"


@dataclass
class Entry:
    id: str                 # stable while the entry exists: a digest of its .trashinfo path
    original: Path          # where it was
    deleted: str            # DeletionDate as written ("2026-11-30T12:00:00"), or ""
    size: int               # bytes (a folder: 0)
    folder: bool
    files_path: Path        # the trashed file or folder
    info_path: Path


def mount_point(path: Path) -> Path:
    """The top of the mount *path* is on (a container's bind mount)."""
    path = path.resolve()
    while not os.path.ismount(path) and path.parent != path:
        path = path.parent
    return path


def parse_mountinfo(text: str) -> list[Path]:
    """The mount points in /proc/self/mountinfo's text (the fifth field,
    with its octal escapes for spaces and the like undone)."""
    points = []
    for line in text.splitlines():
        fields = line.split(" ")
        if len(fields) > 4:
            raw = fields[4].encode("latin-1", "backslashreplace").decode("unicode_escape")
            points.append(Path(os.fsdecode(raw.encode("latin-1"))))
    return points


def mounts_below(root: Path) -> list[Path]:
    """The mounts inside *root* (several shares mounted below one root in a
    container); none where /proc isn't there to tell."""
    try:
        text = Path("/proc/self/mountinfo").read_text(encoding="latin-1")
    except OSError:
        return []
    root = root.resolve()
    return sorted({p for p in parse_mountinfo(text) if p != root and root in p.parents})


def trash_folders(root: Path) -> list[tuple[Path, Path | None]]:
    """(trash folder, top its paths are relative to, None for absolute
    paths): the home trash, and the trash folders at the top of root's
    mount and of every mount below it, as send2trash and gio choose them."""
    data_home = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    uid = os.getuid() if hasattr(os, "getuid") else 0
    found: list[tuple[Path, Path | None]] = [(data_home / "Trash", None)]
    for top in [mount_point(root), *mounts_below(root)]:
        found += [(top / ".Trash" / str(uid), top), (top / f".Trash-{uid}", top)]
    seen, result = set(), []
    for trash, base in found:
        if trash in seen or not (trash / "info").is_dir() or not (trash / "files").is_dir():
            continue
        seen.add(trash)
        result.append((trash, base))
    return result


def _read_info(path: Path) -> tuple[str, str] | None:
    """(Path, DeletionDate) from a .trashinfo file, the path still encoded."""
    try:
        lines = path.read_text(encoding="utf-8", errors="surrogateescape").splitlines()
    except OSError:
        return None
    if not lines or lines[0].strip() != "[Trash Info]":
        return None
    values = dict(line.split("=", 1) for line in lines[1:] if "=" in line)
    if "Path" not in values:
        return None
    return values["Path"], values.get("DeletionDate", "")


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def entries(root: Path) -> list[Entry]:
    """What lies in the trash and came from inside *root*, newest first."""
    root = root.resolve()
    found = []
    for trash, base in trash_folders(root):
        for info in (trash / "info").iterdir():
            if not info.name.endswith(INFO_SUFFIX):
                continue
            read = _read_info(info)
            if read is None:
                continue
            encoded, deleted = read
            raw = Path(unquote(encoded, errors="surrogateescape"))
            if not raw.is_absolute():
                if base is None:
                    continue
                raw = base / raw
            original = Path(os.path.normpath(raw))
            files_path = trash / "files" / info.name[:-len(INFO_SUFFIX)]
            if not _inside(original, root) or not files_path.is_symlink() and not files_path.exists():
                continue
            try:
                stat = files_path.lstat()
            except OSError:
                continue
            folder = files_path.is_dir() and not files_path.is_symlink()
            found.append(Entry(hashlib.sha1(os.fsencode(str(info))).hexdigest()[:16], original, deleted,
                               0 if folder else stat.st_size, folder, files_path, info))
    found.sort(key=lambda e: (e.deleted, str(e.original)), reverse=True)
    return found


def _chosen(root: Path, ids: list[str]) -> list[Entry]:
    wanted = set(ids)
    return [e for e in entries(root) if e.id in wanted]


def restore(root: Path, ids: list[str]) -> tuple[list[Path], list[str]]:
    """Put the chosen entries back where they were: (restored originals,
    problems). Never over a file that is there again; a missing folder is
    made again."""
    restored, problems = [], []
    for entry in _chosen(root, ids):
        if entry.original.exists() or entry.original.is_symlink():
            problems.append(f"{entry.original.name}: something is at {entry.original} again; left in the trash.")
            continue
        try:
            entry.original.parent.mkdir(parents=True, exist_ok=True)
            # link-then-unlink is no option for folders; a rename within the
            # mount is atomic, and the check above leaves only a race.
            os.rename(entry.files_path, entry.original)
        except OSError as exc:
            problems.append(f"{entry.original.name}: {exc.strerror or exc}")
            continue
        try:
            entry.info_path.unlink()
        except OSError as exc:
            problems.append(f"{entry.original.name} is back, but its trash note stayed: {exc.strerror or exc}")
        restored.append(entry.original)
    return restored, problems


def delete(root: Path, ids: list[str]) -> tuple[int, list[str]]:
    """Delete the chosen entries from the trash for good: (count, problems)."""
    count, problems = 0, []
    for entry in _chosen(root, ids):
        try:
            if entry.folder:
                shutil.rmtree(entry.files_path)
            else:
                entry.files_path.unlink()
            entry.info_path.unlink()
        except OSError as exc:
            problems.append(f"{entry.original.name}: {exc.strerror or exc}")
            continue
        count += 1
    return count, problems


def as_json(entry: Entry, root: Path) -> dict:
    """An entry for the page: the original relative to the root."""
    try:
        where = entry.original.relative_to(root.resolve()).as_posix()
    except ValueError:
        where = str(entry.original)
    return {"id": entry.id, "path": where, "name": entry.original.name, "deleted": entry.deleted,
            "size": entry.size, "folder": entry.folder}
