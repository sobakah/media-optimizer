"""Single files chosen for a run: --files-from, and the page's folder tree."""

from __future__ import annotations

import os

import pytest

from conftest import snapshot
from media_optimizer import config, files, folders, orchestrator
from media_optimizer.stages.images import ImageStage
from test_web import _cache_entry, _interrupted_state, _session, _wait_finished

QUIET = ["-y", "--no-log"]


def _names(d, pattern="*.jxl") -> set[str]:
    return {p.relative_to(d).as_posix() for p in d.rglob(pattern)}


def _list(tmp_path, *lines: str, sep: str = "\n"):
    path = tmp_path / "list.txt"
    path.write_bytes(os.fsencode(sep.join(lines) + sep))
    return path


# --- the list ------------------------------------------------------------------------
def test_listed_paths_are_matched_to_the_source(folder, tmp_path):
    d = folder("c1", "a/x.jpg=photo.jpg", "y.jpg=photo.jpg", ".h.jpg=photo.jpg", "#recycle/z.jpg=photo.jpg")
    (d / "notes.txt").write_text("x")
    link = tmp_path / "link"
    link.symlink_to(d)
    chosen, problems = files.choose(d, ["a/../a/x.jpg", str(link / "y.jpg"), ".h.jpg", "#recycle/z.jpg", "gone.jpg",
                                        "notes.txt", "a", "..", "../c1out.jpg"], config.Settings())
    assert chosen.paths() == ["a/x.jpg", "y.jpg"]
    assert [line for line, _ in problems] == [".h.jpg", "#recycle/z.jpg", "gone.jpg", "notes.txt", "a", "..",
                                              "../c1out.jpg"]
    assert dict(problems)["../c1out.jpg"] == "not inside the source folder"
    assert files.choose(d, [".h.jpg"], config.Settings(include_hidden=True))[0].paths() == [".h.jpg"]


def test_a_list_by_line_or_by_nul(tmp_path):
    assert files.read_paths(_list(tmp_path, "# only these", "a b.jpg", "", "c.jpg\r")) == ["a b.jpg", "c.jpg"]
    odd = ["line\nbreak.jpg", "#1.jpg", os.fsdecode(b"\xff.jpg")]
    assert files.read_paths(_list(tmp_path, *odd, sep="\0")) == odd


# --- the runs ------------------------------------------------------------------------
def test_only_the_listed_files_are_converted(folder, tmp_path, run_cli):
    """In place, so a file too many would be gone."""
    d = folder("c2", "photo.jpg", "a/photo.jpg=photo.jpg", "a/other.jpg=photo.jpg", "b/photo.jpg=photo.jpg")
    left = {p: p.read_bytes() for p in (d / "photo.jpg", d / "a/other.jpg")}
    todo = _list(tmp_path, "a/photo.jpg", str(d / "b/photo.jpg"), "missing.jpg")
    before = snapshot(d)
    r = run_cli(*QUIET, "-n", d, "--files-from", todo)
    assert r.rc == 0 and snapshot(d) == before and "other.jpg" not in str(r)
    # The list replaces the folder choice.
    r = run_cli(*QUIET, d, "--files-from", todo, "--force-delete", "--subfolders", "exclude")
    assert r.rc == 0 and "skipped, no such file: missing.jpg" in str(r)
    assert _names(d) == {"a/photo.jxl", "b/photo.jxl"}
    assert _names(d, "*.jpg") == {"photo.jpg", "a/other.jpg"}
    assert all(p.read_bytes() == data for p, data in left.items())


@pytest.mark.parametrize("stage, name, other", [("images", "photo.jpg", "b.jpg=photo.jpg"),
                                                ("video", "long.mp4", "b.mp4=long.mp4")])
def test_a_single_stage_takes_a_list(folder, tmp_path, run_cli, stage, name, other):
    d = folder("c3", name, other)
    extra = ["--encoder", "cpu", "--min-size", "0", "--no-probe"] if stage == "video" else []
    r = run_cli(stage, d, "-n", "--no-log", "--files-from", _list(tmp_path, name), *extra)
    assert r.rc == 0 and name in str(r) and "'b." not in str(r)


def test_an_unreadable_list_converts_nothing(folder, tmp_path, run_cli):
    d = folder("c4", "photo.jpg")
    before = snapshot(d)
    for args in ((*QUIET, d), ("images", d, "--no-log")):
        r = run_cli(*args, "--files-from", tmp_path / "gone.txt")
        assert r.rc == 1 and "Cannot read the list" in str(r)
    assert run_cli(*QUIET, d, "--files-from", _list(tmp_path)).rc == 0          # an empty list: nothing to do
    assert {p.name for p in d.iterdir()} == {"photo.jpg"} and snapshot(d) == before


def test_a_list_needs_y_and_not_another_list(folder, tmp_path, run_cli):
    d = folder("c5", "photo.jpg")
    r = run_cli("video", d, "--files-from", _list(tmp_path, "x"), "--from-list", "auto")
    assert r.rc == 2 and "exclude each other" in str(r)
    from media_optimizer import cli
    with pytest.raises(SystemExit):
        cli.main([str(d), "--files-from", str(tmp_path / "list.txt")])


@pytest.mark.parametrize("preflight", [True, False])
def test_a_chosen_gif_with_a_pictures_name_is_converted(folder, tmp_path, run_cli, preflight):
    """It gets its right name during the run, and the GIF stage has to find it under that."""
    d = folder("c6", "isgif.png=anim.gif", "other.gif=anim.gif")
    r = run_cli(*QUIET, d, "--files-from", _list(tmp_path, "isgif.png"), "--force-delete",
                env={"MO_PREFLIGHT": str(preflight).lower()})
    assert r.rc == 0, str(r)
    assert {p.name for p in d.iterdir() if not p.name.startswith(".")} == {"isgif.webp", "other.gif"}


# --- going on later --------------------------------------------------------------------
def test_a_resumed_run_keeps_to_its_files(folder, tmp_path, run_cli):
    d = folder("c7", "photo.jpg", "other.jpg=photo.jpg")
    _interrupted_state(tmp_path, d, None, settings={"delete_original": False}, files=["photo.jpg"])
    r = run_cli(*QUIET, d)
    assert r.rc == 0 and _names(d) == {"photo.jxl"}


def test_a_list_does_not_resume_a_run_of_more_files(folder, tmp_path, run_cli):
    d = folder("c8", "photo.jpg", "other.jpg=photo.jpg")
    todo = _list(tmp_path, "photo.jpg")
    before = snapshot(d)
    for saved in (None, ["photo.jpg", "other.jpg"]):
        _interrupted_state(tmp_path, d, None, files=saved)
        r = run_cli(*QUIET, d, "--files-from", todo)
        assert r.rc == 1 and "covers files that are not in the list" in str(r) and snapshot(d) == before
    _interrupted_state(tmp_path, d, None, files=["photo.jpg", "gone.jpg"])
    assert run_cli(*QUIET, d, "--files-from", todo).rc == 0 and _names(d, "*.webp") == {"photo.webp"}


def test_a_longer_list_does_not_resume_a_run_of_fewer_files(folder, tmp_path, run_cli):
    """The others were left out without a word, with exit code 0."""
    d = folder("c9", "photo.jpg", "other.jpg=photo.jpg")
    before = snapshot(d)
    _interrupted_state(tmp_path, d, None, files=["photo.jpg"])
    todo = _list(tmp_path, "photo.jpg", "other.jpg")
    r = run_cli(*QUIET, d, "--files-from", todo)
    assert r.rc == 1 and "doesn't cover all files in the list" in r and snapshot(d) == before
    assert run_cli(*QUIET, d, "--files-from", todo, "--reset").rc == 0
    assert _names(d) == {"photo.jxl", "other.jxl"}


def test_a_list_needs_its_folder(folder, tmp_path, run_cli):
    """Without one, the stopped run went on with all of its files instead."""
    d = folder("c10", "photo.jpg", "other.jpg=photo.jpg")
    before = snapshot(d)
    _interrupted_state(tmp_path, d, None)
    r = run_cli(*QUIET, "--files-from", _list(tmp_path, str(d / "photo.jpg")))
    assert r.rc == config.RC_BAD_SETTING and "--files-from needs the folder" in r and snapshot(d) == before


def test_the_state_has_the_files_under_their_new_names(tmp_path, monkeypatch):
    monkeypatch.setattr(orchestrator, "state_dir", lambda: tmp_path / "st")
    chosen = files.Chosen(tmp_path, ["a/x.png", "b.jpg"])
    chosen.renamed(tmp_path / "a/x.png", tmp_path / "a/x.gif")
    chosen.renamed(tmp_path / "c.png", tmp_path / "c.gif")           # not chosen: stays so
    state = orchestrator.RunState(source=str(tmp_path))
    state.save(False, chosen)
    assert orchestrator.RunState.load(orchestrator.state_file(tmp_path)).files == ["a/x.gif", "a/x.png", "b.jpg"]


# --- the page ---------------------------------------------------------------------------
def test_the_trees_choice_as_files(folder):
    d = folder("c9", "r.jpg=photo.jpg", "a/1.jpg=photo.jpg", "a/2.jpg=photo.jpg", "a/b/3.jpg=photo.jpg",
               "a/b/4.jpg=photo.jpg", "c/5.jpg=photo.jpg")
    s = config.Settings(exclude_folders=["c"])
    got = folders.chosen_paths(d, s, {"a": {"only": ["2.jpg", "gone.jpg"]}, "a/b": {"without": ["3.jpg"]}})
    assert sorted(got) == ["a/2.jpg", "a/b/4.jpg", "r.jpg"]


def test_a_run_from_the_page_with_chosen_files(folder, tmp_path):
    d, o = folder("c10", "a/1.jpg=photo.jpg", "a/2.jpg=photo.jpg", "3.jpg=photo.jpg"), tmp_path / "c10out"
    session = _session(d, o)
    quiet = {"log": False, "journal_file": False, "exclude_folders": ["."]}
    session.start({"settings": quiet, "files": {"a": {"only": ["2.jpg"]}}, "dry_run": True})
    _wait_finished(session)
    assert session.files("images", "dry")["files"] == ["a/2.jpg"]
    session.run_for_real()
    _wait_finished(session)
    assert session.code == 0 and _names(o) == {"a/2.jxl"}
    session.back_to_form()
    assert session.setup()["folder"]["picked"] == {"a": {"only": ["2.jpg"]}}
    assert session.set_folder(str(d), "")["folder"]["picked"] == {}


@pytest.mark.parametrize("files, message", [({"a": {"only": []}}, "No files are chosen."),
                                            ({"a": {"some": ["x"]}}, "not valid"), ({"a": ["x"]}, "not valid"),
                                            ({"a": {"only": [1]}}, "not valid"), (["a"], "not valid")])
def test_a_choice_without_files_or_broken_starts_nothing(folder, files, message):
    from media_optimizer import web
    session = _session(folder("c11", "a/1.jpg=photo.jpg"))
    with pytest.raises(web.ApiError, match=message):
        session.start({"settings": {}, "files": files})
    assert session.child is None and session.phase == "setup"


def test_the_list_of_a_folder_says_what_is_skipped(folder, tmp_path, run_cli):
    d = folder("c12", "a/photo.jpg=photo.jpg", "a/l.mp4=long.mp4", "b.jpg=photo.jpg")
    assert run_cli("images", d / "a", "--no-log", "--no-delete").rc == 0
    session = _session(d)
    session.setup()
    rows = session.folder_files("a", {})["files"]
    assert [(r["name"], r["video"], r["why"]) for r in rows] == [("l.mp4", True, "small"), ("photo.jpg", False, "")]
    assert session.folder_files("a", {"clip_stage": True})["files"][0]["why"] == "", "a clip has no minimum size"
    assert session.folder_files("a", {"min_size_mb": 0})["files"][0]["why"] == ""
    _cache_entry(d / "b.jpg", d / ".img_cache.txt", ImageStage.cache_settings)
    session.setup()
    rows = [session.folder_files(".", v)["files"] for v in ({}, {"use_cache": False}, {"img_target": "webp"})]
    assert [[(r["name"], r["why"]) for r in some] for some in rows] == [[("b.jpg", w)] for w in ("cached", "", "")]
    assert session.folder_files("../x", {}) == {"files": []}
