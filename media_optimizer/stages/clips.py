"""Short, silent clips -> looping animations: AVIF, or WebP with clip_format webp.

The command is "clips", not "avif", since the format is a setting.

A video is selected only if all criteria match: codec in clip_source_codecs,
runtime below clip_max_seconds, no audio track (neither format can store
sound; clip_require_silent false converts anyway and drops the audio).

Which format, measured with glycin 2.1.5 (the loader behind GNOME's image
viewer and the file manager's thumbnails): animated WebP, GIF and APNG play;
animated AVIF and animated JPEG XL show their first frame only. glycin 2.2.2
plays AVIF too.
Browsers play both. Sizes against an H.264 source of the same clip: AVIF
CRF 32 12-106 %, WebP quality 50 32-144 % (smaller only for noisy,
high-bitrate sources such as phone footage). So with discard_if_larger many
WebP results are discarded; --keep-larger keeps them for compatibility.

INVARIANTS
  - A result larger than the original gets at most one more attempt (AVIF:
    CRF + avif_crf_retry, off by default, WebP: quality - clip_webp_quality_retry)
    before it is discarded.
  - A damaged source is never replaced: ffmpeg exits with 0 for one and
    writes what it could read, so its messages and the runtime are checked.
  - The picture is compared with the source before the original is touched.
    A suspicious result is kept, but its original is never deleted.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path
from typing import Iterator

from .. import files, media, proc, safety, ui
from ..journal import journal
from ..runlog import log
from ..ui import StyleUI as S
from .base import BatchStage, FileResult, Kind, nonempty
from ..i18n import mark, tr


def selected(info: media.MediaInfo, s) -> bool:
    """Whether the clip stage takes this video (see the module docstring)."""
    if info.video_codec not in s.clip_source_codecs:
        return False
    if info.duration is None or not info.duration < s.clip_max_seconds:
        return False
    if info.video_tracks > 1:              # the result could hold only one of them
        return False
    return not (s.clip_require_silent and info.has_audio)


def why_not(info: media.MediaInfo, s) -> str:
    """Why selected() said no, for the page: "tracks", "codec", "long",
    "sound", or "long+sound"."""
    if info.video_tracks > 1:
        return "clip-tracks"
    reasons = []
    if info.video_codec not in s.clip_source_codecs:
        reasons.append("codec")
    if info.duration is None or not info.duration < s.clip_max_seconds:
        reasons.append("long")
    if s.clip_require_silent and info.has_audio:
        reasons.append("sound")
    return "clip-" + "+".join(reasons)


class ClipStage(BatchStage):
    tag = "clips"
    stopped = mark("Short clip conversion stopped.")
    stats_name = ".clip_stats.json"
    pending_name = ".clip_pending_deletes.txt"
    leftovers = ["avif", "webp"]
    dry_noun = mark("video(s)")
    cache_name = ".clip_cache.txt"
    cache_settings = ("clip_format", "clip_max_seconds", "clip_require_silent", "clip_source_codecs",
                      "clip_webp_quality", "clip_webp_quality_retry", "avif_crf", "avif_crf_retry",
                      "avif_preset", "avif_pix_fmt", "discard_if_larger")

    @property
    def inputs(self) -> tuple[str, ...]:          # type: ignore[override]
        return tuple(self.s.video_extensions)

    @property
    def ext(self) -> str:
        return self.s.clip_format

    @property
    def title(self) -> str:          # type: ignore[override]
        return mark("AVIF SUMMARY") if self.ext == "avif" else mark("WEBP SUMMARY")

    def prepare(self) -> int | None:
        s = self.s
        missing = proc.missing("ffmpeg", "ffprobe")
        if missing:
            ui.say("MISSING", S.RED, tr("Required programs not found: {names}", names=' '.join(missing)), err=True)
            return 1
        if self.ext == "webp":
            if not media.has_encoder("libwebp_anim"):
                ui.say("MISSING", S.RED, tr("ffmpeg has no libwebp_anim encoder for clip_format webp."), err=True)
                return 1
            # ffmpeg cannot decode animated WebP; the picture check needs Pillow.
            if s.verify_visual and importlib.util.find_spec("PIL") is None:
                ui.say("MISSING", S.RED, tr("clip_format webp needs Pillow for the picture check (pip install "
                                            "Pillow), or --no-verify."), err=True)
                return 1
            ui.say("CLIPS", S.CYAN, tr("format: animated WebP, quality {quality}",
                                       quality=s.clip_webp_quality))
        else:
            enc = media.av1_encoder()
            if enc is None:
                ui.say("MISSING", S.RED, tr("No AV1 encoder (libsvtav1 or libaom-av1) in ffmpeg."), err=True)
                return 1
            ui.say("AVIF", S.CYAN, tr("encoder: {enc}, CRF {crf}, {format}",
                                      enc=enc[0], crf=s.avif_crf, format=s.avif_pix_fmt))
        if self.ctx.dry_run:
            ui.say("DRY-RUN", S.CYAN, tr("Nothing will be written or deleted."))
        return None

    def files(self) -> Iterator[Path]:
        match = files.extension_matcher(self.s.video_extensions, exclude_parts=True)
        return files.source_files(self.ctx.source, match, self.s)

    def summary_rows(self) -> list:
        rows = super().summary_rows()
        if not any(r[0].startswith("Discarded") for r in rows):
            rows.insert(3, (tr("Discarded (larger):"), tr("{n} file(s)", n=self.counters.discarded)))
        return rows

    def _encode(self, src: Path, tmp: Path, level: int, info: media.MediaInfo) -> bool:
        """level: CRF for AVIF, quality for WebP."""
        if self.ext == "webp":
            cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src), "-c:v", "libwebp_anim",
                   "-quality", str(level), "-compression_level", "6", "-loop", "0", "-pix_fmt", "yuv420p",
                   "-an", "-f", "webp", str(tmp)]
        else:
            # -map_metadata 0 carries creation_time over; ffmpeg's AVIF writer
            # drops the title and the location (measured with 9.0).
            encoder, speed = media.av1_encoder(info.width)
            if encoder == "libsvtav1":
                speed = ["-preset", str(self.s.avif_preset), *speed[2:]]
            cmd = ["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(src), "-c:v", encoder,
                   "-crf", str(level), *speed, "-pix_fmt", self.s.avif_pix_fmt, "-an",
                   "-map_metadata", "0", "-f", "avif", "-loop", "0", str(tmp)]
            return self._sound(media.run_av1(cmd, info.pixels), src, tmp, info)
        return self._sound(proc.run(cmd), src, tmp, info)

    def _sound(self, res: proc.Result, src: Path, tmp: Path, info: media.MediaInfo) -> bool:
        """Whether there is a result; Failed for one that lacks a part of the
        clip. The video stage can still save the intact part of such a file."""
        if not res.ok or not nonempty(tmp):
            return False
        if media.damaged(res.stderr):
            raise safety.Failed(tr("the video is damaged, original kept"))
        if self.ext == "webp" and media.still_webp(tmp):
            return True                    # handle() leaves the clip alone
        if problem := media.verify_animation(src, info, tmp, self.s.duration_tolerance_pct):
            raise safety.Failed(tr("{problem}, original kept", problem=problem))
        return True

    def _retry_level(self, level: int) -> int:
        """The next attempt's level; the same one when there is none to make."""
        if self.ext == "webp":
            return max(1, level - self.s.clip_webp_quality_retry)
        return min(63, level + self.s.avif_crf_retry)

    def handle(self, src: Path) -> FileResult:
        ctx, s = self.ctx, self.s
        # The output check first: it costs a stat, the selection an ffprobe.
        stem = files.stem(src.name)
        folder = ctx.target_folder(src)
        dest = folder / f"{stem}.{self.ext}"
        if nonempty(dest) and self._is_output(src, dest):
            return FileResult(Kind.SKIP, why="existing")

        # Not selected: remembered, so long videos are not probed on every run.
        info = media.probe(src)
        if not selected(info, s):
            return FileResult(Kind.SKIP, cache="not-selected", why=why_not(info, s))
        dest = self.output_name(src, folder, stem, self.ext)
        if dest is None:
            return FileResult(Kind.SKIP, why="existing")
        if ctx.dry_run:
            ui.say("DRY-RUN", S.CYAN, f"'{src.name}' ({int(info.duration)}s, {info.video_codec}) -> '{dest.name}'")
            return FileResult(Kind.DRY)

        orig = src.stat().st_size
        if self.ext == "avif" and media.av1_encoder(info.width) is None:
            ui.say("UNSUPPORTED", S.YELLOW, tr("'{name}': narrower than {width} px, which libsvtav1 "
                                               "cannot encode, and libaom-av1 is missing.",
                                               name=src.name, width=media.SVT_MIN_WIDTH), err=True)
            return FileResult(Kind.SKIP, cache="unsupported")
        with safety.Claim(src, folder, stem, dest, self.cache.made) as claim:
            tmp = claim.temp()
            level = s.clip_webp_quality if self.ext == "webp" else s.avif_crf
            if not self._encode(src, tmp, level, info):
                raise safety.Failed(tr("conversion failed"))
            if self.ext == "webp" and media.still_webp(tmp):
                ui.say("UNSUPPORTED", S.YELLOW, tr("'{name}': nothing moves in it, so the WebP would be a still; "
                                                   "original kept.",
                                                   name=src.name), err=True)
                return FileResult(Kind.SKIP, cache="still")
            new = tmp.stat().st_size
            retry = self._retry_level(level)
            if s.discard_if_larger and new >= orig and retry != level:
                # Too large: one more attempt at a lower quality before discarding.
                level = retry
                what = tr("quality {level}", level=level) if self.ext == "webp" else tr("CRF {level}", level=level)
                ui.say("RETRY", S.YELLOW, tr("'{name}': {size} too large, retrying with {what}",
                                             name=src.name, size=ui.format_bytes(new), what=what))
                tmp.unlink(missing_ok=True)
                if not self._encode(src, tmp, level, info):
                    raise safety.Failed(tr("conversion failed"))
                new = tmp.stat().st_size
            if s.discard_if_larger and new >= orig:
                log.file(self.tag, "DISCARDED", src, "", orig, new)
                ui.say("DISCARDED", S.YELLOW, tr("'{name}': {format} would be {size} larger, original kept.",
                                                 name=src.name, format=self.ext.upper(),
                                                 size=ui.format_bytes(new - orig)))
                return FileResult(Kind.DISCARD, cache="discarded")

            note = ""
            suspect = False
            if s.verify_visual:
                visual = media.verify_visual(src, tmp, s.visual_psnr_min, s.visual_samples)
                if visual.ok:
                    note = tr(", picture {db} dB", db=visual.best_text)
                else:
                    suspect = True
            before = claim.commit(tmp)
        journal.converted(self.tag, src, before, dest, False, suspect=suspect)

        if suspect:
            ui.say("PICTURE?", S.YELLOW, tr("'{name}': PSNR {db} dB below {limit} dB ({samples}). Kept, original "
                                            "kept.",
                                            name=src.name, db=visual.best_text, limit=f"{s.visual_psnr_min:g}",
                                            samples=visual.samples or tr("no samples")), err=True)
        log.file(self.tag, "OK", src, dest.name, orig, new)
        if not suspect:
            self.remove_original(src, dest)
        pct = new * 100 // orig if orig else 0
        ui.out(f"{S.GREEN}[{self.ext.upper()}]{S.RESET} '{src.name}' -> '{dest.name}'  "
               f"({ui.format_bytes(new)}, {pct}%{note})")
        return FileResult(Kind.SUCCESS, orig, new, suspect=suspect)
