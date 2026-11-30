"""Server mode: the page on the home network, for a container on a NAS.

Copied unchanged into cdport, keepbest and media-optimizer, like
container.py: it knows nothing about the program it serves. Without
--listen none of it runs, and the page is the local one (127.0.0.1 and the
printed token).

With --listen the page answers other devices, and every request has to show
that it went through a login:

- Behind the reverse proxy (<PROGRAM>_PROXY_KEY_FILE): the proxy logs in and
  adds its key to every request (X-Proxy-Key), replacing whatever the browser
  sent. A request without the key is refused, so a port reached around the
  proxy gives nothing away.
- Without a proxy (<PROGRAM>_PASSWORD_FILE): the program's own login page,
  a password, at most a few tries a minute per address, then a session cookie.

Exactly one of the two files; neither, no start. The settings come from the
command line and the environment, never from the config file the page edits:
the page must not be able to switch off its own login.

What stays from the local page: the Host check (DNS rebinding), the Origin
check on POSTs, JSON-only POSTs, the CSP. Paths the page or a program sends
must lie inside --root, after symlinks are resolved.

Programs (not browsers) use the network API with a key of their own
(Authorization: Bearer), listed in <PROGRAM>_API_KEYS_FILE: one "NAME KEY"
per line, # for comments, read again when the file changes. The API takes
no cookie and the page no key.
"""

from __future__ import annotations

import hmac
import os
import secrets
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urlsplit

PROXY_HEADER = "X-Proxy-Key"
# The login's limit: this many wrong passwords per address and minute, then
# that address waits until the minute is over.
LOGIN_TRIES = 5
LOGIN_WINDOW = 60.0
# Login sessions kept at once; the oldest goes first.
MAX_LOGINS = 64


class SetupError(Exception):
    """Server mode cannot start as asked; the message says why, for the terminal."""


class OutsideRoot(ValueError):
    """A path outside the folder the server may show."""


def parse_listen(value: str) -> tuple[str, int]:
    """ADDRESS:PORT, IPv6 in brackets: 0.0.0.0:8080, [::]:8080."""
    host, sep, port = value.rpartition(":")
    if not sep or not port.isdigit() or not 0 < int(port) < 65536 or not host:
        raise SetupError(f"--listen takes ADDRESS:PORT, such as 0.0.0.0:8080, not {value!r}")
    if host.startswith("[") and host.endswith("]"):
        host = host[1:-1]
    return host, int(port)


def read_secret(path: str, what: str) -> str:
    """A secret from a file (compose's secrets:), without the line end a
    shell's echo leaves; empty or unreadable is an error, never a silent
    empty password."""
    try:
        value = Path(path).read_text(encoding="utf-8").rstrip("\r\n")
    except OSError as exc:
        raise SetupError(f"Cannot read the {what} file {path}: {exc.strerror or exc}") from exc
    if not value.strip():
        raise SetupError(f"The {what} file {path} is empty.")
    return value


def _host_name(entry: str, port: int) -> str:
    """NAME or NAME:PORT as the Host header carries it; without a port, the
    one the server listens on."""
    name, sep, given = entry.rpartition(":")
    if sep and given.isdigit() and not name.endswith(":"):
        return entry.lower()
    return f"{entry.lower()}:{port}"


def local_return(url: str) -> bool:
    """A page on the computer whose browser shows ours (cdport's, for one):
    http, 127.0.0.1 or localhost, a port. The browser resolves it, not us."""
    try:
        parts = urlsplit(url)
        return parts.scheme == "http" and parts.hostname in ("127.0.0.1", "localhost") and parts.port is not None
    except ValueError:
        return False


@dataclass
class ServerMode:
    program: str
    host: str
    port: int
    root: Path
    allowed_hosts: frozenset[str]
    proxy_key: str = ""
    password: str = ""
    behind_https: bool = False
    allowed_returns: tuple[str, ...] = ()
    api_keys: "ProgramKeys | None" = None
    named: tuple[str, ...] = ()   # the --allow-host names, in their order

    def addresses(self) -> list[str]:
        """The names to print, the --allow-host ones first (the proxy's: the
        address another program reads from the first line), then the rest,
        localhost and 127.0.0.1 last."""
        rest = sorted((h for h in self.allowed_hosts if h not in self.named),
                      key=lambda h: (h.startswith(("localhost:", "127.0.0.1:")), h))
        return [*self.named, *rest]

    @property
    def https(self) -> bool:
        # The proxy that adds the key also speaks HTTPS (it has to: it logs in).
        return bool(self.proxy_key) or self.behind_https

    @property
    def scheme(self) -> str:
        return "https" if self.https else "http"

    @property
    def login(self) -> str:
        """Who logs in: "proxy" or "password"."""
        return "proxy" if self.proxy_key else "password"

    def host_ok(self, host: str) -> bool:
        return host.lower() in self.allowed_hosts

    def origin_ok(self, origin: str, host: str) -> bool:
        return bool(host) and origin == f"{self.scheme}://{host}"

    def proxied(self, value: str | None) -> bool:
        """The request came through the proxy: it carries the proxy's key."""
        return bool(self.proxy_key) and hmac.compare_digest((value or "").encode(), self.proxy_key.encode())

    def inside(self, path: Path) -> Path:
        """*path* resolved (symlinks followed), if it is the root or below it."""
        resolved = path.expanduser().resolve()
        if resolved != self.root and self.root not in resolved.parents:
            raise OutsideRoot(f"'{path}' is outside {self.root}, the only folder this server shows.")
        return resolved

    def is_inside(self, path: Path) -> bool:
        try:
            self.inside(path)
        except (OutsideRoot, OSError, RuntimeError):
            return False
        return True

    def relative(self, raw: str) -> Path:
        """A folder a program names relative to the root ("Artist/Album"; ""
        is the root). An absolute path is taken only inside the root, for
        callers that mount the share at the same path."""
        raw = raw.strip()
        path = Path(raw)
        return self.inside(path if path.is_absolute() else self.root / path)

    def return_ok(self, url: str) -> bool:
        return local_return(url) or url in self.allowed_returns

    def cookie_flags(self) -> str:
        return "; HttpOnly; SameSite=Strict; Path=/" + ("; Secure" if self.https else "")


def from_options(program: str, listen: str, root: str | None, allow_hosts: list[str] | None = None,
                 behind_https: bool = False, allow_returns: list[str] | None = None,
                 environ: dict | None = None) -> ServerMode:
    """Server mode from the command line and the environment; SetupError
    says what is missing or wrong."""
    environ = os.environ if environ is None else environ
    host, port = parse_listen(listen)
    if not root:
        raise SetupError("--listen needs --root FOLDER: the only folder the page may open.")
    root_path = Path(root).expanduser()
    if not root_path.is_dir():
        raise SetupError(f"--root {root}: no such folder.")
    prefix = program.upper().replace("-", "_")
    proxy_file = environ.get(f"{prefix}_PROXY_KEY_FILE", "")
    password_file = environ.get(f"{prefix}_PASSWORD_FILE", "")
    if proxy_file and password_file:
        raise SetupError(f"Set {prefix}_PROXY_KEY_FILE or {prefix}_PASSWORD_FILE, not both: "
                         "the login is either the proxy's or the program's own.")
    if not proxy_file and not password_file:
        raise SetupError(f"Server mode needs a login: {prefix}_PROXY_KEY_FILE (behind the reverse proxy) "
                         f"or {prefix}_PASSWORD_FILE (the program's own password), each naming a file.")
    proxy_key = read_secret(proxy_file, "proxy key") if proxy_file else ""
    password = read_secret(password_file, "password") if password_file else ""
    if behind_https and proxy_key:
        raise SetupError("--behind-https goes with the password: behind the proxy's login HTTPS is a given.")
    named = tuple(dict.fromkeys(_host_name(entry, port) for entry in (allow_hosts or []) if entry.strip()))
    hosts = set(named) | {f"localhost:{port}", f"127.0.0.1:{port}"}
    if host not in ("0.0.0.0", "::", ""):
        hosts.add(f"[{host}]:{port}" if ":" in host else f"{host}:{port}")
    returns = tuple(allow_returns or [])
    for url in returns:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise SetupError(f"--allow-return {url}: give a full address, such as https://nas.local:8446/")
    keys_file = environ.get(f"{prefix}_API_KEYS_FILE", "")
    api_keys = ProgramKeys(Path(keys_file)) if keys_file else None
    if api_keys is not None:
        api_keys.check()
    return ServerMode(program=program, host=host, port=port, root=root_path.resolve(),
                      allowed_hosts=frozenset(hosts), proxy_key=proxy_key, password=password,
                      behind_https=behind_https, allowed_returns=returns, api_keys=api_keys, named=named)


class ProgramKeys:
    """The network API's keys, one per program (cdport, Jewelcase), from a
    file the owner keeps: "NAME KEY" per line. Read again when it changes,
    so a key is added or revoked without a restart."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._stamp: tuple[int, int] | None = None
        self._keys: dict[str, str] = {}
        self._lock = threading.Lock()

    def check(self) -> None:
        """Read the file now; SetupError if it can't be read or a line is wrong."""
        with self._lock:
            self._load(strict=True)

    def _load(self, strict: bool = False) -> None:
        try:
            stat = self.path.stat()
            stamp = (stat.st_mtime_ns, stat.st_size)
            if stamp == self._stamp:
                return
            lines = self.path.read_text(encoding="utf-8").splitlines()
        except OSError as exc:
            if strict:
                raise SetupError(f"Cannot read the API keys file {self.path}: {exc.strerror or exc}") from exc
            self._keys, self._stamp = {}, None   # gone: no key is valid any more
            return
        keys = {}
        for number, line in enumerate(lines, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if len(parts) != 2 or len(parts[1]) < 16:
                if strict:
                    raise SetupError(f"{self.path}, line {number}: expected NAME KEY, with a key of at "
                                     "least 16 characters.")
                continue
            keys[parts[1]] = parts[0]
        self._keys, self._stamp = keys, stamp

    def name(self, given: str) -> str | None:
        """The program a key belongs to, or None."""
        if not given:
            return None
        with self._lock:
            self._load()
            found = None
            for key, name in self._keys.items():
                if hmac.compare_digest(given.encode(), key.encode()):
                    found = name
            return found


class TooManyTries(Exception):
    def __init__(self, seconds: float) -> None:
        super().__init__(f"Too many wrong passwords; try again in {seconds:.0f} s.")
        self.seconds = seconds


@dataclass
class Logins:
    """The program's own login (no proxy): a password, then a random session
    value in the cookie, never the password itself."""

    password: str
    tries: int = LOGIN_TRIES
    window: float = LOGIN_WINDOW
    _sessions: dict[str, float] = field(default_factory=dict)
    _failures: dict[str, list[float]] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def attempt(self, address: str, given: str) -> str | None:
        """A new session value for the right password, None for a wrong one;
        TooManyTries once an address used up its tries in the window (the
        right password included: guessing must not get faster)."""
        now = time.monotonic()
        with self._lock:
            recent = [t for t in self._failures.get(address, []) if now - t < self.window]
            self._failures[address] = recent
            if len(recent) >= self.tries:
                raise TooManyTries(self.window - (now - recent[0]))
            if not hmac.compare_digest(given.encode(), self.password.encode()):
                recent.append(now)
                return None
            self._failures.pop(address, None)
            token = secrets.token_urlsafe(32)
            self._sessions[token] = now
            while len(self._sessions) > MAX_LOGINS:
                self._sessions.pop(next(iter(self._sessions)))
            return token

    def valid(self, token: str) -> bool:
        if not token:
            return False
        with self._lock:
            return any(hmac.compare_digest(token.encode(), known.encode()) for known in self._sessions)

    def logout(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)
