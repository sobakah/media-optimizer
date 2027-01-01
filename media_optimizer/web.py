"""The browser page (``media-optimizer DIR``): a thin layer around the
program. The page asks for the settings, starts the real program as a child
(``run -y``) and shows its progress. Nothing asks in the terminal any more.

Copied from cdport and lyrembed, including every rule that was found by a
failure there:
  - 127.0.0.1 only, no framework, no build step.
  - The printed address carries a token; the first visit turns it into an
    HttpOnly, SameSite=Strict cookie whose name includes the port (two pages
    on 127.0.0.1 overwrote each other's token under one name).
  - The Host header must name this server (DNS rebinding); a POST needs the
    page's own Origin and a JSON body; static files only from static/; a CSP.
  - The page asks for what is new with a revision number (long polling).
  - The stop flag is set only after the reply is written; a closed tab's
    BrokenPipeError/ConnectionResetError is ignored.
  - The page counts as gone after its "closing" beacon plus CLOSE_GRACE (a
    reload sends the beacon too, then pings again), or after
    HEARTBEAT_TIMEOUT without a ping (Chrome runs a hidden tab's timers once a
    minute).
  - The address is flushed: whoever started us may read it from a pipe.

With --listen (server mode, servermode.py, lyrembed's unchanged) the same
page answers the home network instead: behind a login, inside --root, a run
goes on without its page, no updates, and the Trash view (trashview.py)
brings back what went to a trash nobody else can open there.
"""

from __future__ import annotations

import codecs
import copy
import fcntl
import hmac
import html
import json
import logging
import os
import re
import secrets
import signal
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import threading
import time
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import container, files, folders, i18n, proc, questions, safety, selfupdate, servermode, trashview
from .results import Tally
from .config import (FOLDER_CHOICE, NAME, PROJECT_URL, RC_CANNOT_START, RC_INTERRUPTED, RC_OK, RULES, Settings,
                     SettingsError, __version__, check_value, config_file, load_settings, save_config, state_dir, to_env,
                     user_path)
from .config import _describe as describe
from .i18n import tr, trn

log = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).with_name("static")
_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".svg": "image/svg+xml",              # media-optimizer's own icon and logo only
}
_CSP = ("default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
        "frame-ancestors 'none'; form-action 'none'")
COOKIE = "media_optimizer_token"
HEARTBEAT_TIMEOUT = 90.0
CLOSE_GRACE = 10.0
# After a run kept going in the background has ended: how long to wait for
# the page to be opened again (the notification's "Open") before exiting.
BACKGROUND_WAIT = 15 * 60.0
MAX_BODY = 1024 * 1024
# A body an error answer left unread is read and dropped up to this much,
# so the client can read the answer (web._Handler._discard_body).
DISCARD_BYTES = 16 * MAX_BODY
DISCARD_SECONDS = 2.0
# keepbest and cdport find a page's address in its output with
# r"is running at (http://(?:127\.0\.0\.1|localhost):\d+/\?token=[A-Za-z0-9_-]+)": keep the wording.
ADDRESS_LINE = "media-optimizer is running at {url}"
# The page's usual port: a browser keeps the permission for notifications by address. Below the
# ports systems hand out themselves, and beside keepbest's; where it is taken, it is one of those.
PORT = 27414
# After an update: the address the new program takes over ("port token"), so the tab stays.
RESTART_ENV = "MO_RESTART_PAGE"
# How long the page gets to see that the program starts again.
RESTART_GRACE = 1.0


def cookie_name(port: int) -> str:
    return f"{COOKIE}_{port}"


def local_page(url: str) -> bool:
    """A page on this computer: the only kind "Back to ..." may lead to, so
    media-optimizer cannot be used to send a tab elsewhere (as lyrembed)."""
    try:
        parts = urlsplit(url)
        return parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost") and parts.port is not None
    except ValueError:
        return False


class ApiError(Exception):
    def __init__(self, status: int, message: str, extra: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.extra = extra or {}


# --- the child's output ------------------------------------------------------------
_LINE_BREAK = re.compile(r"\r\n|\n|\r")
LOG_LINES = 4000


class Log:
    """The child's terminal output, colours included (the page turns them
    into spans). A line a progress display redraws with \r keeps only its
    newest state, as in cdport."""

    def __init__(self) -> None:
        self.lines: list[str] = []
        self.dropped = 0                  # lines cut off the front: indexes stay stable
        self.partial = ""
        self._cr = ""                     # a \r at the end of a read: maybe half of a \r\n
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

    def feed(self, data: bytes) -> None:
        text = self.partial + self._cr + self._decoder.decode(data)
        self._cr = "\r" if text.endswith("\r") else ""
        if self._cr:
            text = text[:-1]
        pieces = _LINE_BREAK.split(text)
        for piece, brk in zip(pieces, _LINE_BREAK.findall(text)):
            if brk != "\r":              # a piece before a lone \r is redrawn by what follows
                self.lines.append(piece)
        self.partial = pieces[-1]
        if len(self.lines) > LOG_LINES:
            cut = len(self.lines) - LOG_LINES
            del self.lines[:cut]
            self.dropped += cut

    def since(self, index: int) -> dict:
        start = max(index, self.dropped)
        return {"from": start, "lines": self.lines[start - self.dropped:], "partial": self.partial}


# --- x265 parameters on a server -------------------------------------------------------
# What the page may set in cpu_x265_params on a server: how the picture is
# encoded. The options left out read or write files, some without a name given
# (pass=1), relative to the server's folder.
X265_OPTIONS = frozenset("""
    amp aq-mode aq-motion aq-strength asm aud b-adapt b-intra b-pyramid bframe-bias bframes chromaloc colormatrix
    colorprim crf-max crf-min ctu cutree deblock dynamic-rd early-skip fades fast-intra frame-threads gop-lookahead
    hdr-opt hdr10 hdr10-opt hevc-aq high-tier hist-scenecut hme hrd info ipratio keyint level-idc limit-modes
    limit-refs limit-sao limit-tu lookahead-slices master-display max-cll max-merge max-tu-size mcstf me merange
    min-cu-size min-keyint nr-inter nr-intra open-gop pbratio pme pmode pools psy-rd psy-rdoq qcomp qg-size qpmax
    qpmin qpstep radl range rc-grain rc-lookahead rd rd-refine rdoq-level rect ref repeat-headers rskip
    rskip-edge-threshold sao sao-non-deblock scenecut selective-sao signhide ssim-rd strong-intra-smoothing subme
    temporal-mvp transfer tskip tskip-fast tu-inter-depth tu-intra-depth vbv-bufsize vbv-init vbv-maxrate
    videoformat weightb weightp wpp""".split())


def x265_refused(params: str) -> list[str]:
    """The options in x265 parameters that a server's page may not set."""
    names = [item.split("=")[0] for item in params.split(":") if item]
    return [n for n in names if n.replace("_", "-").removeprefix("no-") not in X265_OPTIONS]


# --- the events, folded into what the page draws ---------------------------------------
RECENT_FILES = 50                 # per stage; a problem's message stays in view anyway
GROUPED = ("dry", "skipped", "cached", "discarded")      # kept whole, to list them on request
MAX_MESSAGES = 500
MAX_FOLDER_ENTRIES = 500


class Progress(Tally):
    """The events of a run (events.py), folded into a small state: per stage
    its counts and sizes (results.Tally, as the results file counts them)
    and its newest files; the messages, the running encodes. A
    run over 100 000 files must not send 100 000 events each time."""

    def __init__(self) -> None:
        super().__init__()
        self.messages: list[dict] = []
        self.encodes: dict[int, dict] = {}
        # A preview's files and why others stayed: per stage, asked for on their own.
        self.groups: dict[str, dict[str, list[str]]] = {}

    def _stage(self, name: str) -> dict:
        new = name not in self.stages
        st = super()._stage(name)
        if new:
            st.update(files=deque(maxlen=RECENT_FILES), listed=0, reasons={})
        return st

    def apply(self, ev: dict) -> None:
        super().apply(ev)
        kind = ev.get("event")
        if kind == "stage_end":
            self.encodes.clear()
        elif kind == "done" and ev.get("outcome") in GROUPED:
            which = ev["outcome"] + (f":{ev['reason']}" if ev.get("reason") else "")
            self.groups.setdefault(ev["stage"], {}).setdefault(which, []).append(ev["src"])
            if ev["outcome"] != "dry":
                reasons = self._stage(ev["stage"])["reasons"]
                reasons[which] = reasons.get(which, 0) + 1
        elif kind == "file":
            st = self._stage(ev["stage"])
            st["listed"] += 1
            st["files"].append({k: ev.get(k) for k in ("status", "src", "dest", "before", "after")})
        elif kind == "message" and ev.get("level") in ("error", "warning") and len(self.messages) < MAX_MESSAGES:
            self.messages.append({"level": ev["level"], "tag": ev.get("tag"), "text": ev.get("text"),
                                  "stage": self.current})
        elif kind == "job_start":
            self.encodes[ev["idx"]] = {"idx": ev["idx"], "total": ev.get("total"), "src": ev.get("src"),
                                       "encoder": ev.get("encoder"), "percent": None, "speed": None, "eta": None}
        elif kind == "encode" and ev.get("idx") in self.encodes:
            self.encodes[ev["idx"]].update(percent=ev.get("percent"), speed=ev.get("speed"), eta=ev.get("eta"))

    def finish_job(self, src: str) -> None:
        for idx, job in list(self.encodes.items()):
            if job["src"] == src:
                del self.encodes[idx]

    def snapshot(self) -> dict:
        return {"stages": [{**self.stages[n], "title": tr(self.stages[n]["title"]),
                            "files": list(self.stages[n]["files"])} for n in self.order],
                "current": self.current, "messages": self.messages, "encodes": list(self.encodes.values()),
                "dryRun": self.dry_run, "totals": self.totals()}


# --- what the page shows ---------------------------------------------------------
class Session:
    """The page's state: the folder and settings while setting up, then the
    child run and its progress. Every change gets a new revision; the page
    asks for the state whenever the revision it saw is old."""

    def __init__(self, settings: Settings, origins: dict[str, str], source: Path | None, target: Path | None,
                 back: tuple[str, str] | None = None, *, dry_run: bool = False, reset: bool = False,
                 results: Path | None = None, elsewhere: tuple[Settings, dict[str, str]] | None = None,
                 config: Path | None = None) -> None:
        self.settings = settings
        self.origins = origins
        self.source = source
        self.target = target
        self.back_url, self.back_name = back if back else ("", "")
        self.dry_run = dry_run            # presets of the form, from -n and --reset
        self.reset = reset
        self.results = results            # --results: the run writes it for whoever started us
        self.config = config              # --config: the file the defaults are saved to
        # The folder choice given with the first folder, and the one for any other (_folder_choice).
        self._first_source = source
        self._choices = None if elsewhere is None else {
            True: {n: (getattr(settings, n), origins.get(n)) for n in FOLDER_CHOICE},
            False: {n: (getattr(elsewhere[0], n), elsewhere[1].get(n)) for n in FOLDER_CHOICE}}
        self.phase = "setup"              # setup, running, finished
        self.code: int | None = None      # the exit code of the last run
        self.child: subprocess.Popen | None = None
        self.log = Log()
        self.progress = Progress()
        self.stopping = False
        self.background = False           # the run goes on when the page is gone
        self.run_number = 0               # the page's log belongs to one run
        self._last: dict | None = None    # the last run: what the form sent, and where a real one goes
        self._picked: dict[str, dict] = {}    # back on the form: the last run's single files
        self._starting = False            # a start between its check and its child
        self.boot = secrets.token_urlsafe(6)  # a new one after an update: the page loads itself again
        self.update: dict | None = None       # a newer media-optimizer (offer_update)
        self._update_commands: list | None = None
        self.restart = False                  # installed: serve() starts the new version
        self._tmp: tempfile.TemporaryDirectory | None = None
        # Server mode: folders only inside the root, no desktop actions.
        self.mode: servermode.ServerMode | None = None
        self.trash_days: int | None = None   # --trash-days; None: no automatic clean-up
        self._cond = threading.Condition()
        # From 1: the page's first request (since=0) is answered at once and
        # every later one waits; starting at 0 made the page ask in a loop.
        self._rev = 1

    # revisions
    def bump(self) -> None:
        with self._cond:
            self._rev += 1
            self._cond.notify_all()

    def wait_for_change(self, since: int, timeout: float) -> None:
        with self._cond:
            if since >= self._rev and timeout > 0:
                self._cond.wait(timeout)

    def snapshot(self, log_from: int = 0, log_run: int = 0) -> dict:
        with self._cond:
            data = {"rev": self._rev, "version": __version__, "phase": self.phase, "code": self.code,
                    "source": str(self.source) if self.source else "",
                    "target": str(self.target) if self.target else "",
                    "returnUrl": self.back_url, "returnName": self.back_name or tr("the previous page"),
                    "stopping": self.stopping, "background": self.background, "run": self.run_number,
                    "boot": self.boot, "realRun": self._real_run(),
                    "server": {"logout": self.mode.login == "password"} if self.mode else None,
                    "update": dict(self.update, ready=self._update_ready()) if self.update else None}
            if self.phase != "setup":
                data["progress"] = self.progress.snapshot()
                # A request that still counts lines of an earlier run gets this one from the start.
                data["log"] = self.log.since(log_from if log_run == self.run_number else 0)
            return data

    # a newer media-optimizer
    def offer_update(self, version: str, how: selfupdate.Install) -> None:
        with self._cond:
            self.update = {"version": version, "current": __version__, "command": how.command,
                           "installable": bool(how.commands), "kind": how.kind, "state": "available",
                           "notes": f"{PROJECT_URL}/releases/tag/{version}", "output": ""}
            self._update_commands = how.commands
        self.bump()

    def _update_ready(self) -> bool:
        """No run going on: the next one would start the new version's code
        under this old page, so an update is followed by a restart."""
        return self.phase != "running" and not self._starting

    def _updating(self) -> bool:
        return self.update is not None and self.update["state"] in ("installing", "restarting")

    def start_update(self) -> None:
        """Install the newer version (in a thread); no run starts meanwhile.
        Then the program starts again, or the page shows what went wrong."""
        with self._cond:
            update = self.update
            if update is None or not self._update_commands:
                raise ApiError(409, tr("There is no update to install here."))
            if update["state"] not in ("available", "failed"):
                raise ApiError(409, tr("The update is already being installed."))
            if not self._update_ready():
                raise ApiError(409, tr("A run is going on: update when it has finished."))
            update.update(state="installing", output="")
        self.bump()
        commands = self._update_commands
        _say(tr("Updating media-optimizer to {version}: {command}", version=update["version"],
                command=" ; ".join(update["command"].splitlines())))

        def run() -> None:
            code, tail = selfupdate.install(commands, state_dir() / "update.log")
            with self._cond:
                if code != 0:
                    update.update(state="failed", output=tail, code=code)
                else:
                    update["state"] = "restarting"
                    self.restart = True
            self.bump()
            _say(tr("media-optimizer {version} is installed.", version=update["version"]) if code == 0 else
                 tr("The update failed (exit code {code}):\n{tail}", code=code, tail=tail))

        threading.Thread(target=i18n.bound(run), name="mo-update", daemon=True).start()

    # setting up
    def folder_info(self) -> dict:
        """What the page shows about the chosen folder: whether it can be
        used, an interrupted run to resume, the subfolders, notes."""
        from . import cache, safety

        error, busy, state = self._check()
        info: dict = {"source": str(self.source) if self.source else "",
                      "target": str(self.target) if self.target else "", "error": error, "resume": None,
                      "busy": busy, "tree": [], "rootCounts": [0, 0], "notes": [], "dryRun": self.dry_run,
                      "reset": self.reset, "picked": {}}
        if error:
            return info
        if state is not None:
            info["resume"] = {"output": state.output, "done": state.done,
                              "files": None if state.files is None else len(state.files),
                              "changed": {k: v for k, v in state.settings.items()
                                          if k in RULES and k != "language" and getattr(Settings(), k) != v}}
        info["picked"] = self._picked
        found: list = []
        counts = folders.media_counts(self.source, self.settings, found)
        self._found = found
        info["rootCounts"] = list(counts.get(folders.ROOT, (0, 0)))
        info["tree"] = [{"rel": rel, "images": counts.get(rel, (0, 0))[0], "videos": counts.get(rel, (0, 0))[1]}
                        for rel in folders.subfolder_entries(counts)]
        work = self.target if self.target is not None else self.source
        # Files an earlier run handled are skipped while the caches are used.
        self._cache_view = folders.CacheView(self.source, work, found, self.settings.include_hidden)
        info["cached"] = self.cached(self.settings)
        if work.is_dir() and cache.find_legacy(work, self.settings.include_hidden):
            info["notes"].append(tr("Video caches of an older version were found; this run converts them to the "
                                    "new format (the old file is kept as .v1.bak)."))
        if not safety.trash_available():
            info["notes"].append(tr("No trash is available (send2trash, gio, trash-put). Originals are kept and "
                                    "listed instead of being deleted."))
        return info

    def _check(self) -> tuple[str | None, str | None, object]:
        """(error, busy, saved state) for the chosen folder: what start()
        needs, without folder_info's scan of the tree."""
        from . import orchestrator

        if self.source is None:
            return tr("Choose the folder to convert."), None, None
        if not self.source.is_dir():
            return tr("Folder not found: {path}", path=self.source), None, None
        if self.target is not None and self.target == self.source:
            self.target = None
        state, busy = orchestrator._pick_state(orchestrator.Request(self.settings, str(self.source), None))
        return None, busy, state

    def cached(self, settings: Settings) -> dict:
        """Per folder, the (images, videos) the stages' caches would skip with
        *settings* (whether the caches are used at all is the page's to show)."""
        view = getattr(self, "_cache_view", None)
        counts = view.counts(settings) if view is not None else {}
        return {"root": list(counts.get(folders.ROOT, (0, 0))),
                "tree": {rel: list(c) for rel, c in counts.items() if rel != folders.ROOT}}

    def cached_for(self, values: dict) -> dict:
        """cached() with the form's values; invalid ones keep their setting."""
        return self.cached(self._valid(values))

    def _valid(self, values: dict) -> Settings:
        s, errors = _settings_from(self.settings, values)
        if errors:
            s, _ = _settings_from(self.settings, {k: v for k, v in values.items() if k not in errors})
        return s

    def folder_files(self, rel: str, values: dict) -> dict:
        """The files directly in a folder of the tree, and why a run with the
        form's values would leave one alone: known from an earlier run, or too small."""
        s = self._valid(values)
        view = getattr(self, "_cache_view", None)
        known = view.known(s) if view is not None and s.use_cache else lambda path, is_video: False
        out = []
        for path, is_video in folders.folder_files(getattr(self, "_found", []), rel):
            try:
                size = path.stat().st_size
            except OSError:
                continue                  # gone since the folder was read
            why = ""
            if known(path, is_video):
                why = "cached"
            elif is_video and not s.clip_stage and size < s.min_size_mb * 1024 * 1024:
                why = "small"
            out.append({"name": path.name, "video": is_video, "size": size, "why": why})
        return {"files": out}

    def setup(self) -> dict:
        return {"folder": self.folder_info(), "schema": questions.schema(self.settings, self.origins)}

    def set_folder(self, source: str, target: str) -> dict:
        with self._cond:
            if self.phase != "setup":
                raise ApiError(409, tr("A run is going on."))
        self.source = self._inside(source) if source.strip() else None
        self.target = self._inside(target) if target.strip() else None
        self._folder_choice()
        self._picked = {}
        self.bump()
        return self.setup()

    def _inside(self, raw: str) -> Path:
        """A folder from the page; in server mode only inside the root."""
        path = user_path(raw).absolute()
        if self.mode is not None:
            try:
                self.mode.inside(path)
            except servermode.OutsideRoot as exc:
                raise _outside(path, self.mode) from exc
        return path

    # the trash (server mode)
    def trash(self) -> dict:
        assert self.mode is not None
        return {"root": str(self.mode.root), "days": self.trash_days,
                "recycleBin": trashview.use_recycle_bin and bool(trashview.recycle_bins(self.mode.root)),
                "entries": [trashview.as_json(e, self.mode.root) for e in trashview.entries(self.mode.root)]}

    def trash_change(self, action: str, ids) -> dict:
        """Restore or delete for good, not while a run goes on (it may be
        working on those very files' folders)."""
        assert self.mode is not None
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids) or not ids:
            raise ApiError(400, tr("Choose at least one file."))
        with self._cond:
            if self.phase == "running" or self._starting:
                raise ApiError(409, tr("A run is going on: change the trash when it has finished."))
        if action == "restore":
            done, problems = trashview.restore(self.mode.root, ids)
            for path in done:
                _say(tr("Restored from the trash: {path}", path=path))
            count = len(done)
        else:
            count, problems = trashview.delete(self.mode.root, ids)
            _say(tr("Deleted {n} file(s) from the trash for good.", n=count))
        return {"count": count, "problems": problems, **self.trash()}

    def _folder_choice(self) -> None:
        """The folder choice belongs to the folder it was given with (keepbest's,
        the command line's); another one starts without it. The config file's stays for all."""
        if self._choices is None or self._first_source is None:
            return
        for name, (value, origin) in self._choices[self.source == self._first_source].items():
            setattr(self.settings, name, value)
            if origin is None:
                self.origins.pop(name, None)
            else:
                self.origins[name] = origin

    # the defaults: what the config file says, without this start's environment and options
    def _saved_settings(self) -> tuple[Settings, dict[str, str]]:
        origins: dict[str, str] = {}
        try:
            settings, _, _ = load_settings(self.config, ignore_env=tuple(RULES), origins=origins)
        except SettingsError as exc:
            raise ApiError(409, " ".join(exc.messages)) from exc
        return settings, origins

    def defaults(self) -> dict:
        settings, origins = self._saved_settings()
        return {"path": str(config_file(self.config)), "schema": questions.schema(settings, origins),
                "overridden": sorted(n for n, origin in self.origins.items()
                                     if origin in ("env", "cli") and n not in FOLDER_CHOICE)}

    def save_defaults(self, values: dict) -> dict:
        """Into the config file, and into the form: this start's environment
        and options keep their place above it, and the folder choice stays
        with its folder."""
        with self._cond:
            if self.phase != "setup":
                raise ApiError(409, tr("A run is going on."))
        values = {k: v for k, v in values.items() if k not in FOLDER_CHOICE}
        saved, _ = self._saved_settings()
        settings, errors = self._checked(saved, values)
        if errors:
            raise ApiError(400, tr("Some settings are not valid."), {"fields": errors})
        changed = {n: getattr(settings, n) for n in values if getattr(settings, n) != getattr(saved, n)}
        try:
            path = save_config(changed, self.config)
        except (OSError, ValueError) as exc:
            raise ApiError(500, tr("Could not save the settings: {error}", error=exc)) from exc
        defaults = Settings()
        with self._cond:
            for name, value in changed.items():
                if self.origins.get(name) in ("env", "cli"):
                    continue
                setattr(self.settings, name, value)
                if value == getattr(defaults, name):
                    self.origins.pop(name, None)
                else:
                    self.origins[name] = "config"
        if "language" in changed:
            i18n.set_default(i18n.choose(self.settings.language, i18n.environment()))
        self.bump()
        return {"path": str(path), "changed": sorted(changed)}

    def _checked(self, base: Settings, values: dict) -> tuple[Settings, dict[str, str]]:
        """_settings_from, and in server mode no file outside the root: the
        log is renamed and written anew, x265 writes what its options name.
        What the server was started with stays allowed."""
        settings, errors = _settings_from(base, values)
        if self.mode is not None:
            for name in ("log_file", "journal_file"):
                value = getattr(settings, name)
                if isinstance(value, str) and value != getattr(base, name) and not self.mode.is_inside(Path(value)):
                    errors[name] = tr("must be inside {root}", root=self.mode.root)
            if settings.cpu_x265_params != base.cpu_x265_params:
                if refused := x265_refused(settings.cpu_x265_params):
                    errors["cpu_x265_params"] = tr("not allowed on a server: {names}", names=', '.join(refused))
        return settings, errors

    # running
    def start(self, body: dict) -> None:
        with self._cond:
            if self.phase == "running" or self._starting:
                raise ApiError(409, tr("A run is going on."))
            if self._updating():
                raise ApiError(409, tr("media-optimizer is being updated; it starts again in a moment."))
            self._starting = True
        try:
            self._start(body)
        finally:
            with self._cond:
                self._starting = False

    def _start(self, body: dict) -> None:
        error, busy, state = self._check()
        if error:
            raise ApiError(400, error)
        if busy:
            raise ApiError(409, busy)
        mode = body.get("mode", "new")
        if state is not None and mode not in ("resume", "reset"):
            raise ApiError(409, tr("This folder has an interrupted run: resume it or start over."))
        s, errors = self._checked(self.settings, body.get("settings") or {})
        if errors:
            raise ApiError(400, tr("Some settings are not valid."), {"fields": errors})
        picked = _picked(body.get("files"))
        chosen = None
        if picked and not (mode == "resume" and state is not None):       # a resumed run has its own
            chosen = folders.chosen_paths(self.source, s, picked)
            if not chosen:
                raise ApiError(400, tr("No files are chosen."))
        self._tmp = tempfile.TemporaryDirectory(prefix="mo_web_")
        events_file = Path(self._tmp.name) / "events.jsonl"
        events_file.touch()
        # A resumed run keeps its own target and settings, whatever the form says;
        # the child refuses to resume when it is asked for others.
        target, delete = str(self.target or ""), s.delete_original
        if mode == "resume" and state is not None:
            target, delete = state.output or "", state.settings.get("delete_original")
            s.delete_original = delete
        cmd = self.command(mode, bool(body.get("dry_run")), events_file, target)
        if chosen is not None:
            list_file = Path(self._tmp.name) / "files.txt"
            list_file.write_bytes(b"".join(os.fsencode(p) + b"\0" for p in chosen))
            cmd += ["--files-from", str(list_file)]
        env = {**os.environ, **to_env(s), "COLUMNS": str(LOG_COLUMNS)}
        if s.language == i18n.SYSTEM:
            env["MO_LANGUAGE"] = i18n.language()     # the page's: on a server, this browser's
        env.pop(safety.RECYCLE_ENV, None)
        if trashview.use_recycle_bin:
            env[safety.RECYCLE_ENV] = "1"
        master, slave = os.openpty()
        try:
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 40, LOG_COLUMNS, 0, 0))
        except OSError:
            pass
        try:
            child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=slave, stderr=slave, env=env,
                                     close_fds=True, start_new_session=True)      # stop() alone reaches it
        except OSError as exc:
            os.close(master)
            os.close(slave)
            raise ApiError(500, tr("Could not start the run: {error}", error=exc)) from exc
        os.close(slave)
        with self._cond:
            self.child, self.phase, self.code, self.stopping, self.background = child, "running", None, False, False
            self.log, self.progress = Log(), Progress()
            self.run_number += 1
            self._last = {"settings": body.get("settings") or {}, "files": picked, "mode": mode, "dry_run": bool(body.get("dry_run")),
                          "real": {"target": target, "deletes": not target if delete is None else delete}}
        self.bump()
        reader = threading.Thread(target=self._read_output, args=(master,), name="mo-web-output", daemon=True)
        tail = threading.Thread(target=self._read_events, args=(events_file, child), name="mo-web-events",
                                daemon=True)
        reader.start()
        tail.start()
        threading.Thread(target=self._wait, args=(child, reader, tail), name="mo-web-wait", daemon=True).start()

    def command(self, mode: str, dry_run: bool, events_file: Path, target: str) -> list[str]:
        """The run the page starts: the real program, asking nothing."""
        cmd = [sys.executable, "-m", "media_optimizer", "run", "-y", str(self.source)]
        if target:
            cmd.append(target)
        if mode == "reset":
            cmd.append("--reset")
        if dry_run:
            cmd.append("-n")
        if self.results is not None:
            cmd += ["--results", str(self.results)]
        return cmd + ["--events", str(events_file)]

    def _real_run(self) -> dict | None:
        """What a real run after this finished preview would do; None without one."""
        last = self._last
        if last is None or not last["dry_run"] or self.phase != "finished" or self.code not in (0, 3):
            return None
        return last["real"]

    def run_for_real(self) -> None:
        """The preview again as a real run: the form's values exist only in the run."""
        with self._cond:
            if self._real_run() is None:
                raise ApiError(409, tr("There is no finished preview to run for real."))
            last = self._last
        self.start({"settings": last["settings"], "files": last.get("files"), "mode": last["mode"], "dry_run": False})

    def back_to_form(self) -> None:
        """Back to the form with the values the last run had."""
        with self._cond:
            last = self._last
            if self.phase != "finished" or last is None:
                raise ApiError(409, tr("The run has not finished."))
            settings, _ = _settings_from(self.settings, last["settings"])
            for name in last["settings"]:
                if getattr(settings, name, None) != getattr(self.settings, name, None):
                    self.origins.pop(name, None)      # chosen on the form now
            self.settings, self.dry_run, self.reset = settings, last["dry_run"], last["mode"] == "reset"
            self._picked = last.get("files") or {}
            self.phase = "setup"
        self.bump()

    def files(self, stage: str, which: str) -> dict:
        """All the files of a stage with one ending ("dry", "skipped:long", ...),
        by their path in the source folder. Not in the state the page polls: a
        run can have 100 000 of them."""
        with self._cond:
            files = list(self.progress.groups.get(stage, {}).get(which, ()))
        source = str(self.source) if self.source else ""
        return {"files": sorted(os.path.relpath(f, source) if source else f for f in files)}

    def keep_in_background(self) -> None:
        with self._cond:
            if self.phase != "running":
                raise ApiError(409, tr("No run is going on."))
            self.background = True
        self.bump()

    def summary(self) -> str:
        """One line for the notification."""
        converted = before = after = failed = 0
        for st in self.progress.stages.values():
            converted += st["outcomes"].get("converted", 0)
            failed += st["outcomes"].get("failed", 0)
            before += st["before"]
            after += st["after"]
        if self.code == 130:
            return tr("Stopped; the next start offers to resume.")
        parts = [trn("{n} file converted", "{n} files converted", converted)]
        if before > after:
            parts.append(tr("{size} saved", size=_bytes(before - after)))
        if failed:
            parts.append(tr("{n} failed", n=failed))
        if self.code not in (0, 3):
            parts.append(tr("exit code {code}", code=self.code))
        return ", ".join(parts) + "."

    def _read_output(self, master: int) -> None:
        try:
            while True:
                try:
                    data = os.read(master, 65536)
                except OSError:           # EIO: the child closed the terminal
                    break
                if not data:
                    break
                with self._cond:
                    self.log.feed(data)
                self.bump()
        finally:
            os.close(master)

    def _read_events(self, path: Path, child: subprocess.Popen) -> None:
        with open(path, "rb") as fh:
            pending = b""
            while True:
                ended = child.poll() is not None      # before the read: what it wrote last is read
                chunk = fh.read()
                if chunk:
                    pending += chunk
                    *lines, pending = pending.split(b"\n")
                    with self._cond:
                        for line in lines:
                            try:
                                ev = json.loads(line)
                            except ValueError:
                                continue
                            self.progress.apply(ev)
                            if ev.get("event") == "done" and ev.get("stage") == "video":
                                self.progress.finish_job(ev.get("src"))
                    self.bump()
                elif ended:
                    break
                else:
                    time.sleep(0.2)

    def _wait(self, child: subprocess.Popen, reader: threading.Thread, tail: threading.Thread) -> None:
        code = child.wait()
        reader.join(timeout=5)
        tail.join(timeout=5)
        with self._cond:
            self.code, self.phase, self.stopping = _exit_code(code, self.stopping), "finished", False
            if self._tmp is not None:
                self._tmp.cleanup()
                self._tmp = None
        self.bump()

    def stop(self) -> bool:
        """Ctrl+C for the run: it saves its state and ends with 130."""
        with self._cond:
            child = self.child
            if self.phase != "running" or child is None or child.poll() is not None:
                return False
            self.stopping = True
        try:
            child.send_signal(signal.SIGINT)
        except OSError:
            return False
        self.bump()
        return True

    def end_run(self) -> None:
        """This program is told to end: stop the run, which saves its state,
        and take over its exit code. The signal may have come for us alone (a
        service manager, a container's init), so the run isn't left to notice."""
        with proc.shielded():
            child = self.child
            if child is None or child.poll() is not None:
                self.code = 130 if self.code is None else self.code
                return
            stopped = self.stop()
            try:
                child.wait(timeout=120)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()
            self.code = _exit_code(child.returncode, stopped)

    def again(self) -> None:
        """Back to the form for another folder."""
        with self._cond:
            if self.phase != "finished":
                raise ApiError(409, tr("The run has not finished."))
            self.phase = "setup"
            self._picked = {}
        self.bump()

    def quit(self) -> None:
        """The page's "Close" before or after a run."""
        with self._cond:
            if self.phase == "running":
                raise ApiError(409, tr("A run is going on: stop it first."))
            if self.code is None:
                self.code = RC_OK
            self.phase = "finished"
        self.bump()


LOG_COLUMNS = 110


def _exit_code(code: int, stopped: bool) -> int:
    """A run stopped while it was still starting, before its own handlers
    (cli.install_signal_handlers), is ended by the signal itself, or by
    Python with 1 while that loads its modules."""
    return RC_INTERRUPTED if stopped and code in (-signal.SIGINT, RC_CANNOT_START) else code


def _outside(path: Path, mode: servermode.ServerMode) -> ApiError:
    return ApiError(403, tr("'{path}' is outside {root}, the only folder this server shows.", path=path,
                            root=mode.root))


def list_folders(raw: str, settings: Settings, mode: servermode.ServerMode | None = None) -> dict:
    """Subfolders of *raw* for the folder picker: the browser can't hand out
    paths, so the server lists them (keepbest's). Names of folders only, never
    of files; a symlink stays as it was reached, its path goes on to the form.
    In server mode only inside the root, which is also Home."""
    if mode is not None:
        start = raw.strip() or mode.root
    else:
        start = raw.strip() or files.suggested_source() or Path.home()
    path = Path(os.path.normpath(user_path(start).absolute()))
    if mode is not None:
        try:
            mode.inside(path)
        except servermode.OutsideRoot as exc:
            raise _outside(path, mode) from exc
    try:
        entries = sorted(path.iterdir(), key=lambda p: p.name.lower())
    except OSError as exc:
        raise ApiError(400, tr("Cannot open '{path}': {error}", path=path, error=exc.strerror or exc)) from exc
    images = files.extension_matcher(folders.IMAGE_EXTS)
    videos = files.extension_matcher(settings.video_extensions, exclude_parts=True)
    dirs, media = [], 0
    for entry in entries:
        if entry.name.startswith("."):
            continue
        try:
            if entry.is_dir():
                dirs.append({"name": entry.name, "path": str(entry)})
            elif images(entry.name) or videos(entry.name):
                media += 1
        except OSError:
            continue
    top = path.parent == path or (mode is not None and path.resolve() == mode.root)
    return {"path": str(path), "parent": "" if top else str(path.parent),
            "dirs": dirs[:MAX_FOLDER_ENTRIES], "truncated": len(dirs) > MAX_FOLDER_ENTRIES, "mediaFiles": media,
            "protected": files.protected_folder(path), "home": str(mode.root if mode else Path.home())}


def _bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024:
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def _settings_from(base: Settings, values: dict) -> tuple[Settings, dict[str, str]]:
    """The form's values, checked by the same rules as a config file."""
    s = copy.deepcopy(base)
    errors: dict[str, str] = {}
    for name, value in values.items():
        if name not in RULES:
            errors[name] = tr("unknown setting")
            continue
        rule = RULES[name]
        base_kind = rule[1][0] if rule[0] == "opt" else rule[0]
        if base_kind == "num" and isinstance(value, int) and not isinstance(value, bool):
            value = float(value)
        if not check_value(rule, value):
            errors[name] = tr("expected {rule}", rule=describe(rule))
            continue
        setattr(s, name, value)
    return s, errors


def _picked(value) -> dict[str, dict]:
    """The page's folders with single files chosen: {folder: {"only": [names]} or {"without": [names]}}."""
    if not value:
        return {}
    ok = isinstance(value, dict) and all(
        isinstance(part, dict) and len(part) == 1 and next(iter(part)) in ("only", "without")
        and isinstance(names := next(iter(part.values())), list) and all(isinstance(n, str) for n in names)
        for part in value.values())
    if not ok:
        raise ApiError(400, tr("The choice of files is not valid."))
    return {rel: {kind: sorted(set(names)) for kind, names in part.items()} for rel, part in value.items()}


# --- HTTP ------------------------------------------------------------------------
# What only a media-optimizer on this computer does: nothing in server mode.
# Quit stays for a page another program (keepbest) opened: its "Back to" ends it.
_DESKTOP_ONLY = {"/api/update", "/api/background"}
# What the login page needs before anyone has logged in (server mode, own password).
_LOGIN_FILES = {"login.html", "login.js", "i18n.js", "base.css", "style.css", "logo.svg", "icon.svg"}
_IN_HTML = re.compile(r"\{\{(.+?)\}\}")


def _translated(page: str) -> str:
    """An HTML file of static/ in the request's language: {{texts}} in it
    are translated, @catalogue@ is what the page's own code translates with."""
    page = _IN_HTML.sub(lambda match: html.escape(tr(match.group(1))), page)
    return page.replace("@language@", i18n.language().replace("_", "-")).replace(
        "@catalogue@", i18n.page_catalogue(i18n.language()))


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, session: Session, token: str, port: int = 0,
                 mode: servermode.ServerMode | None = None) -> None:
        self.mode = mode
        self.logins = servermode.Logins(mode.password) if mode is not None and mode.password else None
        if mode is not None and ":" in mode.host:
            self.address_family = socket.AF_INET6
        super().__init__((mode.host, mode.port) if mode is not None else ("127.0.0.1", port), _Handler)
        self.session = session
        self.token = token
        self.stop = threading.Event()
        self.last_contact: float | None = None
        self.closing_at: float | None = None

    @property
    def port(self) -> int:
        return self.server_address[1]

    def contact(self) -> None:
        self.last_contact = time.monotonic()
        self.closing_at = None

    def page_gone(self) -> bool:
        now = time.monotonic()
        if self.closing_at is not None and now - self.closing_at > CLOSE_GRACE:
            return True
        return self.last_contact is not None and now - self.last_contact > HEARTBEAT_TIMEOUT


class _Handler(BaseHTTPRequestHandler):
    server: _Server
    server_version = NAME

    def log_message(self, format: str, *args) -> None:  # noqa: A002 - the base class's name
        log.debug("web: " + format, *args)

    def do_GET(self) -> None:
        self._dispatch("GET")

    def do_POST(self) -> None:
        self._dispatch("POST")

    def _host_ok(self) -> bool:
        # A page elsewhere could reach 127.0.0.1 through a name it controls
        # (DNS rebinding); the Host header then carries that name.
        host = self.headers.get("Host", "")
        if self.server.mode is not None:
            return self.server.mode.host_ok(host)
        return host in (f"127.0.0.1:{self.server.port}", f"localhost:{self.server.port}")

    def _cookie_token(self) -> str:
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == cookie_name(self.server.port):
                return value
        return ""

    def _authorized(self) -> bool:
        mode = self.server.mode
        if mode is None:
            return hmac.compare_digest(self._cookie_token().encode(), self.server.token.encode())
        if mode.proxy_key:
            return True  # the proxy logged in; _dispatch checked its key on every request
        return self.server.logins is not None and self.server.logins.valid(self._cookie_token())

    def _refusal(self) -> ApiError:
        if self.server.mode is None:
            return ApiError(403, tr("Open media-optimizer through the address it printed in the terminal."))
        return ApiError(403, tr("Log in first."))

    def _check_origin(self) -> None:
        host, origin, mode = self.headers.get("Host", ""), self.headers.get("Origin", ""), self.server.mode
        if not (mode.origin_ok(origin, host) if mode is not None else origin == f"http://{host}"):
            raise ApiError(403, tr("Requests must come from media-optimizer's own page."))

    def _declared_length(self) -> int | None:
        """The request's Content-Length, None if it is not a number of 0 or more."""
        value = (self.headers.get("Content-Length") or "0").strip()
        return int(value) if value.isascii() and value.isdigit() else None

    def _body(self, json_required: bool) -> dict:
        self._check_origin()
        length = self._declared_length()
        if length is None:
            # rfile.read(-1) would wait until the client closes the connection.
            raise ApiError(400, tr("Invalid Content-Length."))
        if length > MAX_BODY:
            raise ApiError(413, tr("Request too large."))
        raw = self.rfile.read(length) if length else b""
        self._body_read = True
        if not json_required:
            return {}
        # A form on another site cannot send this type without asking first.
        if not self.headers.get("Content-Type", "").startswith("application/json"):
            raise ApiError(415, tr("Expected JSON."))
        try:
            data = json.loads(raw or b"{}")
        except ValueError as exc:
            raise ApiError(400, tr("Invalid JSON: {error}", error=exc)) from exc
        if not isinstance(data, dict):
            raise ApiError(400, tr("Expected a JSON object."))
        return data

    def _send(self, status: int, body: bytes, content_type: str, headers: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, status: int, data) -> None:
        # ensure_ascii: file names that are not valid UTF-8 (surrogates) still encode.
        self._send(status, json.dumps(data, ensure_ascii=True).encode("ascii"), "application/json; charset=utf-8")

    def _discard_body(self) -> None:
        """Read and drop a body that an error answer left unread. Closing a
        socket with unread data sends a reset, and a client still writing the
        body (a browser does) then fails with a network error instead of
        reading the answer. Bounded in bytes and time: beyond them the
        connection closes as before."""
        if self.command != "POST" or self._body_read:
            return
        self._body_read = True
        left = min(self._declared_length() or 0, DISCARD_BYTES)
        if not left:
            return
        deadline = time.monotonic() + DISCARD_SECONDS
        try:
            while left > 0:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    break
                self.connection.settimeout(remaining)
                chunk = self.rfile.read1(min(left, 65536))
                if not chunk:
                    break
                left -= len(chunk)
        except OSError:
            pass  # a timeout or a gone client: the connection closes either way
        self.close_connection = True

    def _language(self) -> str:
        """The language this request is answered in (lyrembed's). On this
        computer the system's, and the browser's where that says nothing; in
        server mode the browser's, as the system there is the server's."""
        setting = self.server.session.settings.language
        browser = i18n.accepted(self.headers.get("Accept-Language", ""))
        if self.server.mode is None:
            return i18n.choose(setting, i18n.environment(), browser)
        return i18n.choose(setting, browser, i18n.environment())

    def _dispatch(self, method: str) -> None:
        self._body_read = False
        i18n.use(self._language())
        try:
            mode = self.server.mode
            if not self._host_ok():
                if mode is not None:
                    raise ApiError(400, tr("media-optimizer doesn't answer to this address: open it at one it "
                                           "printed at the start (the names given with --allow-host, or "
                                           "localhost)."))
                raise ApiError(400, tr("Unexpected host."))
            if mode is not None and mode.proxy_key and not mode.proxied(self.headers.get(servermode.PROXY_HEADER)):
                # Every request, the static files too: nothing is served around the proxy.
                raise ApiError(403, tr("Open media-optimizer through the home network's login."))
            url = urlsplit(self.path)
            if method == "GET" and url.path == "/":
                self._index(url.query)
                return
            if self.server.logins is not None:
                if method == "GET" and url.path.startswith("/static/") and url.path[8:] in _LOGIN_FILES:
                    self._static(url.path[len("/static/"):])
                    return
                if method == "POST" and url.path == "/api/login":
                    self._login(self._body(json_required=True))
                    return
            if not self._authorized():
                raise self._refusal()
            if method == "GET" and url.path.startswith("/static/"):
                self._static(url.path[len("/static/"):])
                return
            if not url.path.startswith("/api/"):
                raise ApiError(404, tr("Not found."))
            if mode is not None and (url.path in _DESKTOP_ONLY or (
                    url.path == "/api/quit" and not self.server.session.back_url)):
                raise ApiError(404, tr("Not available when media-optimizer runs as a server."))
            if mode is None and url.path.startswith("/api/trash"):
                raise ApiError(404, tr("Not found."))
            if self.server.logins is not None and method == "POST" and url.path == "/api/logout":
                self._body(json_required=True)
                self._logout()
                return
            body = self._body(json_required=url.path != "/api/closing") if method == "POST" else {}
            self.server.contact()
            self._send_json(200, self._api(method, url.path, parse_qs(url.query), body))
            # Only once the answer is out: stopping first could end the
            # program while the answer is still being written.
            if url.path == "/api/closing":
                self.server.closing_at = time.monotonic()
            elif url.path == "/api/quit":
                self.wfile.flush()
                self.server.stop.set()
        except (BrokenPipeError, ConnectionResetError):
            return  # the page went away mid-answer (a closed tab, a reload)
        except (ApiError, SettingsError) as exc:
            if isinstance(exc, SettingsError):          # a home folder that isn't there
                exc = ApiError(400, " ".join(exc.messages))
            if self.path.startswith("/api/"):
                self._send_json(exc.status, {"error": exc.message, **exc.extra})
            else:
                self._send(exc.status, exc.message.encode("utf-8"), "text/plain; charset=utf-8")
            self._discard_body()
        except Exception as exc:  # a bug must not kill the server thread silently
            log.exception("web request failed: %s %s", method, self.path)
            self._send_json(500, {"error": tr("Internal error: {error}", error=exc)})
            self._discard_body()

    def _login(self, body: dict) -> None:
        logins, mode = self.server.logins, self.server.mode
        assert logins is not None and mode is not None
        try:
            token = logins.attempt(self.client_address[0], str(body.get("password", "")))
        except servermode.TooManyTries as exc:
            message = tr("Too many wrong passwords; try again in {seconds} s.", seconds=f"{exc.seconds:.0f}")
            self._send(429, json.dumps({"error": message}).encode(), "application/json; charset=utf-8",
                       {"Retry-After": str(max(1, int(exc.seconds + 0.999)))})
            return
        if token is None:
            raise ApiError(403, tr("That isn't the password."))
        self._send(200, b'{"ok": true}', "application/json; charset=utf-8", {
            "Set-Cookie": f"{cookie_name(self.server.port)}={token}{mode.cookie_flags()}"})

    def _logout(self) -> None:
        logins, mode = self.server.logins, self.server.mode
        assert logins is not None and mode is not None
        logins.logout(self._cookie_token())
        self._send(200, b'{"ok": true}', "application/json; charset=utf-8", {
            "Set-Cookie": f"{cookie_name(self.server.port)}=;{mode.cookie_flags()[1:]}; Max-Age=0"})

    def _index(self, query: str) -> None:
        if self.server.mode is not None:
            # No token in addresses: the proxy's login or the login page.
            self._static("index.html" if self._authorized() else "login.html")
            return
        given = (parse_qs(query).get("token") or [""])[0]
        if given and hmac.compare_digest(given.encode(), self.server.token.encode()):
            self._send(303, b"", "text/plain", {
                "Location": "/",
                "Set-Cookie": f"{cookie_name(self.server.port)}={self.server.token}; HttpOnly; SameSite=Strict; Path=/",
            })
            return
        if not self._authorized():
            raise ApiError(403, tr("Open media-optimizer through the address it printed in the terminal."))
        self._static("index.html")

    def _static(self, name: str) -> None:
        target = (STATIC_DIR / name).resolve()
        if STATIC_DIR.resolve() not in target.parents or not target.is_file():
            raise ApiError(404, tr("Not found."))
        content_type = _CONTENT_TYPES.get(target.suffix)
        if content_type is None:
            raise ApiError(404, tr("Not found."))
        headers = {"Content-Security-Policy": _CSP} if target.suffix == ".html" else None
        data = target.read_bytes()
        if target.suffix == ".html":
            data = _translated(data.decode("utf-8")).encode("utf-8")
        self._send(200, data, content_type, headers)

    def _api(self, method: str, path: str, query: dict, body: dict):
        session = self.server.session
        if method == "GET" and path == "/api/state":
            since = (query.get("since") or ["0"])[0]
            since_rev = int(since) if since.isdigit() else 0
            log_from = (query.get("log") or ["0"])[0]
            log_run = (query.get("run") or ["0"])[0]
            # Long poll: wait briefly for something new, so progress shows
            # without the page asking ten times a second.
            session.wait_for_change(since_rev, timeout=5.0 if since_rev else 0)
            return session.snapshot(int(log_from) if log_from.isdigit() else 0,
                                    int(log_run) if log_run.isdigit() else 0)
        if method == "GET" and path == "/api/setup":
            return session.setup()
        if method == "GET" and path == "/api/folders":
            return list_folders((query.get("path") or [""])[0], session.settings, self.server.mode)
        if method == "GET" and path == "/api/trash":
            return session.trash()
        if method == "POST" and path in ("/api/trash/restore", "/api/trash/delete"):
            return session.trash_change(path.rsplit("/", 1)[1], body.get("ids"))
        if method == "POST" and path == "/api/folder":
            return session.set_folder(str(body.get("source") or ""), str(body.get("target") or ""))
        if method == "POST" and path == "/api/cached":
            values = body.get("settings")
            return session.cached_for(values if isinstance(values, dict) else {})
        if method == "POST" and path == "/api/folder/files":
            values = body.get("settings")
            return session.folder_files(str(body.get("rel") or "."), values if isinstance(values, dict) else {})
        if method == "GET" and path == "/api/files":
            return session.files((query.get("stage") or [""])[0], (query.get("which") or [""])[0])
        if method == "GET" and path == "/api/defaults":
            return session.defaults()
        if method == "POST" and path == "/api/defaults":
            values = body.get("settings")
            return session.save_defaults(values if isinstance(values, dict) else {})
        if method == "POST" and path == "/api/start":
            session.start(body)
            return {"ok": True}
        if method == "POST" and path == "/api/stop":
            return {"stopped": session.stop()}
        if method == "POST" and path == "/api/background":
            session.keep_in_background()
            return {"ok": True}
        if method == "POST" and path == "/api/real":
            session.run_for_real()
            return {"ok": True}
        if method == "POST" and path == "/api/back":
            session.back_to_form()
            return {"ok": True}
        if method == "POST" and path == "/api/again":
            session.again()
            return {"ok": True}
        if method == "POST" and path == "/api/update":
            session.start_update()
            return {"ok": True}
        if method == "POST" and path == "/api/quit":
            session.quit()
            return {"ok": True}
        if method == "POST" and path in ("/api/ping", "/api/closing"):
            return {"ok": True}
        raise ApiError(404, tr("Not found."))


def _say(message: str) -> None:
    """A line for the terminal media-optimizer was started in."""
    print(message, flush=True)


class Watch:
    """What happens when the page goes away (checked once a second):
      - before or after a run: the program ends;
      - during a run: the run gets Ctrl+C (it saves its state, 130), unless
        "Keep running in the background" was chosen;
      - a background run that has ended: a notification with "Open", then
        wait for the page; seen again, the usual rules apply; not seen
        within BACKGROUND_WAIT, the program ends with the run's code."""

    def __init__(self, server: _Server, session: Session, url: str, notify=None) -> None:
        self.server = server
        self.session = session
        self.url = url
        self.notify = notify
        self.finished_at: float | None = None

    def tick(self) -> bool:
        """True when the program should end."""
        session, server = self.session, self.server
        gone = server.page_gone()
        if session.phase == "running":
            self.finished_at = None                   # a later run ends on its own terms
            if gone and not session.background and not session.stopping:
                session.stop()
            return False
        if session.background and session.phase == "finished":
            now = time.monotonic()
            if self.finished_at is None:
                self.finished_at = now
                self._notify()
            if server.last_contact is not None and server.last_contact > self.finished_at:
                session.background = False            # seen again: back to the usual rules
                return False
            return now - self.finished_at > BACKGROUND_WAIT
        return gone

    def _notify(self) -> None:
        from . import notify

        send = self.notify or notify.notify
        title = tr("media-optimizer finished") if self.session.code in (0, 3) else tr("media-optimizer stopped")
        send(title, self.session.summary(), icon=str(STATIC_DIR / "icon.svg"), action=tr("Open"),
             on_action=lambda: container.open_url(self.url))


def _check_for_update(session: Session) -> None:
    version = selfupdate.available()
    if version is not None:
        session.offer_update(version, selfupdate.how_installed(version))


def _server(session: Session, port: int) -> tuple[_Server, bool]:
    """The page's server; after an update on the address the old program had
    (True), so its tab carries on. Where *port* is taken, the system picks one."""
    restarted = os.environ.pop(RESTART_ENV, "")
    old_port, _, old_token = restarted.partition(" ")
    if old_port.isdigit() and old_token:
        try:
            return _Server(session, old_token, int(old_port)), True
        except OSError:
            pass
    token = secrets.token_urlsafe(24)
    try:
        return _Server(session, token, port), False
    except OSError:
        return _Server(session, token), False


def serve_network(session: Session, mode: servermode.ServerMode, trash_days: int | None = None) -> int:
    """Server mode: the page for the home network until Ctrl+C (a container's
    stop signal), or, for a page keepbest opened, until its "Back to". A run
    goes on without the page; nothing is checked for updates. With *trash_days*
    the trash is cleaned up by itself."""
    session.mode, session.trash_days = mode, trash_days
    server = _Server(session, "", mode=mode)
    thread = threading.Thread(target=server.serve_forever, name="media-optimizer-web", daemon=True)
    thread.start()
    names = mode.addresses()
    _say(ADDRESS_LINE.format(url=f"{mode.scheme}://{names[0]}/"))
    _say(tr("Server mode, behind the reverse proxy's login (its key on every request).") if mode.login == "proxy"
         else tr("Server mode, behind media-optimizer's own password."))
    _say(tr("Open it at: {addresses}", addresses=", ".join(f"{mode.scheme}://{h}/" for h in names)))
    _say(tr("It shows {root} and nothing outside it. Stop with Ctrl+C.", root=mode.root))
    cleaner = trashview.AutoEmpty(mode.root, trash_days, _say) if trash_days else None
    if cleaner is not None:
        _say(trn("Automatic clean-up of the trash is on: files are deleted for good after {n} day.",
                 "Automatic clean-up of the trash is on: files are deleted for good after {n} days.", trash_days))
        cleaner.start()
    else:
        _say(tr("Automatic clean-up of the trash is off (--trash-days DAYS switches it on)."))
    if trashview.use_recycle_bin:
        bins = [str(folder) for folder, _ in trashview.recycle_bins(mode.root)]
        _say(tr("Originals are moved to the NAS's recycle bin: {folders}. Without one above it, a file goes to the "
                "trash as usual.", folders=", ".join(bins)) if bins else
             tr("--recycle-bin: no {name} folder here that can be written to. Originals go to the trash as usual.",
                name=trashview.RECYCLE))
    try:
        while not server.stop.wait(1.0):
            pass
    except KeyboardInterrupt:
        session.end_run()
    finally:
        if cleaner is not None:
            cleaner.stop()
        server.shutdown()
        server.server_close()
    return RC_OK if session.code is None else session.code


def serve(session: Session, open_browser: bool = True, port: int = 0, check_updates: bool = False) -> int:
    """Run the page until it is closed; returns the exit code. With
    *check_updates* the page offers a newer version, and after installing it
    this process becomes the new one."""
    server, restarted = _server(session, port)
    token = server.token
    if restarted:  # the tab is still open
        open_browser = False
    url = f"http://127.0.0.1:{server.port}/?token={token}"
    thread = threading.Thread(target=server.serve_forever, name="media-optimizer-web", daemon=True)
    thread.start()
    _say(ADDRESS_LINE.format(url=url))
    opened = open_browser and container.open_url(url)
    if session.back_url:
        _say(tr("When the run is done, its page leads back to {name}.",
                name=session.back_name or tr("the previous page")))
    else:
        if not opened and not restarted:
            _say(tr("Open that address in your browser."))
        _say(tr("Close the page when done, or press Ctrl+C here."))
    sys.stdout.flush()
    if check_updates:
        threading.Thread(target=_check_for_update, args=(session,), name="mo-update-check", daemon=True).start()
    watch = Watch(server, session, url)
    try:
        while not server.stop.wait(1.0):
            if session.restart:  # the page sees that the program starts again, then waits for it
                server.stop.wait(RESTART_GRACE)
                break
            if watch.tick():
                break
    except KeyboardInterrupt:
        session.end_run()
    finally:
        server.shutdown()
        server.server_close()
    if session.restart:
        _say(tr("Starting media-optimizer {version}.", version=session.update["version"]))
        os.environ[RESTART_ENV] = f"{server.port} {token}"
        selfupdate.restart(selfupdate.restart_argv())
    return RC_OK if session.code is None else session.code
