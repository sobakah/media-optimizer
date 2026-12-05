"""The per-stage caches: what is remembered, when an entry counts, and the
conversion of the old video cache format."""

from __future__ import annotations

import os
import shutil

import pytest

from conftest import snapshot
from media_optimizer import cache

FAST = ["--encoder", "cpu", "--min-size", "0", "--no-probe", "--preset", "ultrafast"]
V2 = "# media-optimizer cache v2"


def _entries(path):
    lines = path.read_text().splitlines()
    assert lines[0] == V2, lines[:2]
    return {line.split("\t", 4)[4]: line.split("\t", 4)[3] for line in lines[1:] if line}


def _counting_stub(stub, tool, log):
    """A stand-in that records each call's last argument, then runs the tool."""
    return stub(tool, f'echo "${{@: -1}}" >> "{log}"; PATH="${{PATH#*:}}" exec {tool} "$@"\n')


# --- what is remembered -------------------------------------------------------------
def test_unsupported_image_is_not_retried(folder, run_cli, stub, tmp_path):
    d = folder("k1", "c.jpg=cmyk.jpg")
    out = run_cli("images", d)
    assert "[UNSUPPORTED]" in out and _entries(d / ".img_cache.txt") == {f"{d}/c.jpg": "unsupported"}
    log = tmp_path / "cjxl.calls"
    out = run_cli("images", d, path=_counting_stub(stub, "cjxl", log))
    assert "[UNSUPPORTED]" not in out and "Cache (this scan):    1 file(s)" in out, out
    assert str(d / "c.jpg") not in (log.read_text() if log.exists() else ""), "no encode attempt"


def test_replaced_file_counts_as_new(folder, media, run_cli):
    d = folder("k2", "c.jpg=cmyk.jpg")
    run_cli("images", d, "--no-delete")
    shutil.copy(media / "photo.jpg", d / "c.jpg")        # same name, other file
    out = run_cli("images", d, "--no-delete")
    assert (d / "c.jxl").exists(), out


def _tiny_gif(path):
    """321 bytes; as AVIF it grows (container overhead), so it is discarded."""
    import random

    from PIL import Image
    random.seed(1)
    Image.frombytes("L", (8, 8), bytes(random.randrange(256) for _ in range(64))).convert("P").save(path)


def test_discarded_gif_is_not_reencoded_until_settings_change(folder, run_cli, stub, tmp_path):
    d = folder("k3")
    _tiny_gif(d / "a.gif")
    out = run_cli("gifs", d, "--no-delete", "--target", "avif")
    assert "[DISCARDED]" in out, out
    assert _entries(d / ".gif_cache.txt") == {f"{d}/a.gif": "discarded"}
    log = tmp_path / "ffmpeg.calls"
    path = _counting_stub(stub, "ffmpeg", log)

    def encodes() -> int:
        return log.read_text().count(".part.") if log.exists() else 0
    out = run_cli("gifs", d, "--no-delete", "--target", "avif", path=path)
    assert "[DISCARDED]" not in out and encodes() == 0, out
    out = run_cli("gifs", d, "--no-delete", "--target", "avif", "--avif-crf", "30", path=path)
    assert "[DISCARDED]" in out and encodes() == 1, "a changed setting makes it count as new"


def test_no_cache_checks_everything_again(folder, run_cli):
    d = folder("k4")
    _tiny_gif(d / "a.gif")
    run_cli("gifs", d, "--no-delete", "--target", "avif")
    out = run_cli("gifs", d, "--no-delete", "--target", "avif", "--no-cache")
    assert "[DISCARDED]" in out and "Ignored for this run" in out, out


def test_clips_not_selected_are_not_probed_again(folder, run_cli, stub, tmp_path):
    d = folder("k5", "l.mp4=long.mp4")
    run_cli("clips", d, "--max-seconds", "5")
    assert _entries(d / ".clip_cache.txt") == {f"{d}/l.mp4": "not-selected"}
    log = tmp_path / "ffprobe.calls"
    out = run_cli("clips", d, "--max-seconds", "5", path=_counting_stub(stub, "ffprobe", log))
    assert not log.exists(), (log.read_text(), out.text)


def test_clips_existing_output_is_checked_before_probing(folder, run_cli, stub, tmp_path):
    d = folder("k6", "c.mp4=clip.mp4")
    (d / "c.avif").write_bytes(b"x" * 100)
    os.utime(d / "c.avif", ns=(0, (d / "c.mp4").stat().st_mtime_ns))     # as an output of it has
    log = tmp_path / "ffprobe.calls"
    run_cli("clips", d, "--no-cache", path=_counting_stub(stub, "ffprobe", log))
    assert not log.exists()


def test_misnamed_file_is_taken_over_once(folder, tmp_path, run_cli):
    """Target mode copied a GIF named .png on every run (isgif_1.gif, ...)."""
    d = folder("k7", "isgif.png")
    o = tmp_path / "k7out"
    for _ in range(2):
        run_cli("images", d, o)
    run_cli("images", d, o, "--no-cache")
    assert sorted(p.name for p in o.iterdir() if not p.name.startswith(".")) == ["isgif.gif"]


def test_failures_are_not_cached(folder, run_cli):
    d = folder("k8", "garbage.png")
    run_cli("images", d)
    assert not (d / ".img_cache.txt").exists() or "garbage" not in (d / ".img_cache.txt").read_text()


def test_dry_run_reads_but_never_writes_the_cache(folder, run_cli):
    d = folder("k9", "c.jpg=cmyk.jpg")
    out = run_cli("images", d, "-n")
    assert not (d / ".img_cache.txt").exists(), out
    run_cli("images", d)
    out = run_cli("images", d, "-n")
    assert "c.jpg" not in out.text.split("DRY-RUN")[-1] or "would be converted" in out


# --- the old video cache format -------------------------------------------------------------
def _old_cache(folder, tmp_path, run_cli, name):
    """A target folder with a converted video and a cache in the old format."""
    d = folder(name, "l.mp4=long.mp4")
    o = tmp_path / f"{name}out"
    run_cli("video", d, o, *FAST)
    (o / ".video_conversion_cache.txt").write_text(f"{d}/l.mp4\n{d}/gone.mp4\n")
    return d, o


def test_old_cache_is_converted(folder, tmp_path, run_cli):
    d, o = _old_cache(folder, tmp_path, run_cli, "m1")
    out = run_cli("video", d, o, *FAST)
    assert "in the old format" in out and "1 entries kept, 1 for missing files dropped" in out, out
    assert _entries(o / ".video_conversion_cache.txt") == {f"{d}/l.mp4": "done"}
    assert (o / ".video_conversion_cache.txt.v1.bak").read_text() == f"{d}/l.mp4\n{d}/gone.mp4\n"
    assert "Cache (this scan):    1 file(s)" in out


def test_old_cache_in_dry_run_is_used_not_touched(folder, tmp_path, run_cli):
    d, o = _old_cache(folder, tmp_path, run_cli, "m4")
    before = snapshot(o)
    out = run_cli("video", d, o, *FAST, "-n")
    assert "old format" not in out and snapshot(o) == before, out
    assert "would be re-encoded" in out and "0 video(s)" in out


def test_old_subfolder_caches_are_converted_too(folder, tmp_path, run_cli):
    d = folder("m5", "sub/l.mp4=long.mp4")
    run_cli("video", d / "sub", *FAST, "--no-delete")
    (d / "sub" / ".video_conversion_cache.txt").write_text(f"{d}/sub/l.mp4\n")
    out = run_cli("video", d, *FAST, "--no-delete")
    assert "converted" in out and "entries taken over" in out, out
    assert _entries(d / "sub" / ".video_conversion_cache.txt") == {f"{d}/sub/l.mp4": "done"}


def test_full_run_asks_before_the_first_stage(folder, tmp_path, run_cli):
    d = folder("m6", "photo.jpg", "l.mp4=long.mp4")
    o = tmp_path / "m6out"
    o.mkdir()
    (o / ".video_conversion_cache.txt").write_text(f"{d}/l.mp4\n")
    out = run_cli("-y", d, o, env={"MO_MIN_SIZE_MB": "0", "MO_ENCODER_MODE": "cpu", "MO_ENABLE_PROBE": "false"})
    assert out.text.index("in the old format") < out.text.index("Starting image conversion"), out
    assert _entries(o / ".video_conversion_cache.txt")[f"{d}/l.mp4"] == "done"


# --- the file format ------------------------------------------------------------------------
def test_later_lines_win_and_are_compacted(tmp_path):
    f = tmp_path / "x.jpg"
    f.write_text("x")
    st = os.stat(f)
    c = tmp_path / ".img_cache.txt"
    c.write_text(f"{V2}\n{st.st_size}\t{st.st_mtime_ns}\tfp\tdiscarded\t{f}\n"
                 f"{st.st_size}\t{st.st_mtime_ns}\tfp\tunsupported\t{f}\n")
    sc = cache.StageCache(c, enabled=True, dry_run=False, fingerprint="fp")
    sc.load()
    assert sc.lookup(f) == "unsupported"
    assert len(c.read_text().splitlines()) == 2, "compacted to header + one entry"
    assert cache.StageCache(c, enabled=True, dry_run=False, fingerprint="other").lookup(f) is None


def test_prune_handles_both_formats(tmp_path):
    old = tmp_path / "old.txt"
    old.write_text("/a\n/b\n")
    assert cache.prune(old, {"/a"}) == 1 and old.read_text() == "/b\n"
    new = tmp_path / "new.txt"
    new.write_text(f"{V2}\n1\t2\t*\tdone\t/a\n1\t2\t*\tdone\t/b\n")
    assert cache.prune(new, {"/a"}) == 1 and new.read_text() == f"{V2}\n1\t2\t*\tdone\t/b\n"


# --- AV1 on very narrow frames ---------------------------------------------------------------
def test_narrow_gif_does_not_hang(folder, run_cli):
    """libsvtav1 (3.1.2) hangs forever on frames narrower than ~31 px; such
    files go to libaom-av1. Before, this test never finished."""
    import time
    d = folder("n1")
    _tiny_gif(d / "a.gif")
    t0 = time.monotonic()
    out = run_cli("gifs", d, "--no-delete", "--target", "avif", "--keep-larger", timeout=120)
    assert out.rc == 0 and (d / "a.avif").exists(), out
    assert time.monotonic() - t0 < 60


def test_timeout_stops_a_stuck_tool(tmp_path):
    import time
    from media_optimizer import proc
    t0 = time.monotonic()
    res = proc.run(["sleep", "30"], timeout=1)
    assert res.returncode == 124 and "timed out" in res.stderr
    assert time.monotonic() - t0 < 15


# --- the same folder through a symlink -------------------------------------------------------
def test_cache_written_through_a_symlink_counts_for_the_real_path(folder, tmp_path, run_cli):
    """Earlier runs on ~/Videos/Link (-> /mnt/disk/Videos) recorded the link
    path; a run on /mnt/disk/Videos converted everything again."""
    d = folder("s1", "sub/l.mp4=long.mp4")
    link = tmp_path / "s1link"
    link.symlink_to(d)
    run_cli("video", link, *FAST, "--no-delete")
    (d / "sub" / "l_h265.mp4").unlink()                 # only the cache can skip it now
    out = run_cli("video", d, *FAST, "--no-delete")
    assert "Cache (this scan):    1 file(s)" in out and not (d / "sub" / "l_h265.mp4").exists(), out


def test_old_subfolder_cache_written_through_a_symlink_is_taken_over(folder, tmp_path, run_cli):
    """The reported case: old-format caches in subfolders, written under a symlinked
    path, a run started on the parent's real path."""
    d = folder("s2", "sub/l.mp4=long.mp4")
    link = tmp_path / "s2link"
    link.symlink_to(d)
    (d / "sub" / ".video_conversion_cache.txt").write_text(f"{link}/sub/l.mp4\n")
    out = run_cli("video", d, *FAST, "--no-delete")
    assert "entries taken over" in out and "Cache (this scan):    1 file(s)" in out, out
    assert not (d / "sub" / "l_h265.mp4").exists()
    assert _entries(d / ".video_conversion_cache.txt") == {f"{d}/sub/l.mp4": "done"}


def test_entries_under_a_symlinked_path_are_rewritten(tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    f = real / "x.jpg"
    f.write_text("x")
    (tmp_path / "link").symlink_to(real)
    st = os.stat(f)
    c = tmp_path / ".img_cache.txt"
    c.write_text(f"{V2}\n{st.st_size}\t{st.st_mtime_ns}\tfp\tdiscarded\t{tmp_path}/link/x.jpg\n")
    sc = cache.StageCache(c, enabled=True, dry_run=False, fingerprint="fp")
    sc.load()
    assert sc.lookup(f) == "discarded" and sc.lookup(tmp_path / "link" / "x.jpg") == "discarded"
    assert _entries(c) == {str(f): "discarded"}


def test_a_dry_run_leaves_an_old_format_cache_alone(folder, tmp_path):
    """Taking over subfolder caches into a root cache in the old format
    appended to it even in a dry run."""
    d = folder("s4", "sub/l.mp4=long.mp4")
    (d / "sub" / cache.VIDEO_CACHE).write_text(f"{d}/sub/l.mp4\n")
    root = d / cache.VIDEO_CACHE
    root.write_text(f"{d}/gone.mp4\n")
    stage = cache.StageCache(root, enabled=True, dry_run=True, fingerprint="x")
    stage.load()
    stage.merge_subfolders(d, d, False)
    assert stage.legacy == {cache.canonical(str(d / "sub" / "l.mp4"))}, "still taken over for the run"
    assert root.read_text() == f"{d}/gone.mp4\n"


def test_a_run_from_the_page_keeps_the_fingerprints(monkeypatch):
    """The page sends every setting to its run through the environment, where
    cpu_crf 22 came back as 22.0: the video fingerprint changed, and a run
    from the page checked every video an earlier run had cached again."""
    from media_optimizer import questions, web
    from media_optimizer.config import Settings, load_settings, to_env
    from media_optimizer.stages import clips, gifs, images, video

    s = Settings()
    form = {f["name"]: f["value"] for g in questions.schema(s, {})["groups"] for f in g["fields"]}
    sent, errors = web._settings_from(s, form)
    assert not errors
    for name, value in to_env(sent).items():
        monkeypatch.setenv(name, value)
    child, _, _ = load_settings(origins={})
    for keys, optional in ((video.CACHE_SETTINGS, video.CACHE_SETTINGS_OPTIONAL), (images.ImageStage.cache_settings, ()),
                           (gifs.GifStage.cache_settings, ()), (clips.ClipStage.cache_settings, ())):
        assert cache.fingerprint(child, keys, optional) == cache.fingerprint(s, keys, optional)


def test_fingerprints_of_default_typed_values_are_unchanged():
    """Caches written before numbers were normalised must stay valid."""
    from media_optimizer.config import Settings
    from media_optimizer.stages import video
    s = Settings()
    assert cache.fingerprint(s, video.CACHE_SETTINGS, video.CACHE_SETTINGS_OPTIONAL) == "682c779ada"
    s.cpu_crf, s.min_size_mb = 22.0, 5
    assert cache.fingerprint(s, video.CACHE_SETTINGS, video.CACHE_SETTINGS_OPTIONAL) == "682c779ada"
    s.cpu_crf = 21.5
    assert cache.fingerprint(s, video.CACHE_SETTINGS, video.CACHE_SETTINGS_OPTIONAL) != "682c779ada"


def test_a_subfolder_cache_with_a_file_twice_gives_the_later_line(folder):
    """Taken over line by line, the first (older) line of a file won and the
    newer one was skipped: a cache miss for a file the cache knew."""
    d = folder("s5", "sub/photo.jpg=photo.jpg")
    sub = d / "sub" / ".img_cache.txt"
    for fp in ("old", "new"):
        st = cache.StageCache(sub, enabled=True, dry_run=False, fingerprint=fp)
        st.load()
        st.add(d / "sub" / "photo.jpg", "larger")
    assert len([line for line in sub.read_text().splitlines() if not line.startswith("#")]) == 2
    root = cache.StageCache(d / ".img_cache.txt", enabled=True, dry_run=False, fingerprint="new")
    root.load()
    root.merge_subfolders(d, d, False)
    assert root.lookup(d / "sub" / "photo.jpg") == "larger"


# --- cache_write ---------------------------------------------------------------------
def test_cache_write_off_reads_but_remembers_nothing(tmp_path, monkeypatch):
    path = tmp_path / ".gif_cache.txt"
    known, new = tmp_path / "known.gif", tmp_path / "new.gif"
    known.write_bytes(b"a")
    new.write_bytes(b"b")
    first = cache.StageCache(path, enabled=True, dry_run=False, fingerprint="f")
    first.add(known, "discarded")
    written = path.read_bytes()

    second = cache.StageCache(path, enabled=True, dry_run=False, fingerprint="f", record=False)
    second.load()
    assert second.lookup(known) == "discarded", "the caches are still read"
    second.add(new, "discarded")
    assert second.lookup(new) == "discarded", "this run still knows it"
    assert path.read_bytes() == written, "nothing written"

    third = cache.StageCache(path, enabled=True, dry_run=False, fingerprint="f")
    third.load()
    assert third.lookup(new) is None


def test_cache_write_off_also_leaves_an_old_format_cache_alone(tmp_path):
    path = tmp_path / cache.VIDEO_CACHE
    known, new = tmp_path / "known.mp4", tmp_path / "new.mp4"
    known.write_bytes(b"a")
    new.write_bytes(b"b")
    path.write_text(f"{known}\n")
    stage = cache.StageCache(path, enabled=True, dry_run=False, fingerprint="f", record=False)
    stage.load()
    stage.add(new, "done")
    assert stage.lookup(new) == "done" and path.read_text() == f"{known}\n"


def test_a_run_with_no_cache_write_adds_nothing(folder, run_cli):
    """A photo named .gif is remembered as not-a-gif, when a run may remember."""
    d = folder("cw", "p.gif=photo.jpg")
    out = run_cli("gifs", d, "--no-cache-write")
    assert out.rc == 0 and "not remembered" in out, out
    assert not (d / ".gif_cache.txt").exists()
    assert run_cli("gifs", d).rc == 0 and (d / ".gif_cache.txt").is_file()
    assert "[UNSUPPORTED]" not in run_cli("gifs", d, "--no-cache-write"), "still read"


# --- files that moved ------------------------------------------------------------------
def _line(path, outcome="discarded", fp="fp", st=None):
    st = st or os.stat(path)
    return f"{st.st_size}\t{st.st_mtime_ns}\t{fp}\t{outcome}\t{path}\n"


def _relocated(cache_file, source, *, fp="fp", **kw):
    sc = cache.StageCache(cache_file, enabled=True, dry_run=False, fingerprint=fp, **kw)
    sc.load()
    sc.merge_subfolders(cache_file.parent, source, False)
    sc.relocate(source, lambda: sorted(p for p in source.rglob("*") if p.is_file() and "cache" not in p.name))
    return sc


def _moved_tree(tmp_path, outcome="discarded", *, keep_old=False):
    """old/a.mp4 with its cache, moved (or copied) to new/ as cp -a does."""
    old, new = tmp_path / "old", tmp_path / "new"
    old.mkdir()
    (old / "a.mp4").write_bytes(b"video")
    (old / ".clip_cache.txt").write_text(V2 + "\n" + _line(old / "a.mp4", outcome))
    shutil.copytree(old, new)                    # copy2: keeps the modification time
    if not keep_old:
        shutil.rmtree(old)
    return old, new


def test_a_moved_file_keeps_its_entry(tmp_path, capsys):
    old, new = _moved_tree(tmp_path)
    sc = _relocated(new / ".clip_cache.txt", new)
    assert sc.lookup(new / "a.mp4") == "discarded"
    assert _entries(new / ".clip_cache.txt") == {f"{new}/a.mp4": "discarded"}, "old path gone, new written"
    assert "1 moved file(s) recognised" in capsys.readouterr().out


def test_a_copied_file_keeps_its_entry_and_the_old_copy_its_own(tmp_path):
    """The owner's case: copied to another disk, the old copies still there,
    so their entries were never stale and nothing matched the new paths."""
    old, new = _moved_tree(tmp_path, keep_old=True)
    sc = _relocated(new / ".clip_cache.txt", new)
    assert sc.lookup(new / "a.mp4") == "discarded"
    assert _entries(new / ".clip_cache.txt") == {f"{old}/a.mp4": "discarded", f"{new}/a.mp4": "discarded"}


def test_a_file_moved_within_the_folder_keeps_its_entry(tmp_path):
    d = tmp_path / "d"
    (d / "x").mkdir(parents=True)
    (d / "a.mp4").write_bytes(b"video")
    (d / ".clip_cache.txt").write_text(V2 + "\n" + _line(d / "a.mp4"))
    os.rename(d / "a.mp4", d / "x" / "a.mp4")
    assert _relocated(d / ".clip_cache.txt", d).lookup(d / "x" / "a.mp4") == "discarded"


def test_an_outcome_of_the_folder_does_not_move_along(tmp_path):
    """'existing': an output was next to it; the moved file may have none."""
    old, new = _moved_tree(tmp_path, "existing")
    assert _relocated(new / ".clip_cache.txt", new).lookup(new / "a.mp4") is None


@pytest.mark.parametrize("change", ["time", "name", "size"])
def test_another_file_takes_no_entry(tmp_path, change):
    """Name, size and modification time all have to match."""
    old, new = _moved_tree(tmp_path)
    mtime = os.stat(new / "a.mp4").st_mtime_ns
    target = new / "a.mp4"
    if change == "name":
        target = new / "b.mp4"
        os.rename(new / "a.mp4", target)
    elif change == "size":
        target.write_bytes(b"videos")
    os.utime(target, ns=(mtime, mtime + 1 if change == "time" else mtime))
    assert _relocated(new / ".clip_cache.txt", new).lookup(target) is None
    assert f"{old}/a.mp4" not in (new / ".clip_cache.txt").read_text(), "unclaimed: removed as stale"


def test_copies_that_ended_differently_take_no_entry(tmp_path):
    old, new = _moved_tree(tmp_path)
    (tmp_path / "third").mkdir()
    shutil.copy2(new / "a.mp4", tmp_path / "third" / "a.mp4")
    with open(new / ".clip_cache.txt", "a") as fh:
        fh.write(_line(tmp_path / "third" / "a.mp4", "unsupported"))
    assert _relocated(new / ".clip_cache.txt", new).lookup(new / "a.mp4") is None


def test_the_entry_for_the_settings_wins(tmp_path):
    old, new = _moved_tree(tmp_path)
    (tmp_path / "third").mkdir()
    shutil.copy2(new / "a.mp4", tmp_path / "third" / "a.mp4")
    with open(new / ".clip_cache.txt", "a") as fh:
        fh.write(_line(tmp_path / "third" / "a.mp4", "unsupported", fp="other"))
    assert _relocated(new / ".clip_cache.txt", new).lookup(new / "a.mp4") == "discarded"


def test_an_own_entry_is_not_replaced(tmp_path):
    old, new = _moved_tree(tmp_path, keep_old=True)
    with open(new / ".clip_cache.txt", "a") as fh:
        fh.write(_line(new / "a.mp4", "not-selected"))
    assert _relocated(new / ".clip_cache.txt", new).lookup(new / "a.mp4") == "not-selected"


def test_a_stop_during_the_scan_loses_no_entry(tmp_path):
    old, new = _moved_tree(tmp_path)
    before = (new / ".clip_cache.txt").read_text()
    sc = cache.StageCache(new / ".clip_cache.txt", enabled=True, dry_run=False, fingerprint="fp")
    sc.load()

    def stopped():
        raise KeyboardInterrupt
        yield

    with pytest.raises(KeyboardInterrupt):
        sc.relocate(new, stopped)
    assert (new / ".clip_cache.txt").read_text() == before
    assert _relocated(new / ".clip_cache.txt", new).lookup(new / "a.mp4") == "discarded", "found next time"


def test_without_entries_from_elsewhere_nothing_is_scanned(tmp_path):
    d = tmp_path / "d"
    d.mkdir()
    (d / "a.mp4").write_bytes(b"video")
    (d / ".clip_cache.txt").write_text(V2 + "\n" + _line(d / "a.mp4"))
    sc = cache.StageCache(d / ".clip_cache.txt", enabled=True, dry_run=False, fingerprint="fp")
    sc.load()
    sc.relocate(d, lambda: pytest.fail("scanned"))


@pytest.mark.parametrize("how", [{"dry_run": True}, {"read_only": True}, {"record": False}])
def test_a_dry_run_and_the_page_recognise_moved_files_without_writing(tmp_path, how):
    old, new = _moved_tree(tmp_path, keep_old=True)
    before = (new / ".clip_cache.txt").read_text()
    kw = {k: v for k, v in how.items() if k != "dry_run"}
    sc = cache.StageCache(new / ".clip_cache.txt", enabled=True, dry_run=how.get("dry_run", False),
                          fingerprint="fp", **kw)
    sc.load()
    sc.relocate(new, lambda: [new / "a.mp4"])
    assert sc.lookup(new / "a.mp4") == "discarded"
    if "record" in how:
        assert _entries(new / ".clip_cache.txt")[f"{new}/a.mp4"] == "discarded", \
            "not a result of this run: kept, so the moved file stays known"
    else:
        assert (new / ".clip_cache.txt").read_text() == before


def test_a_subfolder_cache_from_before_the_move_counts(tmp_path):
    """Only the subfolders had caches; merge_subfolders left their entries
    out, because they named the old place."""
    old, new = tmp_path / "old", tmp_path / "new"
    (old / "sub").mkdir(parents=True)
    (old / "sub" / "a.mp4").write_bytes(b"video")
    (old / "sub" / ".clip_cache.txt").write_text(V2 + "\n" + _line(old / "sub" / "a.mp4"))
    shutil.copytree(old, new)
    shutil.rmtree(old)
    assert _relocated(new / ".clip_cache.txt", new).lookup(new / "sub" / "a.mp4") == "discarded"


def test_a_moved_gif_is_not_encoded_again(folder, run_cli, stub, tmp_path):
    d = folder("mv1")
    _tiny_gif(d / "a.gif")
    assert "[DISCARDED]" in run_cli("gifs", d, "--no-delete", "--target", "avif")
    moved = tmp_path / "elsewhere" / "mv1"
    shutil.copytree(d, moved)
    shutil.rmtree(d)
    log = tmp_path / "ffmpeg.calls"
    out = run_cli("gifs", moved, "--no-delete", "--target", "avif", path=_counting_stub(stub, "ffmpeg", log))
    assert "1 moved file(s) recognised" in out and "Cache (this scan):    1 file(s)" in out, out
    assert str(moved) not in (log.read_text() if log.exists() else ""), "no encode"
    assert _entries(moved / ".gif_cache.txt") == {f"{moved}/a.gif": "discarded"}


@pytest.mark.slow
def test_videos_copied_to_another_place_are_not_checked_again(folder, run_cli, tmp_path):
    """The owner's case: a folder copied to another disk with its cache, the
    old copy still there; every video was checked again."""
    d = folder("mv2", "l.mp4=long.mp4")
    assert "Re-encoded:           1" in run_cli("video", d, *FAST, "--no-delete")
    copied = tmp_path / "other-disk" / "mv2"
    shutil.copytree(d, copied)
    out = run_cli("video", copied, *FAST, "--no-delete")
    assert "2 moved file(s) recognised" in out, out
    assert "Cache (this scan):    2 file(s)" in out and "Re-encoded:           0 file(s)" in out, out
    entries = _entries(copied / cache.VIDEO_CACHE)
    assert entries[f"{copied}/l.mp4"] == "done" and entries[f"{copied}/l_h265.mp4"] == "output"
    assert entries[f"{d}/l.mp4"] == "done", "the old copy keeps its own"


def test_a_subfolder_cache_from_a_copy_elsewhere_is_left_out(tmp_path):
    """A subfolder's cache whose files are still there describes another run
    (another source or target), not a move: test_cache_of_other_target_is_ignored."""
    old, new = tmp_path / "old", tmp_path / "new"
    (old / "sub").mkdir(parents=True)
    (old / "sub" / "a.mp4").write_bytes(b"video")
    (old / "sub" / ".clip_cache.txt").write_text(V2 + "\n" + _line(old / "sub" / "a.mp4"))
    shutil.copytree(old, new)
    assert _relocated(new / ".clip_cache.txt", new).lookup(new / "sub" / "a.mp4") is None


def test_the_pages_folder_tree_counts_a_moved_file_without_writing(tmp_path):
    from media_optimizer import config, folders
    from media_optimizer.stages import gifs

    s = config.Settings()
    fp = cache.fingerprint(s, gifs.GifStage.cache_settings)
    old, new = tmp_path / "old", tmp_path / "new"
    (old / "sub").mkdir(parents=True)
    _tiny_gif(old / "sub" / "a.gif")
    (old / ".gif_cache.txt").write_text(V2 + "\n" + _line(old / "sub" / "a.gif", fp=fp))
    shutil.copytree(old, new)
    before = (new / ".gif_cache.txt").read_text()
    found: list = []
    folders.media_counts(new, s, found)
    assert folders.CacheView(new, new, found, False).counts(s) == {"sub": (1, 0)}
    assert (new / ".gif_cache.txt").read_text() == before
