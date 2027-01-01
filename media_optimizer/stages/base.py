"""What every stage shares: the run context, per-file results, counters that
survive an interruption, the in-place notice, and the parallel batch runner
used by the image, GIF and clip stages.

The batch runner replaces ``find | xargs -P`` with a thread pool. Workers are
threads because the work happens in the encoder processes; a worker returns
its result instead of appending a token to a shared file, and ends a file
early by raising an ``Outcome`` (Failed, Conflict) instead of relying on
``set -e`` and an EXIT trap. Any other exception is a failure of that file:
the original is kept, because deletion is the last step of a worker.
"""

from __future__ import annotations

import enum
import json
import os
import threading
import time
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Iterator

from .. import cache, files, media, proc, safety, ui
from ..config import RC_FATAL, RC_INTERRUPTED, RC_OK, RC_PARTIAL, Settings
from ..events import events
from ..runlog import log
from ..ui import StyleUI as S
from ..i18n import mark, tr


@dataclass
class Context:
    settings: Settings
    source: Path
    output: Path | None
    dry_run: bool = False
    resuming: bool = False
    legacy_cache: str = "open"    # old-format caches: open, convert, none, done

    @property
    def work_dir(self) -> Path:
        """State, temp and lock files live here: the target directory, or the
        source directory in place. The source is never written in target mode."""
        return self.output if self.output is not None else self.source

    def target_folder(self, src: Path) -> Path:
        if self.output is None:
            return src.parent
        return self.output / src.parent.relative_to(self.source)

    @property
    def delete(self) -> bool:
        return bool(self.settings.delete_original)


class Kind(enum.Enum):
    SUCCESS = "SUCCESS"
    SKIP = "SKIP"
    FAIL = "FAIL"
    DISCARD = "DISCARD"
    COLLISION = "COLLISION"
    DRY = "DRY"
    STOPPED = "STOPPED"     # interrupted, not counted; tried again next run
    CACHED = "CACHED"       # nothing to do according to the cache; counted per scan only


@dataclass
class FileResult:
    kind: Kind
    orig: int = 0
    new: int = 0
    suspect: bool = False
    cache: str | None = None      # outcome to remember: nothing to do next time
    why: str | None = None        # for the events, when it says more than cache (not stored)


@dataclass
class Counters:
    processed: int = 0
    skipped: int = 0
    failed: int = 0
    collision: int = 0
    discarded: int = 0
    suspect: int = 0
    orig_bytes: int = 0
    new_bytes: int = 0
    elapsed: float = 0.0
    dry: int = field(default=0, metadata={"transient": True})

    def add(self, r: FileResult) -> None:
        if r.kind is Kind.SUCCESS:
            self.processed += 1
            self.orig_bytes += r.orig
            self.new_bytes += r.new
        elif r.kind is Kind.SKIP:
            self.skipped += 1
        elif r.kind is Kind.FAIL:
            self.failed += 1
        elif r.kind is Kind.COLLISION:
            self.collision += 1
        elif r.kind is Kind.DISCARD:
            self.discarded += 1
        elif r.kind is Kind.DRY:
            self.dry += 1
        if r.suspect:
            self.suspect += 1

    def save(self, path: Path) -> None:
        data = asdict(self)
        data.pop("dry", None)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    @classmethod
    def load(cls, path: Path) -> "Counters":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            return cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__})
        except (OSError, ValueError, TypeError):
            return cls()


# For the events file: how a file ended (Kind.STOPPED is not reported).
OUTCOMES = {Kind.SUCCESS: "converted", Kind.SKIP: "skipped", Kind.FAIL: "failed", Kind.DISCARD: "discarded",
            Kind.COLLISION: "conflict", Kind.DRY: "dry", Kind.CACHED: "cached"}


# --- defaults that depend on the mode -------------------------------------------------
def apply_mode_defaults(ctx: Context, *, with_rename: bool) -> None:
    """delete_original/rename_inplace that were not chosen follow the mode:
    with a target directory false, in place true. In place that is
    destructive, so a notice shows the values."""
    s = ctx.settings
    if ctx.output is not None:
        if s.delete_original is None:
            s.delete_original = False
        if s.rename_inplace is None:
            s.rename_inplace = False
        return
    if s.delete_original is None:
        s.delete_original = True
    if s.rename_inplace is None:
        s.rename_inplace = True

    title = ui.pad_width(f"  {S.BOLD}" + tr("IN-PLACE MODE: originals will be modified") + S.RESET, ui.BOX_WIDTH)
    ui.out(f"\n{S.YELLOW}╔{'═' * ui.BOX_WIDTH}╗{S.RESET}\n"
           f"{S.YELLOW}║{S.RESET}{title}{S.YELLOW}║{S.RESET}\n"
           f"{S.YELLOW}╚{'═' * ui.BOX_WIDTH}╝{S.RESET}")
    ui.out("  " + tr("No target directory given, so:"))
    ui.out("    " + tr("Move originals to trash  : {bold}{value}", bold=S.BOLD,
                       value=_tf(s.delete_original)) + f"{S.RESET}")
    if with_rename:
        ui.out("    " + tr("Remove _h265 suffix      : {bold}{value}", bold=S.BOLD,
                           value=_tf(s.rename_inplace)) + f"{S.RESET}")
    if s.delete_original:
        ui.out("  " + tr("Originals go to the trash and can be restored from there."))
    ui.out()


def _tf(value) -> str:
    return "true" if value else "false"


def resolve_legacy_caches(ctx: Context) -> None:
    """Announce once per run that old-format video caches are converted; the
    video stage does that under its run lock. A dry run writes nothing."""
    if ctx.legacy_cache not in ("open", "none"):
        return
    if ctx.dry_run or not ctx.settings.use_cache or not ctx.work_dir.is_dir():
        ctx.legacy_cache = "none"
        return
    paths = cache.find_legacy(ctx.work_dir, ctx.settings.include_hidden)
    if not paths:
        ctx.legacy_cache = "none"
        return
    cache.announce_convert(paths)
    ctx.legacy_cache = "convert"


def convert_legacy_caches(ctx: Context) -> None:
    """Carry out a "convert" answer. Call while holding the run lock."""
    resolve_legacy_caches(ctx)          # a cache copied over from the source just now
    if ctx.legacy_cache != "convert":
        return
    for path in cache.find_legacy(ctx.work_dir, ctx.settings.include_hidden):
        try:
            kept, dropped = cache.convert(path)
        except OSError as exc:
            ui.say("CACHE", S.RED, tr("could not convert {path}: {error}", path=path, error=exc.strerror), err=True)
            continue
        ui.say("CACHE", S.CYAN, tr("converted {path}: {kept} entries kept, {dropped} for missing files dropped.",
                                   path=path, kept=kept, dropped=dropped))
    ctx.legacy_cache = "done"


def nonempty(path: Path) -> bool:
    try:
        return path.stat().st_size > 0
    except OSError:
        return False


def surely_from(known: cache.StageCache, src: Path, output: Path, s: Settings) -> bool:
    """Whether *src* may go for good because *output* was made from it. What
    the cache doesn't know has to show the same picture: a name and a time
    can be another file's."""
    made = known.made_from(output, src)
    return made if made is not None else media.same_picture(src, output, s.visual_psnr_min, unsure=False)


# --- the parallel batch stage ----------------------------------------------------------
class BatchStage:
    """Base for the image, GIF and clip stages. Subclasses set the class
    attributes and implement ``prepare``, ``files`` and ``handle``."""

    tag = ""                  # log tag
    stopped = ""              # said when a run is stopped here
    title = ""                # summary box title
    names_discarded = False   # the summary box has that row even for none
    stats_name = ""
    pending_name = ""
    leftovers: list[str] = []      # output extensions whose temp files a hard abort left
    inputs: tuple[str, ...] = ()   # source extensions
    dry_noun = mark("file(s)")
    cache_name = ""
    cache_settings: tuple[str, ...] = ()      # the settings a cached outcome depends on

    def __init__(self, ctx: Context):
        self.ctx = ctx
        self.s = ctx.settings
        self.counters = Counters()
        self.cache = cache.StageCache(ctx.work_dir / self.cache_name, enabled=False, dry_run=True,
                                      fingerprint="")
        self.trash = safety.Trash(None if ctx.dry_run else ctx.work_dir / self.pending_name,
                                  force=self.s.force_delete, outputs=self._outputs)
        self.started = time.monotonic()
        self.names: dict[tuple[Path, str], threading.Lock] = {}
        self.names_lock = threading.Lock()

    def _outputs(self, src: Path) -> list[Path]:
        """What a queued original has become (safety.Trash)."""
        try:
            named = files.outputs_of(src, self.ctx.target_folder(src), self.leftovers)
        except ValueError:                        # not below this source
            return []
        return [p for p in named if surely_from(self.cache, src, p, self.s)]

    # subclass hooks
    def prepare(self) -> int | None:
        """Tool checks and announcements; return an exit code to stop."""
        return None

    def files(self) -> Iterator[Path]:
        raise NotImplementedError

    def handle(self, src: Path) -> FileResult:
        raise NotImplementedError

    def summary_rows(self) -> list:
        c = self.counters
        rows = [(tr("Total runtime:"), ui.format_duration(c.elapsed)),
                (tr("Converted:"), tr("{n} file(s)", n=c.processed))]
        if self.cache.hits:
            rows.append((tr("Cache (this scan):"), tr("{n} file(s)", n=self.cache.hits)))
        rows.append((tr("Skipped:"), tr("{n} file(s)", n=c.skipped)))
        if c.discarded or self.names_discarded:
            rows.append((tr("Discarded (larger):"), tr("{n} file(s)", n=c.discarded)))
        if c.suspect:
            rows.append((tr("Picture suspicious:"), tr("{n} file(s)", n=c.suspect)))
        if c.collision:
            rows.append((tr("Name conflict:"), tr("{n} file(s)", n=c.collision)))
        rows.append((tr("Failed:"), tr("{n} file(s)", n=c.failed)))
        return rows

    # shared helpers for workers
    def _one_per_name(self, src: Path) -> threading.Lock:
        """photo.jpg and photo.png are after the same output name: one at a
        time, so the second sees what the first wrote."""
        with self.names_lock:
            return self.names.setdefault((src.parent, files.stem(src.name)), threading.Lock())

    def _is_output(self, src: Path, dest: Path) -> bool:
        """Whether dest was made from src: as the cache has it, else by the
        time, unless another source of that name has the same."""
        known = self.cache.made_from(dest, src)
        return known if known is not None else media.same_time(src, dest) and not self._shares_time(src)

    def _shares_time(self, src: Path) -> bool:
        """foo.jpg and foo.png saved at the same moment: an output's time
        doesn't tell whose it is."""
        stem = files.stem(src.name)
        others = {src.with_name(f"{stem}.{e}") for ext in self.inputs for e in (ext, ext.upper())} - {src}
        return any(media.same_time(src, p) and not p.samefile(src) for p in others)

    def output_name(self, src: Path, folder: Path, stem: str, ext: str) -> Path | None:
        """Where src's output goes: its own name, or the next numbered one
        when a different picture has that name. None when one of them is src's
        output already or shows the same, so src stays as it is."""
        first = dest = folder / f"{stem}.{ext}"
        number = 0
        while nonempty(dest):
            if self._is_output(src, dest) or media.same_picture(src, dest, self.s.visual_psnr_min, unsure=True):
                return None
            number += 1
            dest = folder / f"{stem}_{number}.{ext}"
        if number:
            ui.say("NAME", S.CYAN, tr("'{name}' is a different picture: '{name2}' -> '{result}'",
                                      name=first.name, name2=src.name, result=dest.name))
        return dest

    def fail(self, src: Path, reason: str) -> FileResult:
        log.file(self.tag, "ERROR", src)
        ui.say("ERROR", S.RED, tr("{reason}: '{name}' (original kept)", reason=reason, name=src.name), err=True)
        return FileResult(Kind.FAIL)

    def conflict(self, src: Path, message: str) -> FileResult:
        log.file(self.tag, "CONFLICT", src)
        ui.say("CONFLICT", S.YELLOW, tr("'{name}': {message}, original kept.", name=src.name, message=message),
                                        err=True)
        return FileResult(Kind.COLLISION)

    def remove_original(self, src: Path, kept: Path) -> None:
        """Only ever called after the output kept is verified and in place."""
        if self.ctx.delete:
            self.trash.remove(src, kept)

    # the run
    def _guarded(self, src: Path) -> tuple[FileResult, str | None]:
        result, missing = self._guarded_handle(src)
        if result.kind is not Kind.STOPPED:
            events.done(self.tag, src, OUTCOMES[result.kind], result.why or result.cache)
        return result, missing

    def _guarded_handle(self, src: Path) -> tuple[FileResult, str | None]:
        try:
            known = self.cache.lookup(src)
            if known is not None:
                return FileResult(Kind.CACHED, why=known), None
            with self._one_per_name(src):
                result = self.handle(src)
            if result.cache and result.kind is not Kind.FAIL:
                self.cache.add(src, result.cache)
            return result, None
        except proc.Stopped:
            return FileResult(Kind.STOPPED), None
        except proc.ToolMissing as exc:
            self.fail(src, tr("conversion failed"))
            return FileResult(Kind.FAIL), exc.tool
        except safety.Failed as exc:
            return self.fail(src, str(exc)), None
        except safety.Conflict as exc:
            return self.conflict(src, str(exc)), None
        except Exception as exc:  # noqa: BLE001 - any bug ends this file, keeps the original
            return self.fail(src, tr("unexpected error ({kind}: {error})",
                                     kind=type(exc).__name__, error=exc)), None

    def run(self) -> int:
        ctx = self.ctx
        rc = self.prepare()
        if rc is not None:
            return rc
        lock = safety.RunLock(ctx.work_dir)
        if not ctx.dry_run:
            try:
                lock.acquire()
            except safety.Busy as exc:
                ui.say("BUSY", S.RED, str(exc), err=True)
                return 1
            safety.cleanup_leftovers(ctx.work_dir, self.leftovers)
        try:
            return self._run_locked()
        finally:
            lock.release()

    def _run_locked(self) -> int:
        ctx = self.ctx
        stats = ctx.work_dir / self.stats_name
        if ctx.resuming and stats.is_file():
            self.counters = Counters.load(stats)
        elif not ctx.dry_run:
            stats.unlink(missing_ok=True)
        previous = self.counters.elapsed
        s = self.s
        self.cache = cache.StageCache(ctx.work_dir / self.cache_name, enabled=s.use_cache,
                                      dry_run=ctx.dry_run, fingerprint=cache.fingerprint(s, self.cache_settings),
                                      record=s.cache_write)
        self.cache.load()
        self.cache.merge_subfolders(ctx.work_dir, ctx.source, s.include_hidden)
        self.cache.relocate(ctx.source, self.files)
        if not s.use_cache:
            ui.say("CACHE", S.CYAN, tr("Ignored for this run: every file is checked again."))
        elif not s.cache_write:
            ui.say("CACHE", S.CYAN, tr("This run's results are not remembered."))

        interrupted = False
        fatal: str | None = None
        workers = self.s.workers()
        pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix=self.tag)
        pending: set = set()
        try:
            paths = iter(self.files())
            exhausted = False
            while True:
                while not exhausted and fatal is None and len(pending) < workers * 2:
                    try:
                        src = next(paths)
                    except StopIteration:
                        exhausted = True
                        break
                    pending.add(pool.submit(self._guarded, src))
                if not pending:
                    break
                done, pending = wait(pending, timeout=0.5, return_when=FIRST_COMPLETED)
                for fut in done:
                    result, missing_tool = fut.result()
                    self.counters.add(result)
                    if missing_tool and fatal is None:
                        fatal = missing_tool
                        ui.say("FATAL", S.RED, tr("{tool} not found. Aborting the batch.",
                                                  tool=missing_tool), err=True)
        except KeyboardInterrupt:
            interrupted = True
            with proc.shielded():
                ui.out()
                ui.say("ABORT", S.RED, tr(self.stopped))
                proc.stop_all()
                for fut in pending:
                    result, _ = fut.result()
                    self.counters.add(result)
        finally:
            pool.shutdown(wait=True)

        self.counters.elapsed = previous + time.monotonic() - self.started
        if interrupted:
            with proc.shielded():
                if not ctx.dry_run:
                    self.counters.save(stats)
                self.trash.resolve()
            return RC_INTERRUPTED

        if not ctx.dry_run:
            stats.unlink(missing_ok=True)
        if ctx.dry_run:
            ui.out()
            ui.say("DRY-RUN", S.CYAN, tr("{n} {files} would be converted, {skipped} skipped.",
                                         n=self.counters.dry, files=tr(self.dry_noun), skipped=self.counters.skipped))
            return RC_OK
        if fatal:
            ui.out()
            ui.say("ABORT", S.RED, tr("Batch stopped: a required encoder is missing."), err=True)
        self.print_summary()
        self.trash.resolve()
        if fatal:
            return RC_FATAL
        return RC_PARTIAL if self.counters.failed else RC_OK

    def print_summary(self) -> None:
        c = self.counters
        footer = []
        if c.processed and c.orig_bytes:
            saved = c.orig_bytes - c.new_bytes
            pct = ui.pct_change(c.orig_bytes, c.new_bytes)
            footer = [(tr("Size before:"), ui.format_bytes(c.orig_bytes)),
                      (tr("Size after:"), ui.format_bytes(c.new_bytes))]
            if saved > 0:
                footer.append((tr("Total saved:"), f"-{ui.format_bytes(saved)} ({pct}%)", S.GREEN))
            else:
                footer.append((tr("Increase:"), f"+{ui.format_bytes(-saved)} (+{pct}%)", S.YELLOW))
        ui.box(tr(self.title), self.summary_rows(), S.BLUE, footer=footer or None)
        log.line(self.tag, f"summary: {c.processed} converted, {c.skipped} skipped, "
                           f"{c.discarded} discarded, {c.failed} failed, "
                           f"{ui.format_bytes(c.orig_bytes)} -> {ui.format_bytes(c.new_bytes)}")


def verify_image(path: Path, deep: bool) -> bool:
    """Light: not empty. Deep: a full decode (djxl / webpinfo)."""
    try:
        if path.stat().st_size == 0:
            return False
    except OSError:
        return False
    if not deep:
        return True
    ext = path.suffix.lower()
    import tempfile

    if ext == ".jxl" and proc.which("djxl"):
        with tempfile.TemporaryDirectory(prefix="mo_verify_") as tmp:
            # PAM takes grey and transparency too; PPM refused a sound grey picture.
            return proc.run(["djxl", str(path), os.path.join(tmp, "out.pam")]).ok
    if ext == ".webp" and proc.which("webpinfo"):
        return proc.run(["webpinfo", "-quiet", str(path)]).ok
    return True
