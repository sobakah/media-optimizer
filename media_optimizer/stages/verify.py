"""Check a target directory against the originals.

Every video output is checked in three steps; the first mismatch wins:
  UNREADABLE  ffprobe finds no video stream
  DURATION    runtime deviates beyond duration_tolerance_pct
  PICTURE?    the best PSNR sample stays below visual_psnr_min

Outputs are matched to originals by folder and base name (the container may
differ: an .avi becomes an .mkv), by what the video cache says they were
made from, and else by the modification time, which an output takes from its
original. A match without either is only reported: the file may come from
another video that is gone by now.

A low PSNR is a suspicion, not proof. Without --fix nothing is changed.
--fix deletes the broken outputs and removes their originals from every
video cache in the target tree, so the next run regenerates exactly those;
--run starts that run right away with the list of broken originals.
"""

from __future__ import annotations

import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from pathlib import Path

from .. import cache, files, media, proc, safety, ui
from ..config import RC_INTERRUPTED, RC_OK
from ..journal import journal
from ..runlog import log
from ..ui import StyleUI as S
from .base import Context
from .video import BROKEN_LIST, CACHE_NAME, VideoStage, migrate_name, target_extension
from ..i18n import tr

RC_FINDINGS = 1                         # so a caller can react; not an error
BAD = ("UNREADABLE", "DURATION", "VISUAL")


@dataclass
class Check:
    status: str           # OK, NOSRC, UNREADABLE, DURATION, VISUAL
    out: Path
    src: Path | None
    sure: bool = True     # src is what out was made from


class VerifyStage:
    def __init__(self, ctx: Context, *, keep_dir: Path | None = None, fix: bool = False,
                 run_repair: bool = False):
        self.ctx = ctx
        self.s = ctx.settings
        self.keep_dir = keep_dir
        self.fix = fix
        self.run_repair = run_repair
        assert ctx.output is not None
        self.output: Path = ctx.output
        # Read only for what the outputs were made from.
        self.known = cache.StageCache(self.output / CACHE_NAME, enabled=False, dry_run=True, fingerprint="",
                                      read_only=True)

    def _original(self, out: Path) -> tuple[Path | None, bool]:
        """The video *out* was made from, and whether that is certain."""
        folder = self.ctx.source / out.parent.relative_to(self.output)
        stem = files.stem(out.name)
        # Only videos: a photo or subtitle of the same name (IMG_1234.jpg next
        # to IMG_1234.mp4) reports a runtime of 0.04 s, so the output failed
        # as DURATION and --fix deleted it, possibly the only copy left.
        is_video = files.extension_matcher(self.s.video_extensions, exclude_parts=True)
        try:
            candidates = [p for p in folder.iterdir()
                          if p.is_file() and files.stem(p.name) == stem and is_video(p.name)]
        except OSError:
            return None, False
        made = {p: self.known.made_from(out, p) for p in candidates}
        if certain := [p for p in candidates if made[p]]:
            return certain[0], True
        # One edited since is still the original to compare with, but never a reason to delete.
        candidates = [p for p in candidates if made[p] is not False or self.known.made_from_name(out, p)]
        timed = [p for p in candidates if files.about_same_time(p, out)]
        extension = files.extension(out)
        # Without the time (a target copied without it, a damaged output), one
        # that would get this name: a.webm is no original of a.mp4.
        likely = timed or [p for p in candidates
                           if p.name == out.name or target_extension(p, self.s) == extension]
        likely.sort(key=lambda p: (p.name != out.name, target_extension(p, self.s) != extension, p.name))
        return (likely[0] if likely else None), len(timed) == 1 and made[timed[0]] is not False

    def _check(self, out: Path) -> Check:
        s = self.s
        rel = out.relative_to(self.output)
        src, sure = self._original(out)
        if src is None:
            return Check("NOSRC", out, None)
        if media.probe(out).video_codec is None:
            ui.say("UNREADABLE", S.RED, str(rel), err=True)
            # Nothing can be lost here, so the same name is enough.
            return Check("UNREADABLE", out, src, sure or src.name == out.name)
        duration = media.verify_video(src, out, s.duration_tolerance_pct)
        if not duration.ok:
            src_d = "?" if duration.source is None else f"{duration.source:.2f}"
            out_d = "?" if duration.output is None else f"{duration.output:.2f}"
            ui.say("DURATION", S.RED, "   " + tr("{rel}  (original {source}s, output {output}s, tolerance "
                                                 "{tolerance}%)",
                                                 rel=rel, source=src_d, output=out_d,
                                                 tolerance=f"{s.duration_tolerance_pct:g}"), err=True)
            return Check("DURATION", out, src, sure)
        if s.check_visual:
            # Mirrored below keep_dir: a/v.mp4 and b/v.mp4 overwrote each other's stills.
            keep = self.keep_dir / rel.parent if self.keep_dir is not None else None
            visual = media.verify_visual(src, out, s.visual_psnr_min, s.visual_samples, keep)
            if not visual.ok:
                ui.say("PICTURE?", S.YELLOW, "    " + tr("{rel}  (best {db} dB; samples: {samples})",
                                                         rel=rel, db=visual.best_text,
                                                         samples=visual.samples or tr("none")), err=True)
                return Check("VISUAL", out, src, sure)
        ui.out(f"{S.GREEN}[OK]{S.RESET}       {rel}")
        return Check("OK", out, src)

    def run(self) -> int:
        missing = proc.missing("ffmpeg", "ffprobe")
        if missing:
            ui.say("MISSING", S.RED, tr("Required programs not found: {names}", names=' '.join(missing)), err=True)
            return 1
        if not self.fix or self.ctx.dry_run:
            return self._run()
        # --fix deletes outputs and rewrites caches: not while a run writes
        # to the same target. Taken before the check, so a busy target does
        # not cost a full check first.
        self.lock = safety.RunLock(self.output)
        try:
            self.lock.acquire()
        except safety.Busy as exc:
            ui.say("BUSY", S.RED, str(exc), err=True)
            return 1
        try:
            return self._run()
        finally:
            self.lock.release()

    def _run(self) -> int:
        s, ctx = self.s, self.ctx
        if not s.check_visual and self.keep_dir is not None:
            ui.say("NOTE", S.YELLOW, tr("--keep-samples has no effect without the picture comparison."), err=True)
            self.keep_dir = None
        migrate_name(self.output / ".defekte_videos.txt", self.output / BROKEN_LIST, ctx.dry_run)
        broken_list = self.output / BROKEN_LIST
        self.known.load()

        ui.banner(tr("OUTPUT CHECK (VIDEO)"))
        picture = tr("off")
        if s.check_visual:
            picture = tr("{limit} dB, {n} samples", limit=f"{s.visual_psnr_min:g}", n=s.visual_samples)
            if self.keep_dir:
                picture += tr(", stills -> {keep_dir}", keep_dir=self.keep_dir)
        ui.out("  " + tr("Source: {source}\n  Target: {output}\n  picture check: {picture}, runtime tolerance "
                         "{tolerance}%, {workers} workers",
                         source=ctx.source, output=self.output, picture=picture,
                         tolerance=f"{s.duration_tolerance_pct:g}", workers=s.workers()) + "\n")

        match = files.extension_matcher(s.video_extensions, exclude_parts=True)
        outputs = list(files.find_files(self.output, match, include_hidden=s.include_hidden))
        if not outputs:
            ui.out(tr("No matching video files found in the target directory."))
            return RC_OK
        ui.out("  " + tr("checking {n} file(s)...", n=len(outputs)) + "\n")

        results: list[Check] = []
        pool = ThreadPoolExecutor(max_workers=s.workers(), thread_name_prefix="verify")
        futures = [pool.submit(self._check, out) for out in outputs]
        try:
            for fut in as_completed(futures):
                try:
                    results.append(fut.result())
                except proc.Stopped:
                    pass
        except KeyboardInterrupt:
            with proc.shielded():
                ui.out()
                ui.say("ABORT", S.RED, tr("check stopped, nothing was changed."))
                for fut in futures:
                    fut.cancel()
                proc.stop_all()
                pool.shutdown(wait=True)
            return RC_INTERRUPTED
        pool.shutdown(wait=True)

        count = {k: sum(1 for r in results if r.status == k) for k in ("OK", "VISUAL", "DURATION",
                                                                     "UNREADABLE", "NOSRC")}
        ui.box(tr("RESULT"), [(tr("Fine:"), tr("{n} file(s)", n=count['OK'])),
                          (tr("Picture suspicious:"), tr("{n} file(s)", n=count['VISUAL'])),
                          (tr("Runtime mismatch:"), tr("{n} file(s)", n=count['DURATION'])),
                          (tr("Unreadable:"), tr("{n} file(s)", n=count['UNREADABLE'])),
                          (tr("No original:"), tr("{n} file(s)", n=count['NOSRC']))], S.BLUE)
        if count["NOSRC"]:
            ui.out()
            ui.say("NOTE", S.YELLOW, tr("{n} output(s) without a matching original. They are left\n          untouched, "
                                        "since there is nothing to compare or regenerate.", n=count['NOSRC']))

        bad = [r for r in results if r.status in BAD]
        if not bad:
            ui.out()
            ui.say("DONE", S.GREEN, tr("No broken files found."))
            if not ctx.dry_run:
                broken_list.unlink(missing_ok=True)
            return RC_OK

        unsure = [r for r in bad if not r.sure]
        if self.fix and unsure:
            ui.out()
            ui.say("NOTE", S.YELLOW, tr("{n} file(s) stay: their modification time is not their original's,\n          so "
                                        "they may come from another video. Delete them yourself if they are broken:",
                                        n=len(unsure)))
            for r in unsure:
                ui.out(f"            {r.out}")
            bad = [r for r in bad if r.sure]
            if not bad:
                return RC_FINDINGS
        originals = sorted({str(r.src) for r in bad})
        if ctx.dry_run:
            ui.out(f"\n{S.BOLD}" + tr("{n} broken file(s).{reset} Dry run: nothing was written or deleted.",
                                      n=len(bad), reset=S.RESET))
            if self.fix:
                for r in bad:
                    ui.say("DRY-RUN", S.CYAN, tr("would delete {path}", path=r.out.relative_to(self.output)))
            return RC_FINDINGS
        broken_list.write_text("".join(f"{p}\n" for p in originals), encoding="utf-8",
                               errors="surrogateescape")
        ui.out(f"\n{S.BOLD}" + tr("{n} broken file(s).{reset} List of affected originals: {broken_list}",
                                  n=len(bad), reset=S.RESET, broken_list=broken_list))

        if not self.fix:
            ui.out()
            ui.say("IMPORTANT", S.YELLOW, tr("A low PSNR is a suspicion, not proof. First play back a few\n          of the "
                                             "reported files yourself. Store the compared stills\n          with: "
                                             "--keep-samples /tmp/samples"))
            ui.out("\n" + tr("Nothing changed. Repair only after checking yourself:\n  media-optimizer verify "
                             "{source} {target} --fix --run", source=_q(ctx.source), target=_q(self.output)))
            return RC_FINDINGS

        return self._repair(bad, set(originals), broken_list)

    def _repair(self, bad: list[Check], originals: set[str], broken_list: Path) -> int:
        ctx = self.ctx
        # An older Bash version kept the cache in the source directory and the
        # video stage copies it over once. Copy it first, otherwise that later
        # copy would bring back the entries pruned now.
        cache_file = self.output / CACHE_NAME
        legacy = ctx.source / CACHE_NAME
        if not cache_file.exists() and legacy.is_file():
            try:
                shutil.copy2(legacy, cache_file)
            except OSError:
                pass

        removed = 0
        for r in bad:
            before = journal.snapshot(r.out)
            try:
                r.out.unlink()
            except OSError:
                continue
            journal.removed(r.out, before, how="permanent", reason="broken_output", kept=None)
            removed += 1
            ui.say("DELETED", S.CYAN, str(r.out.relative_to(self.output)))

        # The video stage takes over the caches of earlier runs on subfolders
        # on every run. Prune those too, or the entries removed here would
        # come back from there.
        caches = [cache_file] if cache_file.is_file() else []
        caches += files.find_state_files(self.output, CACHE_NAME, include_hidden=self.s.include_hidden)
        pruned = 0
        for path in caches:
            pruned += cache.prune(path, originals)       # either format, keeps a .bak
        if caches:
            ui.out("\n  " + tr("{removed} output(s) deleted, {pruned} cache entry/entries removed.",
                               removed=removed, pruned=pruned))
            if len(caches) == 1:
                ui.out("  " + tr("Cache backup: {path}.bak", path=caches[0]))
            else:
                ui.out("  " + tr("Cache backups: {path}.bak (and {n} more next to each cache)",
                                 path=caches[0], n=len(caches) - 1))
        else:
            ui.out("\n  " + tr("{n} output(s) deleted. No cache present.", n=removed))
        log.line("verify", f"fix: {removed} output(s) deleted, {pruned} cache entries removed")

        if not self.run_repair:
            ui.out("\n" + tr("Regenerate now with:\n  media-optimizer video {source} {target} --from-list {list}",
                             source=_q(ctx.source), target=_q(self.output), list=_q(broken_list)))
            return RC_OK

        ui.out(f"\n{S.CYAN}▶ " + tr("Regenerating {n} file(s) from the list...", n=len(originals)) + f"{S.RESET}")
        self.lock.release()                 # the video stage takes it itself
        # --from-list instead of a full rerun: only what was reported as
        # broken is repeated, no scan over unrelated files.
        rc = VideoStage(ctx, from_list=str(broken_list)).run()
        if rc == RC_INTERRUPTED:
            return rc
        # Archive the list instead of leaving it: a later --from-list auto
        # would otherwise process a stale selection.
        archive = self.output / f".broken_videos.done-{time.strftime('%Y%m%d-%H%M%S')}.txt"
        try:
            broken_list.rename(archive)
            ui.out("\n  " + tr("List of broken videos archived as {name}", name=archive.name))
        except OSError:
            pass
        ui.out(f"\n{S.BOLD}" + tr("Regeneration finished. Check again with:{reset}\n  media-optimizer verify "
                                  "{source} {target}",
                                  reset=S.RESET, source=_q(ctx.source), target=_q(self.output)))
        return rc


def _q(path) -> str:
    import shlex
    return shlex.quote(str(path))
