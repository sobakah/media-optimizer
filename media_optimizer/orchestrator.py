"""The full run: count the media types and run the matching stages in order
(images, GIFs, AVIF, video), with resume after an interruption.

Differences to the Bash orchestrator, on purpose:
  - Stages run in-process instead of as child scripts; there is nothing to
    export and no exit code to translate.
  - The resume state stores every setting, not a selection (Bash open issue
    3), as JSON in the state folder.
  - "Process another directory?" loops instead of re-executing itself, so
    the restart cannot fail on how the program was started.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

from . import files, folders, proc, safety, ui
from .config import (RC_BAD_SETTING, RC_CANNOT_START, RC_INTERRUPTED, RC_OK, RC_PARTIAL, Settings,
                     state_dir, user_path)
from .events import events
from .journal import journal
from .runlog import log
from .stages.clips import ClipStage
from .stages.base import Context, apply_mode_defaults, resolve_legacy_caches
from .stages.gifs import GifStage
from .stages.images import ImageStage
from .stages.verify import VerifyStage
from .stages.video import VideoStage
from .ui import StyleUI as S
from .i18n import tr

STAGES = ("images", "gifs", "clips", "video")
IMAGE_EXTS = ("jpg", "jpeg", "png")


LEGACY_STATE = "state.json"       # old: one file for every folder


def state_file(source: Path | str) -> Path:
    """One resume state per source folder, so a run on another folder neither
    resumes nor overwrites it. Keyed by the folder with symlinks resolved."""
    key = hashlib.sha1(os.fsencode(os.path.realpath(source))).hexdigest()[:16]
    return state_dir() / f"state-{key}.json"


def _started(pid: int) -> str | None:
    """When the process started, in the kernel's count since boot (None: unknown, not on Linux)."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    return stat.rpartition(")")[2].split()[19]         # after the name, which can hold anything


def _alive(pid: int, started: str | None = None) -> bool:
    """Whether the process of a saved state still runs. *started*: as the
    state has it; one that started at another time only got the number."""
    if pid <= 0 or pid == os.getpid():
        return False
    if started is not None and _started(pid) not in (None, started):
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


@dataclass
class RunState:
    status: str = "RUNNING"
    source: str = ""
    output: str | None = None
    settings: dict = field(default_factory=dict)
    done: dict = field(default_factory=lambda: {name: False for name in STAGES})
    pid: int = 0
    pid_started: str | None = None
    # Stage -> candidates when the run started: a resumed run still numbers
    # and lists a stage it finished, although its files are gone by now.
    planned: dict = field(default_factory=dict)
    files: list | None = None          # single files chosen for the run, relative to source
    loaded_from: Path | None = field(default=None, repr=False, compare=False)

    def save(self, dry_run: bool, chosen: files.Chosen | None = None) -> None:
        if dry_run or not self.source:
            return
        if chosen is not None:
            self.files = chosen.paths()
        path = state_file(self.source)
        path.parent.mkdir(parents=True, exist_ok=True)
        self.pid = os.getpid()
        self.pid_started = _started(self.pid)
        data = {k: v for k, v in self.__dict__.items() if k != "loaded_from"}
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        os.replace(tmp, path)
        if self.loaded_from is not None and self.loaded_from != path:
            self.loaded_from.unlink(missing_ok=True)       # taken over from state.json
        self.loaded_from = path

    def remove(self) -> None:
        if self.source:
            state_file(self.source).unlink(missing_ok=True)
        if self.loaded_from is not None:
            self.loaded_from.unlink(missing_ok=True)

    @property
    def running_elsewhere(self) -> bool:
        """Saved by a run that is still going (another terminal, a timer)."""
        return self.status == "RUNNING" and _alive(self.pid, self.pid_started)

    @classmethod
    def load(cls, path: Path) -> "RunState | None":
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            done = data.get("done") or {}
            if "avif" in done:                      # stage key before the rename to "clips"
                done["clips"] = done.pop("avif")
            state = cls(**{k: v for k, v in data.items() if k in cls.__dataclass_fields__ and k != "loaded_from"})
        except (OSError, ValueError, TypeError):
            return None
        state.loaded_from = path
        return state


def open_states() -> list[RunState]:
    """Every interrupted run, the most recent first."""
    folder = state_dir()
    paths = sorted(folder.glob("state-*.json")) + [folder / LEGACY_STATE]
    found = []
    for path in paths:
        state = RunState.load(path) if path.is_file() else None
        if state is not None and state.status in ("INTERRUPTED", "RUNNING") and state.source:
            found.append((path.stat().st_mtime, state))
    found.sort(key=lambda item: item[0], reverse=True)
    return [state for _, state in found]


def _same_folder(a: str | Path, b: str | Path) -> bool:
    return os.path.realpath(a) == os.path.realpath(b)


def _pick_state(req: Request) -> tuple[RunState | None, str | None]:
    """The interrupted run this invocation may resume, and an error message
    when a run on the same folder is still going. With a source on the
    command line only that folder's state counts: a run started for
    /folder/B (by a timer, with -y) used to resume /folder/A instead."""
    states = open_states()
    if req.source:
        source = user_path(req.source).absolute()
        states = [st for st in states if _same_folder(st.source, source)]
        for st in states:
            if st.running_elsewhere:
                return None, (tr("Another run is working on '{source}' (process {pid}).\nIf there is none, start "
                                 "over with --reset.",
                                 source=st.source, pid=st.pid))
    states = [st for st in states if not st.running_elsewhere]
    return (states[0] if states else None), None


def _another_run(req: Request, state: RunState) -> str | None:
    """Why the interrupted run is not the one asked for now, or None. A
    resumed run keeps its own target and settings: given another target, a
    run stopped in place went on in place and removed the originals. Without
    a source ("go on where you stopped") there is nothing to compare."""
    if not req.source:
        return None
    output = user_path(req.output).absolute() if req.output else None
    if output is not None and _same_folder(output, state.source):
        output = None
    if output is None or not state.output:
        same = output is None and not state.output
    else:
        same = _same_folder(output, state.output)
    if not same:
        return (tr("The interrupted run of '{source}' has another target.\n  Interrupted run: {output}\n  Asked "
                   "for now:   {target}",
                   source=state.source, output=state.output or tr("in place"), target=output or tr("in place")))
    if req.settings.delete_original is False and state.settings.get("delete_original"):
        return tr("The interrupted run of '{source}' removes the originals; this one is to keep them.",
                  source=state.source)
    chosen = req.settings.chosen_files
    if chosen is not None:
        source = Path(state.source)
        if state.files is None or any(source / p not in chosen and (source / p).exists() for p in state.files):
            return tr("The interrupted run of '{source}' covers files that are not in the list given now.",
                      source=state.source)
        if set(chosen.paths()) - set(files.Chosen(source, state.files).paths()):
            return tr("The interrupted run of '{source}' doesn't cover all files in the list given now.",
                      source=state.source)
    return None


@dataclass
class Request:
    """What the command line asked for."""
    settings: Settings
    source: str | None
    output: str | None
    dry_run: bool = False
    reset: bool = False
    call: str = ""
    files_from: Path | None = None     # a list of the only files to convert


def chosen_from(list_file: Path, source: Path, settings: Settings) -> bool:
    """Take the files of --files-from into the settings; False when the list can't be read."""
    try:
        paths = files.read_paths(list_file)
    except OSError as exc:
        ui.out(f"{S.RED}" + tr("Cannot read the list '{list_file}': {error}",
                               list_file=list_file, error=exc.strerror) + f"{S.RESET}", err=True)
        return False
    settings.chosen_files, problems = files.choose(source, paths, settings)
    for line, problem in problems:
        ui.say("LIST", S.YELLOW, tr("skipped, {problem}: {line}", problem=problem, line=line), err=True)
    ui.say("LIST", S.CYAN, tr("only the {n} file(s) from {list_file}",
                              n=len(settings.chosen_files), list_file=list_file))
    return True


def _preflight(source: Path, output: Path | None, s: Settings, dry_run: bool) -> None:
    """Correct extensions that do not match the content. In place only; with
    a target directory the source stays untouched and the stages put the
    result under the correct name in the target."""
    ui.out(f"\n{S.CYAN}" + tr("Checking file extensions against the content...") + f"{S.RESET}")
    match = files.extension_matcher(["jpg", "jpeg", "png", "gif", "webp", "jxl", "mp4"])
    for path in list(files.source_files(source, match, s)):
        real = files.real_type(path)
        ext = files.extension(path)
        if not real or real == ext:
            continue
        if output is not None:
            ui.out(f"  {ui.badge('NOTE', S.YELLOW)} " + tr("'{name}' is actually {real} (source left unchanged)",
                                                           name=path.name, real=real))
            continue
        target = files.unique_name(path.parent, files.stem(path.name), real)
        ui.out(f"  {ui.badge('CORRECTED', S.YELLOW)} '{path.name}' ({real}) -> '{target.name}'")
        if not dry_run:
            try:
                safety.move_no_replace(path, target)
            except OSError as exc:
                ui.say("ERROR", S.RED, tr("could not rename '{name}': {error}", name=path.name, error=exc.strerror),
                                          err=True)
            else:
                journal.renamed(path, target, "extension")
                if s.chosen_files is not None:
                    s.chosen_files.renamed(path, target)


def _collision_warning(source: Path, s: Settings) -> None:
    """Sources that map to the same output name: foo.jpg and foo.png both
    become foo.jxl, foo.mp4 and foo.mov both foo.mp4. The workers lock the
    target name, but it is better to surface this beforehand. foo.jpg and
    foo.gif only clash when both formats end up the same."""
    from .stages.video import target_extension

    image = {"jpg": s.img_target, "jpeg": s.img_target, "png": s.img_target,
             "gif": "avif" if s.gif_target == "avif" else "webp"}
    groups: dict[str, list[str]] = defaultdict(list)
    match = files.extension_matcher([*image, *s.video_extensions], exclude_parts=True)
    for path in files.source_files(source, match, s, report=False):
        ext = path.suffix.lower().lstrip(".")
        out = image[ext] if ext in image else target_extension(path, s)
        groups[str(path.parent / f"{files.stem(path.name)}.{out}")].append(path.name)
    clashes = sorted(k for k, names in groups.items() if len(names) > 1)
    if not clashes:
        return
    ui.out()
    ui.say("WARNING", S.YELLOW, tr("Files would get the same output name."))
    ui.out("          " + tr("Different pictures and clips get a numbered name; of videos only the first is "
                             "converted:"))
    for name in clashes[:10]:
        ui.out(f"            {name}  ({', '.join(groups[name])})")
    if len(clashes) > 10:
        ui.out("            ... " + tr("and {n} more", n=len(clashes) - 10))


def run(req: Request) -> int:
    """One full run, without questions: a saved state of the folder resumes
    (--reset starts over). Returns the exit code."""
    s = req.settings
    ui.banner("MEDIA OPTIMIZER")
    if req.reset and not req.dry_run:
        # The given folder's state; without one, every saved state.
        for st in open_states():
            if not req.source or _same_folder(st.source, user_path(req.source).absolute()):
                st.remove()

    resuming = False
    state, busy = _pick_state(req)
    if busy:
        ui.out(f"{S.RED}{busy}{S.RESET}", err=True)
        return RC_CANNOT_START
    if req.files_from is not None and req.source:
        given = user_path(req.source).absolute()
        if given.is_dir() and not chosen_from(req.files_from, given, s):
            return RC_CANNOT_START
    if req.reset and req.dry_run:
        state = None                    # kept for later, but the preview starts over
    if state is not None and (why := _another_run(req, state)):
        ui.out(f"{S.RED}" + tr("{why}{reset}\nNothing was changed. Resume it with 'media-optimizer -y', or start "
                               "over with --reset.",
                               why=why, reset=S.RESET), err=True)
        return RC_CANNOT_START
    if state is not None:
        ui.box(tr("INCOMPLETE PREVIOUS RUN DETECTED"), [], S.YELLOW)
        done = state.done
        ui.out("  " + tr("Source: {bold}{source}{reset} | images: {images} | GIFs: {gifs} | video: {video}",
                         bold=S.BOLD, source=state.source, reset=S.RESET,
                         images=_open(done, 'images'), gifs=_open(done, 'gifs'), video=_open(done, 'video')) + "\n")
        resuming = True
        ui.out(f"-> {S.GREEN}" + tr("Settings loaded, resuming.") + f"{S.RESET}\n")
        saved = Settings.from_dict(state.settings)
        # Logging belongs to this invocation, not the interrupted one:
        # --no-log or --log FILE given now must apply. The journal too.
        for name in ("log", "log_file", "log_max_kb", "journal_file", "language"):
            setattr(saved, name, getattr(s, name))
        s = saved
        if state.files is not None:
            s.chosen_files = files.Chosen(Path(state.source), state.files)
            ui.say("LIST", S.CYAN, tr("only the {n} file(s) chosen for that run", n=len(s.chosen_files)))
        errors = s.errors()
        if errors:
            for line in errors:
                ui.out(f"{S.RED}" + tr("{line}{reset} (in the saved state)", line=line, reset=S.RESET), err=True)
            return RC_BAD_SETTING

    if resuming:
        source = Path(state.source)
        output = Path(state.output) if state.output else None
        if not source.is_dir():
            ui.out(f"{S.RED}" + tr("Directory not found: {source}", source=source) + f"{S.RESET}", err=True)
            return RC_CANNOT_START
    else:
        src_text = req.source or ""
        if not src_text:
            ui.out(f"{S.RED}" + tr("No source directory given.") + f"{S.RESET}", err=True)
            return RC_CANNOT_START
        source = user_path(src_text)
        if not source.is_dir():
            ui.out(f"{S.RED}" + tr("Directory not found: {source}", source=source) + f"{S.RESET}", err=True)
            return RC_CANNOT_START
        output = user_path(req.output) if req.output else None
        # Before the state is saved: a resumed run keeps the folder choice.
        folders.resolve(s)
        state = RunState(source=str(source), output=str(output) if output else None)

    source = source.absolute()
    if output is not None:
        output = output.absolute()
        if output == source:
            output = None
        elif problem := safety.make_target(output, req.dry_run):
            ui.out(f"{S.RED}{problem}{S.RESET}", err=True)
            return RC_CANNOT_START
    if not resuming:
        # Absolute, so a resume from another working directory finds them.
        state.source, state.output = str(source), str(output) if output else None

    ctx = Context(s, source, output, dry_run=req.dry_run, resuming=resuming)
    apply_mode_defaults(ctx, with_rename=True)
    state.settings = s.to_dict()

    log.open(enabled=s.log, log_file=s.log_file, max_kb=s.log_max_kb, dry_run=req.dry_run,
             call=req.call, source=source, target=output, tag="run")
    log.settings(s.to_dict())
    if s.chosen_files is not None:
        log.line("files", f"{len(s.chosen_files)} chosen")

    missing = proc.missing("cjxl", "cwebp", "gif2webp", "ffmpeg", "ffprobe")
    if missing:
        ui.say("MISSING", S.RED, tr("Required programs not found: {names}", names=' '.join(missing)), err=True)
        ui.out(f"{S.RED}" + tr("Please install the missing packages (libjxl-tools, webp, ffmpeg).") + f"{S.RESET}",
                               err=True)
        log.close(RC_CANNOT_START)
        return RC_CANNOT_START
    if not safety.trash_available():
        ui.say("NOTE", S.YELLOW, tr("No trash available (send2trash, gio, trash-put). Originals are only listed, "
                                    "unless --force-delete is given."))
    if req.dry_run:
        ui.out()
        ui.say("DRY-RUN", S.CYAN, tr("No writes, no deletions."))

    journal.start(s.journal_file, dry_run=req.dry_run, source=source, target=output)
    events.run_start("run", source, output, req.dry_run)
    if s.preflight and not resuming:
        _preflight(source, output, s, req.dry_run)
    _collision_warning(source, s)

    count_img = files.count(source, files.extension_matcher(IMAGE_EXTS), s)
    count_gif = files.count(source, files.extension_matcher(["gif"]), s)
    count_vid = files.count(source, files.extension_matcher(s.video_extensions, exclude_parts=True), s)
    counts = {"images": count_img, "gifs": count_gif, "clips": count_vid, "video": count_vid}
    wanted = {"images": count_img > 0, "gifs": count_gif > 0,
              "clips": count_vid > 0 and s.clip_stage, "video": count_vid > 0}
    if state.planned:
        for name, n in state.planned.items():
            if name in wanted and not wanted[name] and state.done.get(name):
                wanted[name], counts[name] = True, n
    else:
        state.planned = {name: counts[name] for name in STAGES if wanted[name]}
    total = sum(wanted.values())
    for name in STAGES:
        if not wanted[name]:
            state.done[name] = True
    _plan(wanted, counts, state)
    state.status = "RUNNING"
    state.save(req.dry_run, s.chosen_files)
    if count_vid:
        resolve_legacy_caches(ctx)        # said now, converted by the video stage

    kind = s.clip_format.upper()
    # (name in the log, name, announcement, stage)
    titles = {
        "images": ("Images", tr("Images"), tr("Starting image conversion ({n} files)...", n=count_img), ImageStage),
        "gifs": _gif_title(count_gif),
        # The clip stage runs BEFORE HEVC: short silent clips should end up as
        # AVIF/WebP. The video stage then skips sources that already have one.
        "clips": (f"Clips ({kind})", tr("Clips ({format})", format=kind),
                  tr("Starting clip stage: short silent videos to {format}...", format=kind), ClipStage),
        "video": ("Videos", tr("Videos"), tr("Starting video encoding ({n} files)...", n=count_vid), VideoStage),
    }
    failures: list[str] = []
    number = 0
    try:
        for name in STAGES:
            if not wanted[name]:
                continue
            number += 1
            if state.done[name]:
                continue
            logged, label, message, stage_cls = titles[name]
            ui.out(f"\n{S.CYAN}▶ [{number}/{total}] {message}{S.RESET}")
            log.line("start", f"stage {logged} ({counts[name]} candidates)")
            events.emit("stage_start", stage=name, total=counts[name])
            stage = stage_cls(ctx)
            rc = stage.run()
            events.stage_end(name, rc, stage)
            if rc == RC_INTERRUPTED:
                raise KeyboardInterrupt
            if rc == RC_PARTIAL:
                ui.out()
                ui.say("WARNING", S.YELLOW, tr("Stage '{label}' finished, but some files failed.", label=label),
                                               err=True)
                failures.append(label)
            elif rc != RC_OK:
                ui.out()
                ui.say("ERROR", S.RED, tr("Stage '{label}' exited with code {rc}.", label=label, rc=rc), err=True)
                ui.out(f"{S.CYAN}" + tr("The state is kept, resume after fixing the problem.") + f"{S.RESET}", err=True)
                log.close(rc)
                journal.end(rc)
                events.run_end(rc)
                return rc
            state.done[name] = True
            if name == "images" and not wanted["gifs"] and output is None and not req.dry_run:
                # In place the image stage renames a GIF named .png to .gif;
                # counted before, the GIF stage would have been left out.
                count_gif = files.count(source, files.extension_matcher(["gif"]), s)
                if count_gif:
                    wanted["gifs"], state.done["gifs"], counts["gifs"] = True, False, count_gif
                    total += 1
                    titles["gifs"] = _gif_title(count_gif)
                    _plan(wanted, counts, state)
            state.save(req.dry_run, s.chosen_files)
    except KeyboardInterrupt:
        with proc.shielded():
            proc.stop_all()
            ui.out(f"\n\n{S.YELLOW}" + tr("[INTERRUPTED] Aborted by user.") + f"{S.RESET}")
            log.line("abort", "Aborted by user")
            log.close(RC_INTERRUPTED)
            journal.end(RC_INTERRUPTED)
            events.run_end(RC_INTERRUPTED)
            state.status = "INTERRUPTED"
            state.save(req.dry_run, s.chosen_files)
            ui.out(f"{S.CYAN}" + tr("Progress and settings have been saved.{reset}\n{cyan}The next start will "
                                    "resume where this stopped.",
                                    reset=S.RESET, cyan=S.CYAN) + f"{S.RESET}")
        return RC_INTERRUPTED

    # Final check: only with a target directory, against the untouched
    # originals. Read-only; findings print the repair command.
    if s.enable_verify_output and not req.dry_run:
        if output is None:
            ui.out()
            ui.say("NOTE", S.YELLOW, tr("verify-output needs a target directory; the originals\n       would already "
                                        "be gone in place. Skipping the final check."))
        elif count_vid == 0:
            ui.out()
            ui.say("NOTE", S.YELLOW, tr("No videos in the source, nothing to re-check."))
        else:
            ui.out(f"\n{S.CYAN}▶ " + tr("Final check of the target directory...") + f"{S.RESET}")
            log.line("verify", f"final check of {output}")
            events.emit("stage_start", stage="verify", total=None)
            stage = VerifyStage(ctx)
            rc = stage.run()
            events.stage_end("verify", rc, stage)
            if rc == RC_INTERRUPTED:
                log.close(rc)
                journal.end(rc)
                events.run_end(rc)
                return rc
            if rc != RC_OK:
                ui.say("NOTE", S.YELLOW, tr("The check reported findings. Nothing was changed;\n       repair with: "
                                            "media-optimizer verify {source} {output} --fix --run",
                                            source=source, output=output))

    if not req.dry_run:
        state.remove()
    rc = RC_PARTIAL if failures else RC_OK
    log.close(rc)
    journal.end(rc)
    events.run_end(rc)
    if failures:
        ui.box(tr("ALL STAGES COMPLETED, WITH FAILURES"), [(tr("Failed files in:"), " ".join(failures))], S.YELLOW)
    else:
        ui.box(tr("ALL STAGES COMPLETED SUCCESSFULLY"), [], S.GREEN)

    return rc


def _gif_title(n: int) -> tuple:
    return "GIFs", tr("GIFs"), tr("Starting GIF conversion ({n} files)...", n=n), GifStage


def _plan(wanted: dict, counts: dict, state: RunState) -> None:
    """The stages this run will go through, for the events file; a resumed
    run marks the ones it finished before."""
    events.emit("plan", stages=[{"stage": name, "total": counts[name], "done": bool(state.done.get(name))}
                                for name in STAGES if wanted[name]])


def _open(done: dict, name: str) -> str:
    return tr("done") if done.get(name) else tr("open")
