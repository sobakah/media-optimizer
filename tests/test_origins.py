"""Which original a result belongs to: what the caches say about it, and that
a name and a time alone never cost a file."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from media_optimizer import cache
from media_optimizer.stages.video import CACHE_NAME

MOMENT = 10**18
DELETE = ("--delete", "--force-delete")


def picture(path: Path, colour) -> None:
    im = Image.new("RGB", (96, 64), colour)
    ImageDraw.Draw(im).ellipse((8, 8, 60, 50), fill=(255 - colour[0], 40, 255 - colour[2]))
    im.save(path)
    os.utime(path, ns=(MOMENT, MOMENT))


@pytest.fixture
def export(tmp_path) -> Path:
    """foo.jpg and another picture foo.png, saved at one moment."""
    d = tmp_path / "export"
    d.mkdir()
    picture(d / "foo.jpg", (200, 30, 30))
    picture(d / "foo.png", (10, 200, 90))
    return d


def names(d: Path) -> list[str]:
    return sorted(p.name for p in d.glob("foo*"))


@pytest.mark.parametrize("moved", [False, True])
def test_the_second_of_two_pictures_of_one_moment_in_a_later_run(export, run_cli, moved):
    """foo.jpg was converted and removed first. foo.png then counted as done, as foo.jxl has its name
    and time. The record also holds when the folder was moved (or is another computer's path)."""
    d = export
    keep = d.parent / "foo.png"
    (d / "foo.png").rename(keep)
    assert run_cli("images", d, *DELETE).rc == 0
    assert names(d) == ["foo.jxl"]
    if moved:
        d = d.rename(d.with_name("elsewhere"))
    keep.rename(d / "foo.png")
    for _ in range(2):
        out = run_cli("images", d, *DELETE)
        assert names(d) == ["foo.jxl", "foo_1.jxl"], out


def test_a_record_of_a_subfolder_counts_for_the_folder_above(export, run_cli):
    (export / "foo.png").rename(export.parent / "foo.png")
    assert run_cli("images", export, *DELETE).rc == 0
    (export.parent / "foo.png").rename(export / "foo.png")
    top = export.parent / "top"
    top.mkdir()
    export.rename(top / "sub")
    out = run_cli("images", top, *DELETE)
    assert names(top / "sub") == ["foo.jxl", "foo_1.jxl"], out


@pytest.mark.parametrize("recorded", [True, False])
def test_a_queued_original_whose_result_is_gone_is_kept(export, run_cli, recorded):
    """The trash refused both. foo.png's own result went, and --force-delete took foo.jpg's for it: the
    only copy was deleted. Without a record (an older version's list), the pictures are compared."""
    d = export
    out = run_cli("images", d, "--delete", "-j", "1")     # one at a time, so foo.jpg gets foo.jxl
    assert names(d) == ["foo.jpg", "foo.jxl", "foo.png", "foo_1.jxl"], out
    (d / "foo_1.jxl").unlink()
    (d / "foo.jpg").unlink()
    if not recorded:
        (d / ".img_cache.txt").unlink()
    out = run_cli("images", d, *DELETE)
    if recorded:                       # known not to be converted: done again, and only then deleted
        assert names(d) == ["foo.jxl", "foo_1.jxl"], out
    else:
        assert names(d) == ["foo.jxl", "foo.png"] and "stay in" in out, out
        assert str(d / "foo.png") in (d / ".img_pending_deletes.txt").read_text()


@pytest.mark.parametrize("recorded", [True, False])
def test_a_queued_original_goes_when_its_result_is_there(export, run_cli, recorded):
    d = export
    assert run_cli("images", d, "--delete").rc == 0
    if not recorded:
        (d / ".img_cache.txt").unlink()
    out = run_cli("images", d, *DELETE)
    assert names(d) == ["foo.jxl", "foo_1.jxl"], out
    assert not (d / ".img_pending_deletes.txt").exists()


@pytest.mark.parametrize("recorded", [True, False])
def test_a_queued_video_is_kept_when_the_result_is_another_ones(tmp_path, media, run_cli, recorded):
    """a.mov's result has the name and time a.mp4's had."""
    d = tmp_path / "v"
    d.mkdir()
    shutil.copy2(media / "long.mp4", d / "a.mp4")
    os.utime(d / "a.mp4", ns=(MOMENT, MOMENT))
    args = ("video", d, "--encoder", "cpu", "--preset", "ultrafast", "--min-size", "0", "--crf", "35", "--delete")
    assert run_cli(*args).rc == 0 and (d / "a_h265.mp4").exists()
    (d / "a_h265.mp4").unlink()
    (d / CACHE_NAME).unlink()
    keep = (d / "a.mp4").rename(tmp_path / "a.mp4")
    pending = (d / ".video_pending_deletes.txt").read_text()
    shutil.copy2(media / "withaudio.mp4", d / "a.mov")
    os.utime(d / "a.mov", ns=(MOMENT, MOMENT))
    assert run_cli(*args, "--force-delete", "--keep-larger").rc == 0
    assert (d / "a_h265.mp4").exists() and not (d / "a.mov").exists()
    keep.rename(d / "a.mp4")
    (d / ".video_pending_deletes.txt").write_text(pending)
    if not recorded:
        (d / CACHE_NAME).unlink()
    out = run_cli(*args, "--force-delete")
    assert (d / "a.mp4").exists() and "stay in" in out, out


def test_verify_goes_by_what_a_result_was_made_from(tmp_path, media, run_cli):
    """a.mov is gone; a.webm has its time. --fix deleted a.mp4, which was fine, as a broken copy of a.webm."""
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    shutil.copy2(media / "long.mp4", src / "a.mov")
    os.utime(src / "a.mov", ns=(MOMENT, MOMENT))
    assert run_cli("video", src, out, "--encoder", "cpu", "--preset", "ultrafast", "--min-size", "0").rc == 0
    (src / "a.mov").unlink()
    shutil.copy2(media / "clip.mp4", src / "a.webm")
    os.utime(src / "a.webm", ns=(MOMENT, MOMENT))
    result = run_cli("verify", src, out, "--fix")
    assert (out / "a.mp4").exists() and "No original:          1" in result, result


@pytest.mark.parametrize("same_time", [False, True])
def test_verify_compares_an_original_edited_since(tmp_path, media, run_cli, same_time):
    """Its record is of the longer video: the outdated result counted as one without an original, and all as fine."""
    src, out = tmp_path / "src", tmp_path / "out"
    src.mkdir()
    shutil.copy2(media / "long.mp4", src / "a.mp4")
    os.utime(src / "a.mp4", ns=(MOMENT, MOMENT))
    assert run_cli("video", src, out, "--encoder", "cpu", "--preset", "ultrafast", "--min-size", "0").rc == 0
    shutil.copyfile(media / "clip.mp4", src / "a.mp4")
    if same_time:
        os.utime(src / "a.mp4", ns=(MOMENT, MOMENT))
    result = run_cli("verify", src, out)
    assert result.rc == 1 and "[DURATION]" in result, result
    run_cli("verify", src, out, "--fix")
    assert (out / "a.mp4").exists(), "not known to be made from the file there now"


def test_the_record(tmp_path):
    """Names with tabs, results that changed, sources that changed, and no file to write to."""
    src, dest = tmp_path / "a\tb ü.png", tmp_path / "a\tb ü.jxl"
    src.write_bytes(b"source")
    dest.write_bytes(b"result")
    for p in (src, dest):
        os.utime(p, ns=(MOMENT, MOMENT))

    def fresh(**kwargs):
        sc = cache.StageCache(tmp_path / ".c.txt", **{"enabled": True, "dry_run": False, "fingerprint": "x", **kwargs})
        sc.load()
        return sc
    off = fresh(enabled=False)
    off.made(dest, src, 6)
    assert off.made_from(dest, src) is True and not (tmp_path / ".c.txt").exists()
    assert fresh().made_from(dest, src) is None
    fresh().made(dest, src, 6)
    assert fresh().made_from(dest, src) is True and fresh(enabled=False).made_from(dest, src) is True
    other = tmp_path / "a\tb ü.jpg"
    other.write_bytes(b"source")
    os.utime(other, ns=(MOMENT, MOMENT))
    assert fresh().made_from(dest, other) is False
    fresh()._compact()
    assert fresh().made_from(dest, other) is False, "the records stay when the file is rewritten"
    src.write_bytes(b"edited, longer")
    assert fresh().made_from(dest, src) is False
    dest.write_bytes(b"another result")
    assert fresh().made_from(dest, other) is None
