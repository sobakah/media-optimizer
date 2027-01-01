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
trash for good (the page asks first). The programs move files there as
before, unless a server was told to use the NAS's own recycle bin
(use_recycle_bin): then into_recycle_bin puts them into #recycle as the NAS
does, and the view lists those too.

Nothing else empties the programs' trash, so a server started with --trash-days
deletes what has been in it for longer (AutoEmpty). Both programs may do so
in the same trash, each in its own container: a lock lets one at a time. The
recycle bin is left to the NAS, which empties it as set there.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import unquote

try:
    import fcntl
except ImportError:          # Windows
    fcntl = None
try:
    from .i18n import tr, trn
except ImportError:          # a program without translations
    def tr(message, /, **values):
        return message.format(**values)

    def trn(one, many, n, /, **values):
        return tr(one if n == 1 else many, n=n, **values)

INFO_SUFFIX = ".trashinfo"
RECYCLE = "#recycle"         # the recycle bin of UGREEN's and Synology's NAS, at the top of a share
# What UGREEN's NAS notes on a file in there: when it was deleted, in nanoseconds since 1970.
RECYCLED_AT = "user.enter_recycle_timestamp"
# What these programs note: the file's path in the share. Only files with it are theirs to list.
RECYCLED_FROM = "user.trashview.path"
CLEAN_EVERY = 24 * 3600.0    # seconds between two automatic clean-ups

use_recycle_bin = False      # a server's --recycle-bin


@dataclass
class Entry:
    id: str                 # stable while the entry exists: a digest of its .trashinfo path
    original: Path          # where it was
    deleted: str            # DeletionDate as written ("2026-11-30T12:00:00"), or ""
    size: int               # bytes (a folder: 0)
    folder: bool
    files_path: Path        # the trashed file or folder
    info_path: Path | None  # None: in the NAS's recycle bin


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
        # os.path.isdir: before Python 3.14, Path.is_dir raises for what may not be looked into.
        if trash in seen or not os.path.isdir(trash / "info") or not os.path.isdir(trash / "files"):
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


def _entries_in(trash: Path, base: Path | None, root: Path) -> list[Entry]:
    """One trash folder's entries from inside *root* (resolved)."""
    found = []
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
    return found


# --- the NAS's recycle bin (--recycle-bin) -------------------------------------------
def recycle_bin(path: Path) -> tuple[Path, Path] | None:
    """(the recycle bin for *path*, the top of its share), or None where no folder above it
    has one that can be written to. In a container with single folders of a share, the bin
    has to be mounted beside them, as it lies in the share."""
    for share in path.parents:
        found = share / RECYCLE
        try:
            if found.is_dir() and not found.is_symlink():
                # on another device it belongs to something else, and every file would be copied there
                same = found.stat().st_dev == path.parent.stat().st_dev
                return (found, share) if same and os.access(found, os.W_OK | os.X_OK) else None
        except OSError:
            return None
    return None


def recycle_bins(root: Path) -> list[tuple[Path, Path]]:
    """The recycle bins of the shares *root* is in or holds."""
    root = root.resolve()
    folders = [root, *mounts_below(root)]
    with contextlib.suppress(OSError):
        folders += sorted(d for d in root.iterdir() if os.path.isdir(d / RECYCLE))
    return list(dict.fromkeys(found for d in folders if (found := recycle_bin(d / "file")) is not None))


def _copy(source: Path, target: Path) -> None:
    """A copy with dates and attributes that is safely on the disk. Within one file system
    it shares the data with the original where that is possible (Btrfs, XFS)."""
    with open(source, "rb") as src, open(target, "xb") as dst:
        left = os.fstat(src.fileno()).st_size
        try:
            while left > 0 and (done := os.copy_file_range(src.fileno(), dst.fileno(), left)):
                left -= done
            if left > 0:
                raise OSError(errno.EIO, "ended early")
        except (AttributeError, OSError):      # not here: from the start, by hand
            os.lseek(src.fileno(), 0, os.SEEK_SET)
            os.lseek(dst.fileno(), 0, os.SEEK_SET)
            dst.truncate(0)
            shutil.copyfileobj(src, dst, 1 << 20)
        dst.flush()
        os.fsync(dst.fileno())
        if os.fstat(dst.fileno()).st_size != os.fstat(src.fileno()).st_size:
            raise OSError(errno.EIO, "the copy isn't complete")
    shutil.copystat(source, target)


# What a file system without hard links answers (FAT, some network and FUSE mounts).
_NO_LINKS = (errno.EPERM, errno.EOPNOTSUPP, errno.ENOTSUP, errno.EMLINK, errno.ENOSYS)


def _rename(source: Path, target: Path) -> None:
    """Rename, but never over a file: FileExistsError then. A link refuses a name that was
    taken a moment ago, where looking first and renaming replaces the file."""
    if source.is_dir() and not source.is_symlink():
        os.rename(source, target)              # replaces nothing but an empty folder
        return
    try:
        os.link(source, target, follow_symlinks=False)
    except (NotImplementedError, OSError) as exc:
        if isinstance(exc, OSError) and exc.errno not in _NO_LINKS:
            raise
        if os.path.lexists(target):
            raise FileExistsError(errno.EEXIST, os.strerror(errno.EEXIST), str(target)) from None
        os.rename(source, target)
        return
    _remove_moved(source, target)


def _move(source: Path, target: Path) -> None:
    """Move a file, also between two mounts of a container, where renaming isn't possible.
    Never over another file: FileExistsError then."""
    try:
        _rename(source, target)
        return
    except OSError as exc:
        if exc.errno != errno.EXDEV or source.is_dir():
            raise
    part = target.with_name(f".{os.getpid()}-{threading.get_ident()}.part")
    try:
        _copy(source, part)
        _rename(part, target)
    except BaseException:
        with contextlib.suppress(OSError):
            part.unlink()
        raise
    _remove_moved(source, target)


def _remove_moved(source: Path, target: Path) -> None:
    """Remove *source*, which *target* now has too. When that fails it stays where it was, and
    only there; gone already (the NAS emptied its bin meanwhile), *target* is the only one left."""
    try:
        source.unlink()
    except OSError:
        if os.path.lexists(source):
            target.unlink()
            raise


def _free_name(path: Path) -> Path:
    """*path*, or with a number when something has that name already."""
    free, number = path, 0
    while free.exists() or free.is_symlink():
        number += 1
        free = path.with_name(f"{path.stem} ({number}){path.suffix}")
    return free


def into_recycle_bin(path: Path) -> bool:
    """Move a file into the recycle bin of its share as the NAS does: under its path in the
    share, with the time. False, and nothing done, where there is none or it can't be noted
    where the file came from."""
    found = recycle_bin(path)
    if found is None or path.stat().st_nlink > 1:   # what is noted on a hard link shows on its other names
        return False
    folder, share = found
    inside = path.relative_to(share)
    try:
        os.setxattr(path, RECYCLED_FROM, os.fsencode(str(inside)))
        os.setxattr(path, RECYCLED_AT, str(time.time_ns()).encode())
    except (AttributeError, OSError):          # a file system without attributes, or not our file
        _forget(path)
        return False
    target = folder / inside
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        while True:
            free = _free_name(target)
            try:
                _move(path, free)
                break
            except FileExistsError:            # the other program's server took the name
                if not os.path.lexists(free):
                    raise
    except BaseException:
        _forget(path)
        raise
    return True


def _forget(path: Path) -> None:
    for name in (RECYCLED_FROM, RECYCLED_AT):
        with contextlib.suppress(AttributeError, OSError):
            os.removexattr(path, name)


def _recycled(folder: Path, share: Path, root: Path) -> list[Entry]:
    """What these programs moved to a recycle bin from inside *root*."""
    found = []
    for place, _, names in os.walk(folder):
        for name in names:
            path = Path(place, name)
            try:
                original = share / os.fsdecode(os.getxattr(path, RECYCLED_FROM))
                when = int(os.getxattr(path, RECYCLED_AT)) / 1e9
                size = path.lstat().st_size
                deleted = datetime.fromtimestamp(when).isoformat(timespec="seconds")
            except (AttributeError, OSError, ValueError, OverflowError):
                continue                       # the NAS's own, or not readable
            original = Path(os.path.normpath(original))
            if _inside(original, root):
                found.append(Entry(hashlib.sha1(os.fsencode(str(path))).hexdigest()[:16], original, deleted,
                                   size, False, path, None))
    return found


def entries(root: Path) -> list[Entry]:
    """What lies in the trash and came from inside *root*, newest first."""
    root = root.resolve()
    found = [e for trash, base in trash_folders(root) for e in _entries_in(trash, base, root)]
    if use_recycle_bin:
        found += [e for folder, share in recycle_bins(root) for e in _recycled(folder, share, root)]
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
        try:
            taken = os.path.lexists(entry.original)
            if not taken:
                entry.original.parent.mkdir(parents=True, exist_ok=True)
                _move(entry.files_path, entry.original)
        except OSError as exc:
            # Something may have come there during a long copy.
            taken = isinstance(exc, FileExistsError) and os.path.lexists(entry.original)
            if not taken:
                problems.append(f"{entry.original.name}: {exc.strerror or exc}")
                continue
        if taken:
            problems.append(tr("{name}: something is at {path} again; left in the trash.",
                               name=entry.original.name, path=entry.original))
            continue
        if entry.info_path is None:
            _forget(entry.original)
            restored.append(entry.original)
            continue
        try:
            entry.info_path.unlink()
        except OSError as exc:
            problems.append(tr("{name} is back, but its trash note stayed: {error}", name=entry.original.name,
                               error=exc.strerror or exc))
        restored.append(entry.original)
    return restored, problems


def delete(root: Path, ids: list[str]) -> tuple[int, list[str]]:
    """Delete the chosen entries from the trash for good: (count, problems)."""
    return _delete(_chosen(root, ids))


def _delete(chosen: list[Entry]) -> tuple[int, list[str]]:
    count, problems = 0, []
    for entry in chosen:
        try:
            if entry.folder:
                shutil.rmtree(entry.files_path)
            else:
                entry.files_path.unlink()
            if entry.info_path is not None:
                entry.info_path.unlink()
        except OSError as exc:
            problems.append(f"{entry.original.name}: {exc.strerror or exc}")
            continue
        count += 1
    return count, problems


# --- the automatic clean-up (--trash-days) -----------------------------------------
def parse_days(value: str) -> int:
    """--trash-days: a whole number from 1; ValueError for anything else."""
    days = int(value)
    if not 1 <= days <= 36500:
        raise ValueError(value)
    return days


def _due(entry: Entry, limit: datetime) -> bool:
    """In the trash since before *limit*. Without a date that can be read: never."""
    try:
        return datetime.fromisoformat(entry.deleted).replace(tzinfo=None) < limit
    except ValueError:
        return False


@contextlib.contextmanager
def _locked(trash: Path):
    """One clean-up at a time in this trash folder: the other program's server
    may share it, and a second one waits. A file system without locks does without."""
    fd = None
    try:
        if fcntl is not None:
            with contextlib.suppress(OSError):
                fd = os.open(trash / "info", os.O_RDONLY)
                fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        if fd is not None:
            os.close(fd)


def delete_older(root: Path, days: int, now: datetime | None = None) -> tuple[int, list[str]]:
    """Delete for good what came from inside *root* and has been in the trash
    for more than *days* days: (count, problems). The dates are local time
    without a zone, as the trash's format has them."""
    root = root.resolve()
    limit = (now or datetime.now()) - timedelta(days=days)
    count, problems = 0, []
    for trash, base in trash_folders(root):
        try:
            with _locked(trash):     # listed under the lock: what the other program deleted is gone
                done, failed = _delete([e for e in _entries_in(trash, base, root) if _due(e, limit)])
        except OSError as exc:
            done, failed = 0, [f"{trash}: {exc.strerror or exc}"]
        count += done
        problems += failed
    return count, problems


class AutoEmpty:
    """A server's automatic clean-up, at its start and then once a day, in a
    thread of its own. It doesn't wait for a run to end: a run never reads the
    trash, and only adds files to it that aren't due. *say* gets a line for the log."""

    def __init__(self, root: Path, days: int, say) -> None:
        self.root, self.days, self.say = root, days, say
        self._stop = threading.Event()

    def start(self) -> None:
        threading.Thread(target=self._run, name="trash-clean-up", daemon=True).start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.clean()
            except Exception as exc:     # never the end of the later ones
                self.say(tr("The trash could not be cleaned up: {error}", error=exc))
            self._stop.wait(CLEAN_EVERY)

    def clean(self) -> None:
        count, problems = delete_older(self.root, self.days)
        if count:
            self.say(tr("{files} from the trash for good: there for more than {days}.",
                        files=trn("Deleted {n} file", "Deleted {n} files", count),
                        days=trn("{n} day", "{n} days", self.days)))
        for problem in problems:
            self.say(tr("Still in the trash: {problem}", problem=problem))


def as_json(entry: Entry, root: Path) -> dict:
    """An entry for the page: the original relative to the root."""
    try:
        where = entry.original.relative_to(root.resolve()).as_posix()
    except ValueError:
        where = str(entry.original)
    return {"id": entry.id, "path": where, "name": entry.original.name, "deleted": entry.deleted,
            "size": entry.size, "folder": entry.folder}
