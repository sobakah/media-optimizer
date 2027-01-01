"""The program in other languages: the catalogues, which language is chosen, and what stays English."""
from __future__ import annotations

import importlib.util
import json
import re
import sys
import threading

import pytest
import test_server

from media_optimizer import config, desktop, gpu, i18n, ui, web
from media_optimizer.config import Settings, SettingsError
from media_optimizer.stages.base import Context
from media_optimizer.stages.clips import ClipStage
from media_optimizer.stages.gifs import GifStage

from conftest import PYDIR
from test_server import _net, _start

share, proxied = test_server.share, test_server.proxied   # its fixtures


def _tool():
    spec = importlib.util.spec_from_file_location("translations", PYDIR / "tools" / "translations.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _page(srv, language="", **kwargs) -> tuple[str, dict, str]:
    """The page as a browser with *language* gets it: its language, its catalogue, the HTML."""
    page = _net(srv, "GET", "/", headers={"Accept-Language": language}, **kwargs)[1].decode()
    assert "{{" not in page and "@catalogue@" not in page and "@language@" not in page
    data = json.loads(re.search(r'<script[^>]*id="catalogue"[^>]*>(.*?)</script>', page, re.S).group(1))
    assert re.search(r'<html lang="([^"]+)"', page).group(1) == data["language"]
    return data["language"], data["messages"], page


@pytest.fixture
def german(monkeypatch):
    monkeypatch.setenv("LANG", "de_DE.UTF-8")


@pytest.fixture
def untranslated(monkeypatch):
    """The texts looked up in the German catalogue and not found there."""
    missing = []

    class Messages(dict):
        def get(self, key, default=None):
            if key and key not in self:
                missing.append(key)
            return super().get(key, default)

    catalogue = i18n.catalogue("de")
    monkeypatch.setattr(catalogue, "messages", Messages(catalogue.messages))
    return missing


# --- the catalogues ------------------------------------------------------------------
def test_every_text_is_translated():
    """tools/translations.py puts new and changed texts into translations/*.po."""
    assert _tool().problems() == []


# --- which language ------------------------------------------------------------------
def test_the_language_follows_the_setting_then_the_system(monkeypatch, tmp_path):
    path = tmp_path / "c.json"
    for setting, system, wanted in (("system", "de_AT.UTF-8", "de"), ("system", "fr_FR.UTF-8", "en"),
                                    ("en", "de_DE.UTF-8", "en"), ("de", "C.UTF-8", "de")):
        path.write_text(json.dumps({"language": setting}))
        monkeypatch.setenv("LANG", system)
        config.choose_language(path)
        assert i18n.language() == wanted, (setting, system)


def test_an_unknown_language_is_an_error(tmp_path):
    path = tmp_path / "c.json"
    path.write_text('{"language": "klingon"}')
    with pytest.raises(SettingsError, match="language"):
        config.load_settings(path)


def test_a_broken_config_file_is_reported_in_the_systems_language(run_cli, tmp_path, german):
    (tmp_path / "test-config.json").write_text("{")
    result = run_cli("images", tmp_path)
    assert result.rc == config.RC_BAD_SETTING and "ist kein gültiges JSON" in result


def test_a_servers_page_has_its_readers_language(proxied, monkeypatch):
    assert _page(proxied)[:2] == ("en", {})
    monkeypatch.setenv("LANG", "en_GB.UTF-8")                  # says nothing about who reads the page
    language, messages, _ = _page(proxied, "de-DE,en;q=0.5")
    assert language == "de" and messages["Settings"] == ["Einstellungen"]
    assert _page(proxied, "fr")[0] == "en"
    answers = [_net(proxied, "POST", "/api/start", {"source": "/nope"}, headers={"Accept-Language": code})
               for code in ("de", "en")]
    assert answers[0][0].status == answers[1][0].status >= 400
    assert json.loads(answers[0][1])["error"] != json.loads(answers[1][1])["error"]


def test_the_setting_wins_over_the_browser(proxied):
    proxied.session.settings.language = "en"
    assert _page(proxied, "de")[0] == "en"


def test_on_this_computer_the_systems_language_comes_first(monkeypatch, tmp_path):
    srv = web._Server(web.Session(Settings(), {}, tmp_path, None), "secret")
    try:
        handler = type("Request", (), {"server": srv, "headers": {"Accept-Language": "de"}})
        assert web._Handler._language(handler) == "de"             # the system says nothing
        monkeypatch.setenv("LANG", "en_GB.UTF-8")
        assert web._Handler._language(handler) == "en"
    finally:
        srv.server_close()


def test_the_login_page_is_translated_before_the_login(share):
    srv = _start(share, proxy_key="", password="pw")
    try:
        language, messages, page = _page(srv, "de", key="")
        assert language == "de" and messages and "login.js" in page
        assert _net(srv, "GET", "/static/i18n.js", key="")[0].status == 200
    finally:
        srv.shutdown()
        srv.server_close()


def test_a_saved_language_counts_at_once(tmp_path):
    path = tmp_path / "c.json"
    path.write_text("{}")
    session = web.Session(Settings(), {}, tmp_path, None, config=path)
    session.save_defaults({"language": "de"})
    assert json.loads(path.read_text())["language"] == "de"
    assert session.settings.language == "de" and i18n.language() == "de"


def test_a_run_speaks_the_language_of_its_page(tmp_path):
    """On a server the browser's: the run itself couldn't know it."""
    for page, setting, wanted in (("de", "system", "de"), ("de", "en", "en")):
        session = web.Session(Settings(log=False, language=setting), {}, tmp_path, None)
        session.command = lambda *a: [sys.executable, "-c", "import os; print('speaks', os.environ['MO_LANGUAGE'])"]
        i18n.use(page)
        session.start({"settings": {"journal_file": str(tmp_path / "journal")}})
        test_server._wait(lambda: session.phase != "running")
        assert any(f"speaks {wanted}" in line for line in session.log.lines), (page, setting)


def test_a_thread_keeps_the_language_it_was_started_for():
    i18n.use("de")
    seen = []
    for target in (i18n.bound(lambda: seen.append(i18n.language())), lambda: seen.append(i18n.language())):
        thread = threading.Thread(target=target)
        thread.start()
        thread.join()
    assert seen == ["de", "en"]


# --- what a run says -----------------------------------------------------------------
def _sources(tmp_path, media, *names):
    src = tmp_path / "src"
    src.mkdir()
    for name in names:
        (src / name).write_bytes((media / name).read_bytes())
    return src


def _boxes_are_straight(text: str) -> None:
    edges = [line for line in text.splitlines() if line[:1] in "╔║╠╟╚" and line]
    assert edges and {ui.visible_width(line) for line in edges} == {ui.BOX_WIDTH + 2}


def test_a_run_in_german(main, media, tmp_path, german, untranslated, monkeypatch):
    src = _sources(tmp_path, media, "photo.jpg", "fake.jpg", "garbage.png")
    monkeypatch.setenv("MO_LOG", "true")
    log, events, results = tmp_path / "run.log", tmp_path / "events", tmp_path / "results"
    monkeypatch.setenv("MO_LOG_FILE", str(log))
    result = main("--events", events, "--results", results, src, tmp_path / "out")
    assert result.rc == config.RC_PARTIAL and "ZUSAMMENFASSUNG: BILDER" in result and "SUMMARY" not in result
    assert untranslated == []
    _boxes_are_straight(result.text)
    # What programs read and the log file are the same in every language.
    assert "stage Images" in log.read_text() and "summary: 2 converted" in log.read_text()
    seen = [json.loads(line) for line in events.read_text().splitlines()]
    assert {e["outcome"] for e in seen if e["event"] == "done"} == {"converted", "failed"}
    assert {e["tag"] for e in seen if e["event"] == "message"} >= {"CORRECTED", "ERROR"}
    assert json.loads(results.read_text())["stages"][0]["title"] == "Images"


@pytest.mark.parametrize("command", [["gifs"], ["clips"], ["clips", "--format", "webp"], ["video"], ["verify"]])
def test_every_stage_in_german(main, media, tmp_path, german, untranslated, command):
    src = _sources(tmp_path, media, "photo.jpg")
    (tmp_path / "out").mkdir()
    main(*command, src, tmp_path / "out")
    main(*command, "-n", src) if command != ["verify"] else None
    assert untranslated == []


@pytest.mark.parametrize("stage", [GifStage, ClipStage])
@pytest.mark.parametrize("discarded", [0, 2])
def test_the_summary_names_the_discarded_once(stage, discarded, tmp_path):
    """The row was looked for by its English word, and added again."""
    i18n.use("de")
    made = stage(Context(Settings(), tmp_path, None))
    made.counters.discarded = discarded
    assert [value for label, value in made.summary_rows() if label.startswith("Verworfen")] == [f"{discarded} Datei(en)"]


def test_the_setting_chooses_english_on_a_german_system(run_cli, media, tmp_path, german):
    src = _sources(tmp_path, media, "photo.jpg")
    assert "IMAGE SUMMARY" in run_cli("images", src, tmp_path / "out", env={"MO_LANGUAGE": "en"})
    assert "ZUSAMMENFASSUNG: BILDER" in run_cli("images", src, tmp_path / "out2")


def test_the_self_tests_table_keeps_its_columns():
    for code in i18n.languages():
        i18n.use(code)
        assert [label for _, label in gpu.VARIANTS if ui.visible_width(i18n.tr(label)) > 34] == []


def test_the_address_line_is_the_same_in_every_language():
    """keepbest reads it."""
    assert web.ADDRESS_LINE not in i18n.catalogue("de").messages


def test_the_app_menu_entry_has_every_language(tmp_path):
    entry = desktop.entry_text(["media-optimizer"], tmp_path / "icon.svg").splitlines()
    for key in ("GenericName", "Comment", "Keywords"):
        assert any(line.startswith(f"{key}=") for line in entry) and any(line.startswith(f"{key}[de]=") for line in entry)
    assert next(line for line in entry if line.startswith("Keywords[de]=")).endswith(";")
