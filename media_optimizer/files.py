"""Finding source files and telling what they really are.

``find_files`` is the one scanner every stage and the orchestrator's counts
use, so they always see the same files:

- Trash and NAS system folders are always skipped (.Trash, .Trash-<uid>,
  $RECYCLE.BIN, @eaDir, #recycle, #snapshot, System Volume Information,
  lost+found). Converting a trashed file would resurrect it elsewhere.
- AppleDouble files (``._name``) are always skipped; they only look like
  images.
- Other hidden files and folders are skipped unless include_hidden is set.
- Only regular files count, symlinks are not followed (like ``find -type f``).
- An unreadable folder is reported and skipped; it never fails the batch.

``source_files`` adds the folder choice of the settings (``subfolders``,
``exclude_folders``), or the single files chosen instead (``Chosen``); every
scan of the source goes through it.

The real type comes from the first bytes of the file, never from the
extension: cjxl and cwebp detect the format by content, so a PNG named .jpg
would otherwise get the JPEG settings, which for cjxl means lossy.
"""

from __future__ import annotations

import fnmatch
import os
import re
import struct
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .i18n import tr

SYSTEM_DIRS = (".Trash", ".Trash-*", "$RECYCLE.BIN", "@eaDir", "#recycle", "#snapshot",
               "System Volume Information", "lost+found")


def _skip_dir(name: str, include_hidden: bool) -> bool:
    if any(fnmatch.fnmatchcase(name, pattern) for pattern in SYSTEM_DIRS):
        return True
    return name.startswith(".") and not include_hidden


def _walk(root: Path, include_hidden: bool, maxdepth: int | None, report,
          skip: frozenset[str] = frozenset()) -> Iterator[os.DirEntry]:
    """Regular files below root, depth-first, entries sorted by name so runs
    are reproducible. The root itself is never filtered, so a hidden source
    folder works. The files of folders in *skip* (relative, "/"-separated,
    "." = root) are left out; their subfolders are still walked."""
    stack: list[tuple[Path, int]] = [(root, 1)]
    while stack:
        folder, depth = stack.pop()
        own_files = not skip or relative_folder(folder, root) not in skip
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except OSError as exc:
            if report:
                print(tr("cannot read folder '{folder}': {error}", folder=folder, error=exc.strerror), file=sys.stderr)
            continue
        subdirs = []
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    if (maxdepth is None or depth < maxdepth) and not _skip_dir(entry.name, include_hidden):
                        subdirs.append(Path(entry.path))
                elif own_files and entry.is_file(follow_symlinks=False):
                    yield entry
            except OSError:
                continue
        stack.extend((d, depth + 1) for d in reversed(subdirs))


def relative_folder(folder: Path, root: Path) -> str:
    """A folder relative to root in "/" form; "." for root itself."""
    return Path(os.path.relpath(folder, root)).as_posix()


def normalize_folder(text: str) -> str:
    """An exclude_folders entry in the form relative_folder returns:
    "./a//b/" -> "a/b", "" or "/" -> "."."""
    parts = [p for p in text.replace(os.sep, "/").split("/") if p not in ("", ".")]
    return "/".join(parts) or "."


def find_files(root: Path, match: Callable[[str], bool], *, include_hidden: bool = False,
               maxdepth: int | None = None, report: bool = True,
               skip_folders: frozenset[str] = frozenset()) -> Iterator[Path]:
    for entry in _walk(root, include_hidden, maxdepth, report, skip_folders):
        name = entry.name
        if name.startswith("._") or (name.startswith(".") and not include_hidden):
            continue
        if match(name):
            yield Path(entry.path)


def find_state_files(root: Path, name: str, *, include_hidden: bool = False) -> list[Path]:
    """State files called ``name`` in subfolders of root (not root itself).
    Hidden by nature, so they are matched by name; the folder rules are the
    same as for find_files, so a cache in the trash is never picked up."""
    out = []
    for entry in _walk(root, include_hidden, None, report=False):
        path = Path(entry.path)
        if entry.name == name and path.parent != root:
            out.append(path)
    return out


# Our temp files: the target name, ".part.<pid>.<random>." and the target's
# extension again (safety.Claim.temp; the Bash version used a decimal random
# part). Matched exactly: "*.part.*" also took "Movie.part.1.mp4" or
# "archive.part.01.rar", and the cleanup deleted them.
_TEMP_NAME = re.compile(r".+\.([^./]+)\.part\.\d+\.[0-9A-Za-z]+\.\1")


def is_temp_name(name: str) -> bool:
    return _TEMP_NAME.fullmatch(name) is not None


def extension_matcher(extensions, *, exclude_parts: bool = False) -> Callable[[str], bool]:
    """Case-insensitive match on the extension. exclude_parts leaves out our
    own temp files (``x.mp4.part.<pid>.<random>.mp4``)."""
    wanted = {e.lower().lstrip(".") for e in extensions}

    def match(name: str) -> bool:
        if exclude_parts and is_temp_name(name):
            return False
        ext = name.rsplit(".", 1)[-1].lower() if "." in name else ""
        return ext in wanted

    return match


def source_files(root: Path, match: Callable[[str], bool], settings, *,
                 report: bool = True) -> Iterator[Path]:
    """find_files with the folder choice of the settings: subfolders
    "exclude" scans only root, exclude_folders leaves those folders' own
    files out. "ask" that was not answered (no terminal, a resumed run of an
    older version) counts as include. Files chosen one by one
    (settings.chosen_files) replace the folder choice."""
    chosen = settings.chosen_files
    if chosen is not None:
        return (path for path in find_files(root, match, include_hidden=settings.include_hidden, report=report)
                if path in chosen)
    maxdepth = 1 if settings.subfolders == "exclude" else None
    skip = frozenset(normalize_folder(f) for f in settings.exclude_folders)
    return find_files(root, match, include_hidden=settings.include_hidden, maxdepth=maxdepth,
                      report=report, skip_folders=skip)


class Chosen:
    """The single files a run covers (--files-from; the page's choice), by
    their path in the source folder. A file the run renames keeps its place:
    a later stage would not find it otherwise."""

    def __init__(self, source: Path, paths: Iterable[str]) -> None:
        self.source = source
        self._paths = {os.path.normpath(p) for p in paths}
        self._lock = threading.Lock()

    def __contains__(self, path: Path) -> bool:
        return os.path.relpath(path, self.source) in self._paths

    def __len__(self) -> int:
        return len(self._paths)

    def paths(self) -> list[str]:
        with self._lock:
            return sorted(self._paths)

    def renamed(self, old: Path, new: Path) -> None:
        with self._lock:
            if old in self:
                self._paths.add(os.path.relpath(new, self.source))


def read_paths(list_file: Path) -> list[str]:
    """The paths in a list: one per line, lines with # left out, or all
    separated by NUL characters (find -print0), for names with a line break."""
    text = os.fsdecode(list_file.read_bytes())
    if "\0" in text:
        return [p for p in text.split("\0") if p]
    lines = (line.removesuffix("\r") for line in text.split("\n"))
    return [line for line in lines if line.strip() and not line.startswith("#")]


def choose(source: Path, paths: Iterable[str], settings) -> tuple[Chosen, list[tuple[str, str]]]:
    """The listed files as a Chosen, and the lines no stage will take with the
    reason. Paths are absolute or relative to *source*; an absolute one may
    reach the folder another way (a symlink)."""
    wanted = extension_matcher(["jpg", "jpeg", "png", "gif", *settings.video_extensions], exclude_parts=True)
    real_source = os.path.realpath(source)
    good, problems = [], []
    for line in paths:
        path = source / line
        rel = os.path.normpath(os.path.join(os.path.relpath(os.path.realpath(path.parent), real_source), path.name))
        parts = Path(rel).parts
        if rel.startswith(".." + os.sep):
            problem = tr("not inside the source folder")
        elif path.is_symlink() or not path.is_file():
            problem = tr("no such file")
        elif any(_skip_dir(part, settings.include_hidden) for part in parts[:-1]) or parts[-1].startswith("._") or (
                parts[-1].startswith(".") and not settings.include_hidden):
            problem = tr("hidden, or in a folder that is always skipped")
        elif not wanted(parts[-1]):
            problem = tr("not a picture, GIF or video this converts")
        else:
            good.append(rel)
            continue
        problems.append((line, problem))
    return Chosen(source, good), problems


def count(root: Path, match, settings) -> int:
    return sum(1 for _ in source_files(root, match, settings, report=False))


# Never offered as the source: started from a launcher, the working directory
# is the home folder, and Enter at every question would convert all of it.
# Same rule as keepbest.
SYSTEM_FOLDERS = {"/bin", "/boot", "/dev", "/etc", "/lib", "/lib32", "/lib64", "/opt", "/proc", "/run",
                  "/sbin", "/srv", "/sys", "/usr", "/var"}


def protected_folder(path: Path) -> bool:
    """The home folder, a folder above it, the root folder or a system folder.
    Compared with symlinks resolved (Fedora Atomic: /home -> /var/home)."""
    path = path.resolve()
    homes = {Path.home(), Path.home().resolve()}
    if path in homes or any(path in h.parents for h in homes):
        return True
    return path == Path(path.anchor) or path.as_posix() in SYSTEM_FOLDERS


def suggested_source() -> str:
    """The working directory as the preset for the source question, "" when
    it is protected or gone. As the shell shows it ($PWD), so a folder
    reached through a symlink keeps that path."""
    try:
        cwd = os.getcwd()
    except OSError:
        return ""
    pwd = os.environ.get("PWD", "")
    if pwd and os.path.isabs(pwd) and os.path.realpath(pwd) == os.path.realpath(cwd):
        cwd = pwd
    return "" if protected_folder(Path(cwd)) else cwd


# --- names -----------------------------------------------------------------------
def stem(name: str) -> str:
    """Name without the last extension; '.png' stays '.png' instead of ''."""
    s = name.rsplit(".", 1)[0] if "." in name else name
    return s or name


def extension(path: Path) -> str:
    ext = path.suffix.lower().lstrip(".")
    return "jpg" if ext == "jpeg" else ext


def unique_name(folder: Path, base: str, ext: str) -> Path:
    """First free ``base[_n].ext`` in folder."""
    candidate = folder / f"{base}.{ext}"
    n = 1
    while candidate.exists() or candidate.is_symlink():
        candidate = folder / f"{base}_{n}.{ext}"
        n += 1
    return candidate


def target_folder(src: Path, source_dir: Path, output_dir: Path | None) -> Path:
    """Where the output of src goes: mirrored below output_dir, or next to
    the source in place."""
    if output_dir is None:
        return src.parent
    return output_dir / src.parent.relative_to(source_dir)


# --- real file type ------------------------------------------------------------------
_JXL_CONTAINER = b"\x00\x00\x00\x0cJXL \r\n\x87\n"
# ISO base media brands that are not plain video.
_NOT_MP4_BRANDS = {b"avif", b"avis", b"MA1A", b"MA1B", b"heic", b"heix", b"heim", b"heis", b"mif1",
                   b"msf1", b"qt  ", b"crx "}


def real_type(path: Path) -> str:
    """'jpg', 'png', 'webp', 'jxl', 'gif', 'mp4', or '' when unknown."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(32)
    except OSError:
        return ""
    if head.startswith(b"\xff\xd8\xff"):
        return "jpg"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "png"
    if head[:6] in (b"GIF87a", b"GIF89a"):
        return "gif"
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "webp"
    if head.startswith(b"\xff\x0a") or head.startswith(_JXL_CONTAINER):
        return "jxl"
    if head[4:8] == b"ftyp" and len(head) >= 12 and head[8:12] not in _NOT_MP4_BRANDS:
        return "mp4"
    return ""


def png_bit_depth(path: Path) -> int | None:
    """Bits per channel (or per palette index) from the PNG header."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(25)
    except OSError:
        return None
    if len(head) < 25 or not head.startswith(b"\x89PNG\r\n\x1a\n") or head[12:16] != b"IHDR":
        return None
    return head[24]


MTIME_TOLERANCE_NS = 2_000_000_000      # FAT keeps even seconds


def about_same_time(a: Path, b: Path) -> bool:
    """An output takes its original's modification time (safety.commit), so
    with the name it tells the two belong together, and that the original
    hasn't changed since."""
    try:
        return abs(a.stat().st_mtime_ns - b.stat().st_mtime_ns) <= MTIME_TOLERANCE_NS
    except OSError:
        return False


def outputs_of(src: Path, folder: Path, extensions: Iterable[str], suffix: str = "") -> list[Path]:
    """The files in *folder* that can be *src*'s output by name, number
    ("photo_1.jxl"), modification time and one of *extensions*."""
    named = re.compile(re.escape(stem(src.name) + suffix) + r"(_\d+)?")
    try:
        return sorted(p for p in folder.iterdir()
                      if named.fullmatch(stem(p.name)) and extension(p) in extensions and p != src
                      and p.is_file() and p.stat().st_size > 0 and about_same_time(src, p))
    except OSError:
        return []


def animated_png(path: Path) -> bool:
    """Whether a PNG has more than one frame (APNG): an acTL chunk before the
    picture's data says how many."""
    try:
        with open(path, "rb") as fh:
            if fh.read(8) != b"\x89PNG\r\n\x1a\n":
                return False
            while len(head := fh.read(8)) == 8 and head[4:] not in (b"IDAT", b"IEND"):
                size = int.from_bytes(head[:4], "big")
                if head[4:] == b"acTL":
                    return int.from_bytes(fh.read(4), "big") > 1
                fh.seek(size + 4, 1)
    except OSError:
        pass
    return False


# A video's first box: its size (small), "ftyp" and a brand.
_VIDEO_START = re.compile(rb"\0\0\0[\x08-\x80]ftyp[0-9A-Za-z]{3}")


def motion_photo(path: Path) -> bool:
    """Whether a JPEG has a video behind the picture, as phones store the
    moment around it (Motion Photo)."""
    try:
        return _VIDEO_START.search(path.read_bytes()) is not None
    except OSError:
        return False


WEBP_ANIMATION = 0x02            # in the VP8X chunk's flags


@dataclass
class WebpFrame:
    duration: int                # milliseconds
    lossless: bool


@dataclass
class WebpContainer:
    """What the RIFF chunks say, without decoding a picture."""
    flagged: bool = False        # labelled animated
    frames: list[WebpFrame] = field(default_factory=list)
    metadata: bool = False       # EXIF or XMP
    damaged: bool = False        # a chunk runs past the end of the file


def read_webp(path: Path) -> WebpContainer | None:
    """None for a file that isn't a WebP."""
    with open(path, "rb") as fh:
        head = fh.read(12)
        if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WEBP":
            return None
        end = struct.unpack("<I", head[4:8])[0] + 8
        info = WebpContainer()
        pos = 12
        while pos + 8 <= end:
            fh.seek(pos)
            chunk = fh.read(8)
            if len(chunk) < 8:
                info.damaged = True
                break
            size = struct.unpack("<I", chunk[4:8])[0]
            if pos + 8 + size > end:
                info.damaged = True
                break
            kind = chunk[:4]
            if kind == b"VP8X":
                info.flagged = bool(fh.read(1)[0] & WEBP_ANIMATION) if size else False
            elif kind == b"ANMF":
                # 16 bytes of header, then VP8 or VP8L, in lossy frames maybe after an ALPH chunk.
                start = fh.read(min(size, 24))
                coded = start[16:20]
                if coded == b"ALPH":
                    alpha = int.from_bytes(start[20:24], "little")
                    fh.seek(pos + 8 + 24 + alpha + (alpha & 1))
                    coded = fh.read(4)
                info.frames.append(WebpFrame(int.from_bytes(start[12:15], "little"), coded == b"VP8L"))
            elif kind in (b"EXIF", b"XMP "):
                info.metadata = True
            pos += 8 + size + (size & 1)
        return info


def gif_size(path: Path) -> tuple[int, int] | None:
    """The logical screen from the GIF header, without decoding."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(10)
    except OSError:
        return None
    if head[:6] not in (b"GIF87a", b"GIF89a"):
        return None
    return int.from_bytes(head[6:8], "little"), int.from_bytes(head[8:10], "little")


def gif_width(path: Path) -> int | None:
    size = gif_size(path)
    return size[0] if size else None


def gif_complete(path: Path) -> bool:
    """Whether a GIF's blocks reach its end mark. ffmpeg takes one cut off
    between two frames for a shorter GIF, without a word."""
    def skip_blocks(fh) -> bool:
        while size := fh.read(1):
            if size == b"\0":
                return True
            fh.seek(size[0], 1)
        return False

    def colours(flags: int) -> int:
        return 3 << (flags & 7) + 1 if flags & 0x80 else 0

    try:
        with open(path, "rb") as fh:
            head = fh.read(13)
            if len(head) < 13:
                return False
            fh.seek(colours(head[10]), 1)
            while True:
                kind = fh.read(1)
                if kind == b";":
                    return True
                if kind == b"!":
                    fh.seek(1, 1)
                elif kind == b"," and len(image := fh.read(9)) == 9:
                    fh.seek(colours(image[8]) + 1, 1)
                else:
                    return False
                if not skip_blocks(fh):
                    return False
    except OSError:
        return False


def describe(path: Path) -> str:
    """A short description of unknown content for messages."""
    kind = real_type(path)
    if kind:
        return kind.upper()
    try:
        size = path.stat().st_size
    except OSError:
        return tr("unreadable")
    return tr("empty file") if size == 0 else tr("unknown content")


@dataclass
class JpegInfo:
    components: int        # 1 grey, 3 YCbCr/RGB, 4 CMYK/YCCK
    precision: int         # bits per sample: 8, or 12
    arithmetic: bool       # arithmetic-coded instead of Huffman
    progressive: bool


# SOF markers: C0-C3, C5-C7, C9-CB, CD-CF. C9-CB and CD-CF are arithmetic.
_SOF = {0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF}


def decodes(path: Path) -> bool:
    """Pillow reads the whole picture: a truncated file does not pass."""
    from PIL import Image

    try:
        with Image.open(path) as im:
            im.load()
    except (OSError, ValueError, SyntaxError):
        return False
    return True


def jpeg_info(path: Path) -> JpegInfo | None:
    """Reads the frame header of a JPEG. None when there is none, e.g. a file
    that ends before it. Replaces ``file``'s "components 4" for CMYK."""
    try:
        with open(path, "rb") as fh:
            if fh.read(2) != b"\xff\xd8":
                return None
            while True:
                byte = fh.read(1)
                if byte != b"\xff":             # every marker starts with 0xFF
                    return None
                while byte == b"\xff":          # fill bytes before the marker code
                    byte = fh.read(1)
                if not byte:
                    return None
                marker = byte[0]
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    continue                    # markers without a length
                if marker in (0xD9, 0xDA):      # the end, or image data before any frame header
                    return None
                raw = fh.read(2)
                if len(raw) < 2:
                    return None
                length = struct.unpack(">H", raw)[0]
                if marker in _SOF:
                    data = fh.read(6)
                    if len(data) < 6:
                        return None
                    return JpegInfo(components=data[5], precision=data[0],
                                    arithmetic=marker >= 0xC9,
                                    progressive=marker in (0xC2, 0xC6, 0xCA, 0xCE))
                fh.seek(length - 2, os.SEEK_CUR)
    except OSError:
        return None
