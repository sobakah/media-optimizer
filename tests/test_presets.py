"""Presets: values for a use that an option or the page fills in."""

from __future__ import annotations

import json
import subprocess

import pytest

from media_optimizer import cache, cli, config, web
from media_optimizer.stages import video

ALL = [(kind, p) for kind, presets in config.PRESETS.items() for p in presets]


def _info(path) -> dict:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v", "-show_streams", "-of", "json", str(path)],
                         stdout=subprocess.PIPE, text=True, check=True).stdout
    return json.loads(out)["streams"][0]


@pytest.mark.parametrize("kind, preset", ALL, ids=lambda v: getattr(v, "name", v))
def test_every_preset_has_valid_values(kind, preset):
    s = config.Settings()
    config.apply_preset(s, kind, preset.name)
    assert s.errors() == [] and not web.x265_refused(s.cpu_x265_params)
    assert (s == config.Settings()) is (preset.name == "standard"), "only the standard is what the defaults are"


def test_a_preset_replaces_all_another_one_set():
    for kind, presets in config.PRESETS.items():
        if kind == "video":
            assert {frozenset(p.values) for p in presets[1:]} == {frozenset(presets[0].values) - {"gpu_qp"}}


def _settings(*args):
    return cli._settings(cli.build_parser().parse_args(["run", "x", *args]))


def test_options_count_on_top_of_a_preset_and_the_file_below(tmp_path):
    file = tmp_path / "config.json"
    file.write_text(json.dumps({"cpu_crf": 30, "cpu_x265_params": "asm=avx512:aq-mode=3:no-sao=1", "gpu_workers": 1}))
    s = cli._settings(cli.build_parser().parse_args(["video", "x", "-c", str(file), "--crf", "24",
                                                     "--video-preset", "film"]))
    assert (s.cpu_crf, s.cpu_preset, s.cpu_tune, s.cpu_10bit, s.gpu_workers) == (24, "slow", "grain", True, 1)
    assert s.cpu_x265_params == "asm=avx512", "aq-mode goes, what is about the computer stays"
    both = _settings("--video-preset", "small", "--image-preset", "share")
    assert (both.cpu_crf, both.img_target, both.img_webp_quality) == (27, "webp", 85)


def test_an_unknown_preset_is_refused(run_cli):
    r = run_cli("video", "x", "--video-preset", "cinema")
    assert r.rc == 2 and "cinema" in str(r)


def test_the_new_settings_leave_caches_valid():
    def print_of(**kw):
        return cache.fingerprint(config.Settings(**kw), video.CACHE_SETTINGS, video.CACHE_SETTINGS_OPTIONAL)
    assert print_of() == cache.fingerprint(config.Settings(), video.CACHE_SETTINGS)
    assert len({print_of(), print_of(cpu_tune="grain"), print_of(cpu_10bit=True)}) == 3


@pytest.mark.parametrize("preset, source, wanted", [("film", "yuv420p", "yuv420p10le"),
                                                    ("film", "yuvj420p", "yuv420p10le"),
                                                    ("animation", "yuv422p", "yuv422p10le"),
                                                    ("animation", "yuv420p10le", "yuv420p10le"),
                                                    ("small", "yuv420p", "yuv420p")])
def test_a_preset_reaches_the_encoder(tmp_path, run_cli, preset, source, wanted):
    """Also through the picture check: a wrong colour range or format would show there."""
    d, o = tmp_path / "in", tmp_path / "out"
    d.mkdir()
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=size=320x240:rate=25", "-t", "2", "-vf",
                    "noise=alls=12:allf=t", "-c:v", "libx264", "-crf", "8", "-pix_fmt", source, str(d / "a.mp4")],
                   check=True)
    r = run_cli("video", d, o, "--no-log", "--min-size", "0", "--video-preset", preset, "--keep-larger",
                "--strict-visual", env={"MO_VISUAL_PSNR_MIN": "27"})
    assert r.rc == 0 and (o / "a.mp4").exists(), str(r)
    assert _info(o / "a.mp4")["pix_fmt"] == wanted
    written = (o / "a.mp4").read_bytes()                       # x265 writes its options into the video
    assert (b"aq-mode=0" in written) is (preset == "film")
