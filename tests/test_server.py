"""Server mode (--listen): the page for the home network behind a login,
inside one folder, and its Trash view. servermode.py is lyrembed's, copied
unchanged; its own rules have tests there, these check how media-optimizer
uses it. No browser, no network: the server runs in the test process, and
the trash is a folder under tmp_path, never a real one."""

from __future__ import annotations

import http.client
import json
import os
import shutil
import threading
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import pytest

from media_optimizer import safety, servermode, trashview, web
from media_optimizer.config import Settings

NAS = "nas.example:8445"
KEY = "the-proxy-key"


def _mode(root: Path, **kwargs) -> servermode.ServerMode:
    values = dict(program="media-optimizer", host="127.0.0.1", port=0, root=root.resolve(),
                  allowed_hosts=frozenset({NAS}), proxy_key=KEY)
    values.update(kwargs)
    return servermode.ServerMode(**values)


@pytest.fixture
def share(tmp_path, monkeypatch):
    """A "share" with a photo folder and a folder beside it the server must
    not show; its mount top (for the trash) is the share's own folder."""
    top = tmp_path / "share"
    root = top / "Photos"
    (root / "2024").mkdir(parents=True)
    (root / "2024" / "a.png").write_bytes(b"png")
    (top / "Private").mkdir()
    monkeypatch.setattr(trashview, "mount_point", lambda path: top)
    return root


def _start(root: Path, back=None, **mode) -> web._Server:
    session = web.Session(Settings(), {}, None, None, back)
    srv = web._Server(session, "", mode=_mode(root, **mode))
    session.mode = srv.mode
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return srv


@pytest.fixture
def proxied(share):
    srv = _start(share)
    yield srv
    srv.shutdown()
    srv.server_close()


def _net(srv, method, path, body=None, headers=None, key=KEY, cookie=""):
    conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    sent = {"Host": NAS}
    if key:
        sent[servermode.PROXY_HEADER] = key
    if cookie:
        sent["Cookie"] = cookie
    if body is not None:
        body = json.dumps(body).encode()
        sent.update({"Content-Type": "application/json", "Origin": f"{srv.mode.scheme}://{NAS}"})
    sent.update(headers or {})
    conn.request(method, path, body=body, headers=sent)
    response = conn.getresponse()
    data = response.read()
    conn.close()
    return response, data


def _trash(top: Path, name: str, original: str, deleted="2026-11-30T12:00:00", folder=False) -> Path:
    """A file in the share's .Trash-<uid> as send2trash leaves it: Path
    relative to the mount top, percent-encoded."""
    trash = top / f".Trash-{os.getuid()}"
    (trash / "files").mkdir(parents=True, exist_ok=True)
    (trash / "info").mkdir(parents=True, exist_ok=True)
    if folder:
        (trash / "files" / name).mkdir()
        (trash / "files" / name / "inner.jpg").write_bytes(b"jpg")
    else:
        (trash / "files" / name).write_bytes(b"x" * 7)
    (trash / "info" / f"{name}.trashinfo").write_text(
        f"[Trash Info]\nPath={quote(original)}\nDeletionDate={deleted}\n", encoding="utf-8")
    return trash


# --- the trash ------------------------------------------------------------------
def test_trash_lists_what_came_from_the_root(share):
    top = share.parent
    _trash(top, "b.png", "Photos/2024/b.png", "2026-11-30T12:00:00")
    _trash(top, "c d ü.png", "Photos/c d ü.png", "2026-11-30T13:00:00")
    _trash(top, "secret.png", "Private/secret.png")
    home = Path(os.environ["XDG_DATA_HOME"]) / "Trash"     # the home trash: absolute paths
    (home / "files").mkdir(parents=True)
    (home / "info").mkdir()
    (home / "files" / "e.jpg").write_bytes(b"e")
    (home / "info" / "e.jpg.trashinfo").write_text(
        f"[Trash Info]\nPath={quote(str(share / 'e.jpg'))}\nDeletionDate=2026-11-29T08:00:00\n")
    found = trashview.entries(share)
    assert [e.original for e in found] == [share / "c d ü.png", share / "2024" / "b.png", share / "e.jpg"]
    assert [trashview.as_json(e, share)["path"] for e in found] == ["c d ü.png", "2024/b.png", "e.jpg"]
    assert found[0].size == 7


def test_trash_of_shares_mounted_below_the_root(share, monkeypatch):
    """A root with several shares mounted below it (a container): each has
    its own trash at its top, and the view lists and restores from all."""
    holiday = share / "Holiday"
    (holiday / "2023").mkdir(parents=True)
    monkeypatch.setattr(trashview, "mounts_below", lambda root: [holiday])
    _trash(share.parent, "b.png", "Photos/b.png", "2026-11-30T12:00:00")
    _trash(holiday, "beach.jpg", "2023/beach.jpg", "2026-11-30T13:00:00")
    found = trashview.entries(share)
    assert [trashview.as_json(e, share)["path"] for e in found] == ["Holiday/2023/beach.jpg", "b.png"]
    restored, problems = trashview.restore(share, [found[0].id])
    assert restored == [holiday / "2023" / "beach.jpg"] and problems == []


def test_mount_points_from_mountinfo():
    text = ("22 1 0:21 / / rw,relatime - btrfs /dev/sda1 rw\n"
            "36 22 0:40 /Bilder /photos/My\\040Pictures rw - btrfs /dev/sdb1 rw\n")
    assert trashview.parse_mountinfo(text) == [Path("/"), Path("/photos/My Pictures")]


def test_trash_restores_without_overwriting(share):
    top = share.parent
    trash = _trash(top, "b.png", "Photos/gone/b.png")
    _trash(top, "a.png", "Photos/2024/a.png")             # a.png is there again
    ids = [e.id for e in trashview.entries(share)]
    restored, problems = trashview.restore(share, ids)
    assert restored == [share / "gone" / "b.png"] and (share / "gone" / "b.png").read_bytes() == b"x" * 7
    assert not (trash / "info" / "b.png.trashinfo").exists()
    assert len(problems) == 1 and "again" in problems[0]
    assert (share / "2024" / "a.png").read_bytes() == b"png"   # untouched
    assert [e.original.name for e in trashview.entries(share)] == ["a.png"]


def test_trash_deletes_for_good_files_and_folders(share):
    top = share.parent
    trash = _trash(top, "b.png", "Photos/b.png")
    _trash(top, "Album", "Photos/Album", folder=True)
    _trash(top, "secret.png", "Private/secret.png")
    count, problems = trashview.delete(share, [e.id for e in trashview.entries(share)])
    assert count == 2 and problems == []
    assert sorted(p.name for p in (trash / "files").iterdir()) == ["secret.png"]   # not the root's: stays
    assert trashview.delete(share, ["nosuchid"]) == (0, [])


# --- the automatic clean-up (--trash-days) ----------------------------------------
NOW = datetime(2026, 12, 31, 12, 0)


def _names(trash: Path) -> list[str]:
    return sorted(p.name for p in (trash / "files").iterdir())


def test_clean_up_deletes_only_what_is_old_enough(share):
    top = share.parent
    trash = _trash(top, "old.png", "Photos/old.png", "2026-12-01T11:59:59")
    _trash(top, "Album", "Photos/Album", "2026-11-01T12:00:00", folder=True)
    _trash(top, "limit.png", "Photos/limit.png", "2026-12-01T12:00:00")
    _trash(top, "new.png", "Photos/new.png", "2026-12-30T12:00:00")
    _trash(top, "future.png", "Photos/future.png", "2027-06-01T12:00:00")
    _trash(top, "nodate.png", "Photos/nodate.png", "")
    _trash(top, "odd.png", "Photos/odd.png", "yesterday")
    _trash(top, "secret.png", "Private/secret.png", "2026-01-01T12:00:00")      # not the root's
    (trash / "files" / "orphan.png").write_bytes(b"x")                          # no note says what it is
    (share / "old.png").write_bytes(b"there again")
    assert trashview.delete_older(share, 30, now=NOW) == (2, [])
    assert _names(trash) == ["future.png", "limit.png", "new.png", "nodate.png", "odd.png", "orphan.png", "secret.png"]
    assert not (trash / "info" / "old.png.trashinfo").exists()
    assert (share / "old.png").read_bytes() == b"there again"


def test_clean_up_of_a_link_leaves_its_target(share):
    trash = _trash(share.parent, "link.png", "Photos/link.png", "2026-01-01T12:00:00")
    (trash / "files" / "link.png").unlink()
    (trash / "files" / "link.png").symlink_to(share / "2024")
    assert trashview.delete_older(share, 30, now=NOW) == (1, [])
    assert (share / "2024" / "a.png").exists() and _names(trash) == []


def test_clean_up_leaves_other_users_trash(share):
    other = share.parent / f".Trash-{os.getuid() + 1}"
    (other / "files").mkdir(parents=True)
    (other / "info").mkdir()
    (other / "files" / "x.png").write_bytes(b"x")
    (other / "info" / "x.png.trashinfo").write_text("[Trash Info]\nPath=Photos/x.png\nDeletionDate=2020-01-01T00:00:00\n")
    assert trashview.delete_older(share, 1, now=NOW) == (0, [])
    assert (other / "files" / "x.png").exists()


@pytest.mark.skipif(os.getuid() == 0, reason="root may delete anything")
def test_clean_up_names_what_it_could_not_delete(share):
    trash = _trash(share.parent, "a.png", "Photos/a.png", "2026-01-01T12:00:00")
    (trash / "files").chmod(0o500)
    try:
        count, problems = trashview.delete_older(share, 30, now=NOW)
    finally:
        (trash / "files").chmod(0o700)
    assert count == 0 and len(problems) == 1 and "a.png" in problems[0]
    assert trashview.delete_older(share, 30, now=NOW) == (1, [])     # the next one gets it


def test_two_clean_ups_of_one_trash_take_turns(share):
    """keepbest's server and media-optimizer's start together and share the trash:
    the second one found files the first had just deleted and reported them."""
    for n in range(300):
        _trash(share.parent, f"{n}.png", f"Photos/{n}.png", "2026-01-01T12:00:00")
    results = []
    start = threading.Barrier(4)

    def clean():
        start.wait()
        results.append(trashview.delete_older(share, 30, now=NOW))
    threads = [threading.Thread(target=clean) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert sum(count for count, _ in results) == 300 and [p for _, p in results] == [[], [], [], []]


def test_automatic_clean_up_runs_at_the_start_and_again(share, monkeypatch):
    monkeypatch.setattr(trashview, "CLEAN_EVERY", 0.05)
    trash = _trash(share.parent, "a.png", "Photos/a.png", "2026-01-01T12:00:00")
    lines = []
    cleaner = trashview.AutoEmpty(share, 30, lines.append)
    real = trashview.delete_older
    calls = []

    def sometimes(*args):
        calls.append(args)
        if len(calls) == 2:
            raise RuntimeError("once")
        return real(*args)
    monkeypatch.setattr(trashview, "delete_older", sometimes)
    cleaner.start()
    try:
        _wait(lambda: _names(trash) == [])
        _wait(lambda: len(calls) > 2)                    # an error isn't the end of it
        _trash(share.parent, "b.png", "Photos/b.png", "2026-01-01T12:00:00")
        _wait(lambda: _names(trash) == [])
    finally:
        cleaner.stop()
    assert "1 file(s)" in lines[0] and "more than 30 day(s)" in lines[0]
    assert any("once" in line for line in lines)


def _wait(ready) -> None:
    deadline = time.monotonic() + 5
    while not ready():
        assert time.monotonic() < deadline
        time.sleep(0.02)


@pytest.mark.parametrize("days, kept, said", [(30, ["new.png"], "is on: files are deleted for good after 30 day(s)"),
                                              (None, ["new.png", "old.png"], "is off")])
def test_server_mode_says_whether_it_cleans_up(share, monkeypatch, capsys, days, kept, said):
    made = []
    real = web._Server
    monkeypatch.setattr(web, "_Server", lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    trash = _trash(share.parent, "old.png", "Photos/old.png", "2026-01-01T12:00:00")
    _trash(share.parent, "new.png", "Photos/new.png", datetime.now().isoformat(timespec="seconds"))
    session = web.Session(Settings(), {}, None, None)
    thread = threading.Thread(target=web.serve_network, args=(session, _mode(share), days), daemon=True)
    thread.start()
    try:
        _wait(lambda: made)
        _wait(lambda: _names(trash) == kept)
        time.sleep(0.3)
        assert _names(trash) == kept
        listed = json.loads(_net(made[0], "GET", "/api/trash")[1])
        assert listed["days"] == days and len(listed["entries"]) == len(kept)
    finally:
        made[0].stop.set()
        thread.join(5)
    assert f"Automatic clean-up of the trash {said}" in capsys.readouterr().out


# --- the NAS's recycle bin (--recycle-bin) -----------------------------------------
@pytest.fixture
def recycle(share, monkeypatch):
    """A share with the NAS's recycle bin, and a server's --recycle-bin."""
    (share.parent / "#recycle").mkdir()
    try:
        os.setxattr(share, "user.probe", b"1")
    except (AttributeError, OSError):
        pytest.skip("no extended attributes here")
    monkeypatch.setattr(trashview, "use_recycle_bin", True)
    return share.parent / "#recycle"


def _notes(path: Path) -> list[str]:
    return [name for name in os.listxattr(path) if name.startswith("user.")]


@pytest.mark.parametrize("linked", [False, True])
def test_a_run_moves_originals_to_the_recycle_bin(share, recycle, media, tmp_path, linked):
    """Through the page: the run is a process of its own and has to be told."""
    shutil.copy2(media / "photo.jpg", share / "2024" / "photo.jpg")
    photo = share / "2024" / "photo.jpg"
    before = (photo.read_bytes(), photo.stat().st_mtime_ns)
    if linked:
        (share / "link").symlink_to(share / "2024")
    srv = _start(share)
    try:
        session = srv.session
        session.set_folder(str(share / ("link" if linked else "2024")), "")
        session.start({"settings": {"journal_file": str(share / "j.jsonl"), "log": False}, "mode": "new"})
        deadline = time.monotonic() + 60
        while session.phase != "finished" and time.monotonic() < deadline:
            time.sleep(0.1)
        assert (share / "2024" / "photo.jxl").exists(), session.log.since(0)
        moved = recycle / "Photos" / "2024" / "photo.jpg"
        assert not photo.exists() and (moved.read_bytes(), moved.stat().st_mtime_ns) == before
        assert not list(share.parent.glob(".Trash*"))
        removed = [e for e in map(json.loads, (share / "j.jsonl").read_text().splitlines()) if e["event"] == "removed"]
        assert [(e["path"], e["how"]) for e in removed] == [(str(photo), "trash")]
        (recycle / "Photos" / "by the NAS.jpg").write_bytes(b"jpg")        # not ours to list
        listed = json.loads(_net(srv, "GET", "/api/trash")[1])
        assert listed["recycleBin"] and [e["path"] for e in listed["entries"]] == ["2024/photo.jpg"]
        response, data = _net(srv, "POST", "/api/trash/restore", {"ids": [listed["entries"][0]["id"]]})
        assert json.loads(data)["count"] == 1 and (photo.read_bytes(), photo.stat().st_mtime_ns) == before
        assert _notes(photo) == []
    finally:
        srv.shutdown()
        srv.server_close()


def test_parallel_workers_take_turns_at_the_recycle_bin(share, recycle, monkeypatch):
    """"x.jpg", there already, is to be called "x (1).jpg": the name another worker was about to
    give to a file called so. Both looked, both found it free, and one replaced the other."""
    (recycle / "Photos").mkdir()
    (recycle / "Photos" / "x.jpg").write_bytes(b"older")
    (share / "x.jpg").write_bytes(b"one")
    (share / "x (1).jpg").write_bytes(b"two")
    real = trashview._free_name

    def slowly(path):
        found = real(path)
        time.sleep(0.2)
        return found
    monkeypatch.setattr(trashview, "_free_name", slowly)
    monkeypatch.setenv(safety.RECYCLE_ENV, "1")
    trash = safety.Trash(None, force=False, outputs=lambda path: [])
    threads = [threading.Thread(target=trash.remove, args=(share / name, share / "x.jxl"))
               for name in ("x.jpg", "x (1).jpg")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(10)
    assert sorted(p.read_bytes() for p in (recycle / "Photos").iterdir()) == [b"older", b"one", b"two"]


def test_an_original_the_recycle_bin_refuses_is_kept(share, recycle, monkeypatch, tmp_path):
    (share / "x.jpg").write_bytes(b"jpg")
    monkeypatch.setenv(safety.RECYCLE_ENV, "1")
    monkeypatch.setattr(trashview, "_move", lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device")))
    trash = safety.Trash(tmp_path / "pending", force=False, outputs=lambda path: [])   # and MO_TRASH=none
    assert not trash.remove(share / "x.jpg", share / "x.jxl")
    assert (share / "x.jpg").read_bytes() == b"jpg" and _notes(share / "x.jpg") == []
    assert str(share / "x.jpg") in (tmp_path / "pending").read_text()


@pytest.mark.parametrize("there", [True, False])
def test_server_mode_names_the_recycle_bins(share, recycle, capsys, monkeypatch, there):
    if not there:
        recycle.rmdir()
    made = []
    real = web._Server
    monkeypatch.setattr(web, "_Server", lambda *a, **k: made.append(real(*a, **k)) or made[-1])
    session = web.Session(Settings(), {}, None, None)
    thread = threading.Thread(target=web.serve_network, args=(session, _mode(share)), daemon=True)
    thread.start()
    _wait(lambda: made)
    made[0].stop.set()
    thread.join(5)
    assert (str(recycle) if there else "no #recycle folder here") in capsys.readouterr().out


# --- the page in server mode ------------------------------------------------------
def test_server_mode_refuses_everything_without_the_proxy_key(proxied):
    for path in ("/", "/static/app.js", "/api/state", "/api/trash"):
        for key in ("", "wrong"):
            response, _ = _net(proxied, "GET", path, key=key)
            assert response.status == 403, (path, key)
    response, html = _net(proxied, "GET", "/")
    assert response.status == 200 and b"app.js" in html
    response, _ = _net(proxied, "GET", "/api/state", headers={"Host": "evil.example:8445"})
    assert response.status == 400
    response, _ = _net(proxied, "POST", "/api/ping", {}, headers={"Origin": "http://nas.example:8445"})
    assert response.status == 403                       # behind the proxy: https
    response, data = _net(proxied, "GET", "/api/state?since=0")
    assert json.loads(data)["server"] == {"logout": False}


def test_server_mode_keeps_folders_inside_the_root(proxied, share):
    response, data = _net(proxied, "GET", "/api/folders")
    listing = json.loads(data)
    assert listing["path"] == str(share.resolve()) and listing["parent"] == "" and listing["home"] == str(share.resolve())
    for outside in (str(share.parent / "Private"), str(share / ".." / "Private"), "/"):
        response, _ = _net(proxied, "GET", f"/api/folders?path={quote(outside)}")
        assert response.status == 403, outside
        response, _ = _net(proxied, "POST", "/api/folder", {"source": outside, "target": ""})
        assert response.status == 403, outside
    response, _ = _net(proxied, "POST", "/api/folder", {"source": str(share / "2024"),
                                                         "target": str(share.parent / "Private")})
    assert response.status == 403                       # the target too
    response, data = _net(proxied, "POST", "/api/folder", {"source": str(share / "2024"), "target": ""})
    assert response.status == 200 and json.loads(data)["folder"]["source"] == str(share / "2024")


@pytest.mark.parametrize("name, outside, inside", [
    ("log_file", "{top}/Private/diary.txt", "{root}/log.txt"), ("journal_file", "{top}/Private/x", "{root}/j"),
    ("log_file", "relative.txt", None), ("cpu_x265_params", "csv={top}/Private/x", "aq-mode=3"),
    ("cpu_x265_params", "aq-mode=3:stats=keep.txt", "asm=avx512:aq-mode=3:no-sao=1:psy_rd=2"),
    ("cpu_x265_params", "pass=1", "")])
def test_server_mode_writes_no_files_outside_the_root(proxied, share, tmp_path, name, outside, inside):
    """The log chosen on the page may be any file, and a large one is renamed
    and written anew: a file outside the root was lost."""
    top, root = share.parent, share
    before = (tmp_path / "test-config.json").read_text()
    for path, body in (("/api/start", {}), ("/api/defaults", {})):
        value = outside.format(top=top, root=root)
        if path == "/api/start":
            _net(proxied, "POST", "/api/folder", {"source": str(share / "2024"), "target": ""})
        response, data = _net(proxied, "POST", path, {**body, "settings": {name: value}})
        assert response.status == 400 and name in json.loads(data)["fields"], (path, data)
    assert (tmp_path / "test-config.json").read_text() == before
    if inside is not None:
        response, _ = _net(proxied, "POST", "/api/defaults", {"settings": {name: inside.format(top=top, root=root)}})
        assert response.status == 200
    proxied.session.settings.log_file = str(top / "server.log")            # what the server was started with
    s, errors = proxied.session._checked(proxied.session.settings, {"log_file": str(top / "server.log")})
    assert not errors and s.log_file == str(top / "server.log")


def test_server_mode_has_no_desktop_actions(proxied):
    for path in ("/api/update", "/api/background", "/api/quit"):
        response, _ = _net(proxied, "POST", path, {})
        assert response.status == 404, path
    assert not proxied.stop.is_set()


def test_a_page_keepbest_opened_ends_with_back_to(share):
    srv = _start(share, back=("https://nas.example:8444/", "keepbest"))
    try:
        response, data = _net(srv, "GET", "/api/state?since=0")
        assert json.loads(data)["returnUrl"] == "https://nas.example:8444/"
        response, _ = _net(srv, "POST", "/api/quit", {})
        assert response.status == 200 and srv.stop.wait(2)
    finally:
        srv.shutdown()
        srv.server_close()


def test_server_mode_trash_api(proxied, share):
    _trash(share.parent, "b.png", "Photos/2024/b.png")
    response, data = _net(proxied, "GET", "/api/trash")
    listed = json.loads(data)
    assert listed["root"] == str(share.resolve()) and [e["path"] for e in listed["entries"]] == ["2024/b.png"]
    entry = listed["entries"][0]["id"]
    proxied.session.phase = "running"
    response, _ = _net(proxied, "POST", "/api/trash/restore", {"ids": [entry]})
    assert response.status == 409                       # not while a run goes on
    proxied.session.phase = "setup"
    response, _ = _net(proxied, "POST", "/api/trash/restore", {"ids": "all"})
    assert response.status == 400
    response, data = _net(proxied, "POST", "/api/trash/restore", {"ids": [entry]})
    assert response.status == 200 and json.loads(data)["count"] == 1 and (share / "2024" / "b.png").exists()
    _trash(share.parent, "c.png", "Photos/c.png")
    entry = json.loads(_net(proxied, "GET", "/api/trash")[1])["entries"][0]["id"]
    response, data = _net(proxied, "POST", "/api/trash/delete", {"ids": [entry]})
    assert json.loads(data) == {"count": 1, "problems": [], "root": str(share.resolve()), "days": None, "recycleBin": False,
                                "entries": []}


def test_the_local_page_has_no_trash(tmp_path):
    session = web.Session(Settings(), {}, tmp_path, None)
    srv = web._Server(session, "tok")
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    try:
        conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=5)
        conn.request("GET", "/api/trash", headers={"Host": f"127.0.0.1:{srv.port}",
                                                   "Cookie": f"{web.cookie_name(srv.port)}=tok"})
        assert conn.getresponse().status == 404
    finally:
        srv.shutdown()
        srv.server_close()


def test_server_mode_password_login(share):
    srv = _start(share, proxy_key="", password="pw")
    try:
        response, html = _net(srv, "GET", "/", key="")
        assert response.status == 200 and b"login.js" in html
        for name in ("login.js", "base.css", "style.css", "logo.svg", "icon.svg"):
            assert _net(srv, "GET", f"/static/{name}", key="")[0].status == 200, name
        assert _net(srv, "GET", "/static/app.js", key="")[0].status == 403
        assert _net(srv, "POST", "/api/login", {"password": "no"}, key="")[0].status == 403
        response, _ = _net(srv, "POST", "/api/login", {"password": "pw"}, key="")
        cookie = response.getheader("Set-Cookie").split(";")[0]
        response, data = _net(srv, "GET", "/api/state?since=0", key="", cookie=cookie)
        assert json.loads(data)["server"] == {"logout": True}
        assert _net(srv, "POST", "/api/logout", {}, key="", cookie=cookie)[0].status == 200
        assert _net(srv, "GET", "/api/state", key="", cookie=cookie)[0].status == 403
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_run_goes_on_when_the_page_is_gone(share, monkeypatch):
    made = []
    real = web._Server

    def capture(*args, **kwargs):
        made.append(real(*args, **kwargs))
        return made[-1]
    monkeypatch.setattr(web, "_Server", capture)
    session = web.Session(Settings(), {}, None, None)
    result = []
    thread = threading.Thread(target=lambda: result.append(web.serve_network(session, _mode(share))), daemon=True)
    thread.start()
    deadline = time.monotonic() + 5
    while not made and time.monotonic() < deadline:
        time.sleep(0.05)
    srv = made[0]
    srv.closing_at = time.monotonic() - web.CLOSE_GRACE - 5
    srv.last_contact = time.monotonic() - web.HEARTBEAT_TIMEOUT - 5
    time.sleep(1.5)
    assert thread.is_alive()
    srv.stop.set()
    thread.join(5)
    assert result == [0]


@pytest.mark.parametrize("args, message", [
    (["run", "--web", "--root", "/x"], "--root only applies together with --listen"),
    (["run", "-y", "--listen", "0.0.0.0:8081", "/x"], "exclude each other"),
    (["run", "--web", "--recycle-bin"], "--recycle-bin only applies together with --listen"),
    (["run", "--web", "--trash-days", "30"], "--trash-days only applies together with --listen"),
    (["run", "--web", "--listen", "0.0.0.0:8081", "--root", "/x", "--trash-days", "0"], "a whole number of days, 1 or more"),
    (["run", "--web", "--listen", "0.0.0.0:8081", "--root", "/x", "--trash-days", "30", "-n"], "doesn't go with a dry run"),
])
def test_server_mode_options(run_cli, args, message):
    result = run_cli(*args)
    assert result.rc == 2 and message in result


def test_server_mode_does_not_start_without_a_login(run_cli, share):
    result = run_cli("run", "--web", "--listen", "127.0.0.1:18999", "--root", str(share))
    assert result.rc == 1 and "needs a login" in result


def test_server_mode_return_url_needs_allow_return(run_cli, share, tmp_path):
    key = tmp_path / "key"
    key.write_text("k\n")
    result = run_cli("run", "--web", "--listen", "127.0.0.1:18999", "--root", str(share), "--return-url",
                     "https://nas.example:8444/", env={"MEDIA_OPTIMIZER_PROXY_KEY_FILE": str(key)})
    assert result.rc == 1 and "--allow-return" in result
