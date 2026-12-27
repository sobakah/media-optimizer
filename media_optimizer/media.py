"""ffprobe/ffmpeg helpers: stream info, runtime check, picture comparison.

One ``ffprobe -of json`` call per file gives codec, pixel format, size,
bitrate, duration and audio at once; the Bash version needed five calls and
string splitting for that.
"""

from __future__ import annotations

import functools
import json
import os
import re
import shutil
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path

from . import files, proc


@dataclass
class MediaInfo:
    readable: bool = False
    duration: float | None = None
    video_codec: str | None = None
    pix_fmt: str = ""
    width: int = 0
    height: int = 0
    bit_rate: int = 0             # bits per second, video stream or container
    has_audio: bool = False
    streams: list = field(default_factory=list)
    tags: dict = field(default_factory=dict)      # the container's

    @property
    def pixels(self) -> int:
        return self.width * self.height

    @property
    def video_tracks(self) -> int:
        """Video streams to watch; cover art and a camera's still don't count."""
        def still(s: dict) -> bool:
            return bool((s.get("disposition") or {}).get("attached_pic")) or (
                s.get("codec_name") in ("mjpeg", "png") and str(s.get("nb_frames")) == "1")
        return sum(1 for s in self.streams if s.get("codec_type") == "video" and not still(s))

    @property
    def main_video(self) -> int:
        """Index among the video streams of the one that carries the motion.
        An animated AVIF has two: a single still (the primary image) first,
        the animation second. Comparing the still found no frame at any
        sample time after 0 s, so the check measured nothing and passed."""
        videos = [s for s in self.streams if s.get("codec_type") == "video"]
        if len(videos) < 2:
            return 0
        frames = [int(s.get("nb_frames") or 0) if str(s.get("nb_frames") or "").isdigit() else 0
                  for s in videos]
        return frames.index(max(frames))


def _num(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number == number else None   # NaN


def probe(path: Path) -> MediaInfo:
    res = proc.run(["ffprobe", "-v", "error", "-print_format", "json",
                    "-show_format", "-show_streams", str(path)])
    if not res.ok:
        return MediaInfo()
    try:
        data = json.loads(res.stdout or "{}")
    except json.JSONDecodeError:
        return MediaInfo()
    streams = data.get("streams") or []
    fmt = data.get("format") or {}
    info = MediaInfo(readable=True, streams=streams)
    info.duration = _num(fmt.get("duration"))
    info.tags = fmt.get("tags") or {}
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    if video is not None:
        info.video_codec = video.get("codec_name")
        info.pix_fmt = video.get("pix_fmt") or ""
        info.width = int(video.get("width") or 0)
        info.height = int(video.get("height") or 0)
        rate = _num(video.get("bit_rate"))
        if rate is None:
            rate = _num(fmt.get("bit_rate"))
        info.bit_rate = int(rate or 0)
    info.has_audio = any(s.get("codec_type") == "audio" for s in streams)
    return info


@functools.lru_cache(maxsize=None)
def encoders() -> str:
    """ffmpeg's encoder list, read once."""
    try:
        return proc.run(["ffmpeg", "-hide_banner", "-encoders"]).stdout
    except proc.ToolMissing:
        return ""


def has_encoder(name: str) -> bool:
    return f" {name} " in encoders()


# Measured with SVT-AV1 3.1.2: frames narrower than about 31 px
# (24 hung, 31 worked; the height does not matter) make libsvtav1 hang
# forever, and only SIGKILL ends it. libaom-av1 encodes them fine.
SVT_MIN_WIDTH = 32
# Safety net for the short-content AV1 encodes (GIFs, clips): a hang that is
# not known yet must not block a worker forever.
AV1_TIMEOUT = 600
# Sixteen encoders at once, one per worker, froze a desktop session: each one
# starts a thread per core and holds frames for them. Fewer are faster as well
# (11 1080p clips, 16 threads: 8 at once 27 s, 13.4 GB; 4 at once with lp=4
# 16 s, 5.6 GB; the same total size, lp doesn't change the result).
AV1_THREADS = 4
AV1_MEMORY_SHARE = 0.7        # of what is free when the first encode starts


def av1_encoder(width: int | None = None) -> tuple[str, list[str]] | None:
    """(encoder, speed arguments). libsvtav1 is considerably faster than
    libaom, but hangs on very narrow frames."""
    if has_encoder("libsvtav1") and (width is None or width >= SVT_MIN_WIDTH):
        return "libsvtav1", ["-preset", "6", "-svtav1-params", f"lp={AV1_THREADS}"]
    if has_encoder("libaom-av1"):
        return "libaom-av1", ["-cpu-used", "6"]
    return None


def available_memory() -> int | None:
    """Bytes free for new work, None where the system doesn't say."""
    try:
        with open("/proc/meminfo", encoding="ascii") as fh:
            for line in fh:
                if line.startswith("MemAvailable:"):
                    return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return None


def av1_memory(pixels: int) -> int:
    """What an encode of frames this large needs, in bytes. Measured with
    libsvtav1 on all cores, which is more than lp=4 takes: 480p 0.5 GB,
    1080p 1.6 GB, 2160p 5.2 GB."""
    return int((0.4 + 0.58 * pixels / 1_000_000) * 2 ** 30)


class _AV1Slots:
    """Who may encode now: at most one encoder per AV1_THREADS cores, and
    their estimates within a share of the free memory. One always may, so a
    frame too large for the budget still gets its turn alone."""

    def __init__(self) -> None:
        self._changed = threading.Condition()
        self.running = 0
        self.reserved = 0
        self.budget: float | None = None

    def _fits(self, need: int) -> bool:
        free = available_memory()
        if not self.running:
            self.budget = None if free is None else free * AV1_MEMORY_SHARE
            return True
        cores = getattr(os, "process_cpu_count", os.cpu_count)() or 4
        if self.running >= max(1, cores // AV1_THREADS):
            return False
        # The live value too: something else may have filled the memory meanwhile.
        return self.budget is None or (self.reserved + need <= self.budget and need <= (free or 0))

    @contextmanager
    def slot(self, pixels: int):
        need = av1_memory(pixels)
        with self._changed:
            while not self._fits(need):
                if proc.stopping.is_set():
                    raise proc.Stopped
                self._changed.wait(0.5)
            self.running += 1
            self.reserved += need
        try:
            yield
        finally:
            with self._changed:
                self.running -= 1
                self.reserved -= need
                self._changed.notify_all()


av1_slots = _AV1Slots()


def run_av1(cmd: list[str], pixels: int) -> proc.Result:
    """An AV1 encode, once it may start. Waiting for that isn't its runtime."""
    with av1_slots.slot(pixels):
        return proc.run(cmd, timeout=AV1_TIMEOUT)


# --- runtime check -----------------------------------------------------------------
@dataclass
class DurationCheck:
    ok: bool
    source: float | None
    output: float | None


def verify_video(src: Path, dst: Path, tolerance_pct: float) -> DurationCheck:
    """The output must report a runtime, and match the source's within the
    tolerance. An unreadable source leaves only the output's readability."""
    try:
        if dst.stat().st_size == 0:
            return DurationCheck(False, None, None)
    except OSError:
        return DurationCheck(False, None, None)
    out = probe(dst).duration
    if out is None:
        return DurationCheck(False, None, None)
    source = probe(src).duration
    if source is None or source <= 0:
        return DurationCheck(True, source, out)
    return DurationCheck(abs(out - source) / source * 100 <= tolerance_pct, source, out)


# What ffmpeg says (-v error) about a source it can't read to its end; it still
# exits with 0 and writes what it got.
_DAMAGE_SIGNS = re.compile(r"corrupt|partial file|ended prematurely|decoding error|error while decoding|"
                           r"error submitting packet|invalid nal unit|error splitting|invalid data found", re.I)


def damaged(stderr: str) -> bool:
    return bool(_DAMAGE_SIGNS.search(stderr))


def _clock(text) -> float | None:
    """The seconds of Matroska's "00:00:03.000000000"."""
    parts = [_num(p) for p in str(text).split(":")]
    if len(parts) != 3 or None in parts:
        return None
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def picture_runtime(path: Path, info: MediaInfo) -> float | None:
    """How long the picture runs. MKV and WebM give no duration per stream,
    and the file's is that of the longest one, which can be the sound: there
    the stream's tag counts, or its packets."""
    videos = [v for v in info.streams if v.get("codec_type") == "video"]
    video = videos[info.main_video] if videos else {}
    stated = _num(video.get("duration"))
    if stated or len(info.streams) < 2:
        return stated or info.duration
    start = max(0.0, _num(video.get("start_time")) or 0.0)
    for key, value in (video.get("tags") or {}).items():
        end = _clock(value) if key.upper().startswith("DURATION") else None
        if end is not None and end > start:
            return end - start
    res = proc.run(["ffprobe", "-v", "error", "-select_streams", f"v:{info.main_video}", "-show_entries",
                    "packet=pts_time,duration_time", "-of", "json", str(path)])
    try:
        packets = json.loads(res.stdout or "{}").get("packets") or []
    except json.JSONDecodeError:
        return None
    ends = [_num(p.get("pts_time", 0)) + (_num(p.get("duration_time")) or 0) for p in packets
            if _num(p.get("pts_time")) is not None]
    return max(ends) - start if ends else None


def still_webp(path: Path) -> bool:
    """Whether a WebP is sound but holds no animation: libwebp makes one
    picture of frames that are all the same."""
    webp = files.read_webp(path)
    return webp is not None and not webp.damaged and not webp.frames


def verify_animation(src: Path, source: MediaInfo, dst: Path, tolerance_pct: float) -> str:
    """What is wrong with a clip's AVIF or WebP, or "": it has the runtime of
    the source's video or its number of frames. Only a shorter one lacks
    something: uneven frames are filled up to a fixed rate, and a last frame
    that stays is stored differently."""
    def figures(path: Path, info: MediaInfo) -> tuple[float | None, float | None]:
        videos = [v for v in info.streams if v.get("codec_type") == "video"]
        video = videos[info.main_video] if videos else {}
        return picture_runtime(path, info), _num(video.get("nb_frames"))

    runtime, frames = figures(src, source)
    if dst.suffix.lower() == ".webp":
        webp = files.read_webp(dst)
        if webp is None or webp.damaged:
            return "the result is damaged"
        out_frames = len(webp.frames)
        out_runtime = sum(f.duration for f in webp.frames) / 1000 if webp.frames else None
    else:
        out_runtime, out_frames = figures(dst, probe(dst))
    if frames and out_frames and frames - out_frames <= 1 + frames * tolerance_pct / 100:
        return ""
    if runtime and out_runtime is not None:
        frame = runtime / frames if frames else 0
        if runtime - out_runtime <= max(frame, 0.05) + runtime * tolerance_pct / 100:
            return ""
    return f"the result runs {out_runtime or 0:.4g} s, the source {runtime or 0:.4g} s"


# --- picture comparison ------------------------------------------------------------------
# One ffmpeg call per sample compares both files in memory. Seeking both inside
# a single process aligns the frames far better than writing stills first,
# which removed the false alarms variable frame rates used to produce.
# The BEST sample decides: a single bad measurement can come from a seek
# offset, a genuinely broken picture is bad everywhere. Measured separation:
# sound re-encodes 31-38 dB, CRF 51 still 24 dB, broken colour formats 9-12 dB.
# If this method changes, the threshold has to be measured again.
_PSNR = re.compile(r"average:(inf|\d+\.\d+)")      # inf: identical pictures
_FILTER = ("[0:v]select=eq(n\\,0),setpts=0[x];[1:v]select=eq(n\\,0),setpts=0[y];"
           "[x][y]scale2ref=flags=bilinear[a][b];[a][b]psnr")


@dataclass
class Visual:
    ok: bool                       # measured, and fine
    best: float | None = None      # best sample in dB
    samples: str = ""              # every sample, for the message

    @property
    def best_text(self) -> str:
        if self.best is None:
            return "n/a"
        return "inf" if self.best == float("inf") else f"{int(self.best)}"


def _filter(dst_stream: int, src_stream: int) -> str:
    return _FILTER.replace("[0:v]", f"[0:v:{dst_stream}]").replace("[1:v]", f"[1:v:{src_stream}]")


def _sample_times(duration: float, samples: int) -> list[str]:
    return [f"{duration * (100 * i // (samples + 1)) / 100:.2f}" for i in range(1, samples + 1)]


def verify_visual(src: Path, dst: Path, min_psnr: float, samples: int,
                  keep_dir: Path | None = None) -> Visual:
    """Where not a single sample could be compared does NOT pass: that is how
    the AVIF check silently compared nothing for every file. A recording that
    was never finished, or written to a pipe, states no runtime: the samples
    then follow the output's."""
    src_info = probe(src)
    duration = src_info.duration or probe(dst).duration
    if not duration:
        return Visual(False, None, "no runtime known")
    if dst.suffix.lower() == ".webp":
        return _verify_webp(src, dst, duration, min_psnr, samples, keep_dir)
    dst_stream = probe(dst).main_video
    lavfi = _filter(dst_stream, src_info.main_video)
    best = None
    parts = []
    for t in _sample_times(duration, samples):
        # Both rotated for display, as the encoders did: ffmpeg turns a
        # portrait phone video (landscape frames plus a rotation flag) upright
        # and drops the flag. With -noautorotate the upright output was
        # compared with the sideways source, 8 dB for a correct encode.
        res = proc.run(["ffmpeg", "-nostdin", "-hide_banner", "-ss", t, "-i", str(dst),
                        "-ss", t, "-i", str(src), "-lavfi", lavfi,
                        "-frames:v", "1", "-f", "null", "-"])
        match = _PSNR.search(res.stderr)
        if match:
            value = float(match.group(1))
            parts.append(f"{t}s={match.group(1) if value == float('inf') else int(value)} dB")
            best = value if best is None or value > best else best
        if keep_dir is not None:
            _keep_stills(((src, src_info.main_video, "source"), (dst, dst_stream, "target")), t, keep_dir)
    if best is None:
        return Visual(False, None, "no sample could be compared")
    return Visual(best >= min_psnr, best, ", ".join(parts))


# --- whether two files show the same thing ----------------------------------------------
# For an output name that is already taken. On the owner's folders: 9 pairs of
# really different pictures 7-11 dB, 11 of the same picture 25-48 dB, 5 of them
# at different sizes (a 1000 px JPEG beside a 1748 px JXL), so the sizes don't
# decide. Wrong either way loses nothing: nothing is ever overwritten here.
def same_time(a: Path, b: Path) -> bool:
    """An output takes its source's modification time (safety.commit)."""
    try:
        return a.stat().st_mtime_ns == b.stat().st_mtime_ns
    except OSError:
        return False


def same_picture(src: Path, other: Path, min_psnr: float, by_time: bool = True) -> bool:
    """Whether *other* is *src*'s output, or shows the same in another format
    or size: the average over the first frames, scaled to one size. What
    can't be compared counts as the same, so the file stays as it is.
    *by_time*: the modification time is enough to tell src's output."""
    if by_time and same_time(src, other):
        return True
    a, b = probe(src), probe(other)
    lavfi = (f"[0:v:{a.main_video}]setpts=PTS-STARTPTS[x];[1:v:{b.main_video}]setpts=PTS-STARTPTS[y];"
             "[x][y]scale2ref=flags=bilinear[p][q];[p][q]psnr")
    res = proc.run(["ffmpeg", "-nostdin", "-hide_banner", "-i", str(src), "-i", str(other), "-lavfi", lavfi,
                    "-frames:v", "300", "-f", "null", "-"])
    match = _PSNR.search(res.stderr)
    if match is None:
        return True
    # A still comes as 0.04 s, an animated WebP without a runtime.
    if a.duration and b.duration and max(a.duration, b.duration) > 1.5 * min(a.duration, b.duration):
        return False
    return float(match.group(1)) >= min_psnr


# --- animated WebP --------------------------------------------------------------------------
# ffmpeg 8.1 could not decode animated WebP (it skipped the ANIM/ANMF chunks and
# found no picture); 9.0 can, but reports no runtime, so verify_visual would not
# measure anything with one as its source: see verify_from_webp.
# Pillow decodes it through libwebp, including the blending
# of partial frames. The comparison runs in YCbCr with the planes weighted
# 4:1:1 like ffmpeg's 4:2:0 "average", so the same threshold applies.
# Measured with this method: correct WebPs 25-44 dB (quality 25-75, 640x360),
# 23.7 dB for a small 320x240 test pattern at quality 50; a WebP of different
# content 10-11 dB. The margin above 18 dB is smaller than for video, so a
# very low quality can be flagged as suspicious; the original is then kept.

def _webp_frame_at(path: Path, t: float):
    from PIL import Image

    with Image.open(path) as im:
        pos = 0.0
        for i in range(getattr(im, "n_frames", 1)):
            im.seek(i)
            im.load()                       # the frame duration is only known after load()
            duration = (im.info.get("duration") or 0) / 1000
            if pos + duration > t + 1e-6:
                return im.convert("RGB")
            pos += duration
        return im.convert("RGB")


def _psnr_ycbcr(a, b) -> float:
    import math

    from PIL import ImageChops, ImageStat

    mses = []
    for x, y in zip(a.convert("YCbCr").split(), b.convert("YCbCr").split()):
        rms = ImageStat.Stat(ImageChops.difference(x, y)).rms[0]
        mses.append(rms * rms)
    mse = (4 * mses[0] + mses[1] + mses[2]) / 6
    return float("inf") if mse == 0 else 10 * math.log10(255 * 255 / mse)


def _verify_webp(src: Path, dst: Path, duration: float, min_psnr: float, samples: int,
                 keep_dir: Path | None) -> Visual:
    import tempfile

    from PIL import Image

    best = None
    parts = []
    stream = probe(src).main_video
    with tempfile.TemporaryDirectory(prefix="mo_webp_") as tmp:
        for t in _sample_times(duration, samples):
            still = Path(tmp) / f"src_{t}.png"
            proc.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", t, "-i", str(src),
                      "-map", f"0:v:{stream}", "-frames:v", "1", str(still)])
            try:
                frame = _webp_frame_at(dst, float(t))
                with Image.open(still) as ref:
                    value = _psnr_ycbcr(frame, ref.convert("RGB").resize(frame.size))
            except (OSError, ValueError):
                continue
            parts.append(f"{t}s={'inf' if value == float('inf') else int(value)} dB")
            best = value if best is None or value > best else best
            if keep_dir is not None:
                try:
                    keep_dir.mkdir(parents=True, exist_ok=True)
                    frame.save(keep_dir / f"{dst.stem}_{t}s_target.png")
                    shutil.copyfile(still, keep_dir / f"{dst.stem}_{t}s_source.png")
                except OSError:
                    pass
    if best is None:
        return Visual(False, None, "no sample could be compared")
    return Visual(best >= min_psnr, best, ", ".join(parts))


def _webp_frame(path: Path, index: int):
    from PIL import Image

    with Image.open(path) as im:
        im.seek(index)
        return im.convert("RGB")


def verify_from_webp(src: Path, dst: Path, frames: int, min_psnr: float, samples: int) -> Visual:
    """_verify_webp the other way round: *src* is the animated WebP, *dst* has
    its *frames*. By frame number, not by time: a seek that lands one frame
    off compares two pictures of a noisy GIF (16 dB for a sound encode). The
    best sample decides, and nothing compared does not pass."""
    import tempfile

    from PIL import Image

    best = None
    parts = []
    stream = probe(dst).main_video
    with tempfile.TemporaryDirectory(prefix="mo_webp_") as tmp:
        for n in sorted({frames * i // (samples + 1) for i in range(1, samples + 1)}):
            still = Path(tmp) / f"dst_{n}.png"
            proc.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-i", str(dst), "-map", f"0:v:{stream}",
                      "-vf", f"select=eq(n\\,{n})", "-fps_mode", "passthrough", "-frames:v", "1", str(still)])
            try:
                frame = _webp_frame(src, n)
                with Image.open(still) as out:
                    value = _psnr_ycbcr(frame, out.convert("RGB").resize(frame.size))
            except (OSError, ValueError, EOFError):
                continue
            parts.append(f"frame {n}={'inf' if value == float('inf') else int(value)} dB")
            best = value if best is None or value > best else best
    if best is None:
        return Visual(False, None, "no sample could be compared")
    return Visual(best >= min_psnr, best, ", ".join(parts))


def _keep_stills(inputs, t: str, keep_dir: Path) -> None:
    """inputs: (path, video stream, "source"/"target"); named after the target."""
    try:
        keep_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        return
    base = inputs[-1][0].stem
    for path, stream, which in inputs:
        proc.run(["ffmpeg", "-nostdin", "-y", "-v", "error", "-ss", t, "-i", str(path),
                  "-map", f"0:v:{stream}", "-frames:v", "1",
                  str(keep_dir / f"{base}_{t}s_{which}.png")])
