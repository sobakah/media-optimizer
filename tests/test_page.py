"""What the page's script does, in a real browser without a window (skipped
without Chrome or Chromium); browser.py is keepbest's."""

from __future__ import annotations

import re
import subprocess
import sys
import time

import pytest

from browser import CHROME, Browser
from conftest import _env, snapshot

pytestmark = pytest.mark.skipif(CHROME is None, reason="no Chrome or Chromium")
START = ".start .btn-primary"
CAN_START = f"!document.querySelector({START!r}).disabled"


@pytest.fixture
def page(tmp_path):
    """page(*args): media-optimizer's page on these folders, in a browser."""
    started = []

    def start(*args) -> Browser:
        proc = subprocess.Popen([sys.executable, "-m", "media_optimizer", "run", "--no-browser", *map(str, args)],
                                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env=_env({"DISPLAY": ":99"}, None))
        started.append((proc, None))
        address = re.search(r"http\S+", proc.stdout.readline()).group(0)
        browser = Browser(tmp_path / "chrome")
        started[-1] = (proc, browser)
        browser.open(address)
        browser.wait(f"!!document.querySelector({START!r})")
        return browser
    yield start
    for proc, browser in started:
        if browser is not None:
            browser.close()
        proc.terminate()
        proc.wait(20)
        proc.stdout.close()


def _type(page: Browser, field: str, text: str) -> None:
    page.js(f"document.querySelector({field!r}).select()")
    page._call("Input.insertText", text=text)


def test_start_waits_until_typed_folders_are_applied(folder, tmp_path, page):
    """Start took the folders applied last: with a target typed but not
    applied it converted in place and removed the originals."""
    d = folder("b1", "photo.jpg")
    before = snapshot(d)
    p = page(d)
    assert p.js(CAN_START)
    _type(p, "#target", str(tmp_path / "out"))
    p.wait("document.body.innerText.includes('choose “Use these folders” first')")
    p.click(START)
    assert not p.js(CAN_START) and not p.js("document.body.innerText.includes('The run has finished')")
    p.click(".field + .row .btn")
    p.wait(CAN_START)
    p.click(START)
    p.wait("document.body.innerText.includes('The run has finished')", 60)
    assert (tmp_path / "out" / "photo.jxl").exists() and snapshot(d) == before


def test_an_error_stays_long_enough_to_read(folder, page):
    """Every answer to "what is new?" took the message away, at the latest
    after five seconds and often at once."""
    p = page(folder("b3", "photo.jpg"))
    p.js("""(() => { const field = document.querySelector('input[type=number]'); field.value = '999999';
         field.dispatchEvent(new Event('change', { bubbles: true })); })()""")
    p.click(START)
    p.wait("!!document.querySelector('.toast-error')")
    time.sleep(7)
    assert p.js("!!document.querySelector('.toast-error')")


def test_start_is_possible_after_the_same_folders_were_applied(folder, page):
    """The source typed as the target means in place; the form keeps its place then."""
    d = folder("b2", "photo.jpg")
    p = page(d)
    _type(p, "#target", str(d))
    p.wait(f"!({CAN_START})")
    p.click(".field + .row .btn")
    p.wait(CAN_START)
    assert p.js("document.querySelector('#target').value") == ""


def test_choosing_single_files(folder, tmp_path, page):
    d, o = folder("b4", "a/1.jpg=photo.jpg", "a/2.jpg=photo.jpg", "3.jpg=photo.jpg"), tmp_path / "b4out"
    p = page(d, o, "--no-log", "--no-journal")
    folder_box = "document.querySelector('.tree > li:nth-child(2) > label input')"
    row = ".tree > li:nth-child(2) .tree-files li:nth-child({}) input"
    p.click(".tree > li:nth-child(1) > label input")
    p.click(".tree > li:nth-child(2) > button[aria-expanded]")
    p.wait(f"!!document.querySelector({row.format(2)!r})")
    p.click(row.format(1))
    p.wait(f"{folder_box}.indeterminate && document.body.innerText.includes('1 of 2 chosen')")
    p.click(row.format(2))                                    # none left: the folder's box is off
    p.wait(f"!{folder_box}.indeterminate && !{folder_box}.checked")
    p.click(row.format(2))
    p.wait(f"{folder_box}.indeterminate")
    p.click(START)
    p.wait("document.body.innerText.includes('The run has finished')", 60)
    assert {f.relative_to(o).as_posix() for f in o.rglob("*.jxl")} == {"a/2.jxl"}


def _button(page: Browser, *texts: str) -> None:
    found = f"[...document.querySelectorAll('button')].find(b => b.offsetParent && {list(texts)}.includes(b.textContent.trim()))"
    page.wait(f"!!{found} && !{found}.disabled")
    page.js(f"{found}.click()")


@pytest.mark.parametrize("change", ["target", "defaults", "language"])
def test_the_choice_stays_when_the_form_is_made_anew(folder, tmp_path, page, change):
    """All was chosen again, and Start converted files nobody had picked."""
    d = folder("b6", "a/1.jpg=photo.jpg", "a/2.jpg=photo.jpg", "3.jpg=photo.jpg", "b/4.jpg=photo.jpg")
    p = page(d, "--no-log", "--no-journal")
    first = ".tree > li:nth-child(2) .tree-files li:nth-child(1) input"
    p.click(".tree > li:nth-child(1) > label input")
    p.click(".tree > li:nth-child(3) > label input")
    p.click(".tree > li:nth-child(2) > button[aria-expanded]")
    p.wait(f"!!document.querySelector({first!r})")
    p.click(first)
    boxes = "JSON.stringify([...document.querySelectorAll('.tree > li > label input')].map(b => [b.checked, b.indeterminate]))"
    chosen = "[[false,false],[true,true],[false,false]]"
    p.wait(f"{boxes} === '{chosen}'")
    p.js("window.old = document.querySelector('.tree')")
    if change == "target":
        _type(p, "#target", str(tmp_path / "b6out"))
        p.click(".field + .row .btn")
    else:
        _button(p, "Defaults")
        value = {"defaults": ("#d-jxl_effort", "3"), "language": ("#d-language", "de")}[change]
        p.wait(f"!!document.querySelector({value[0]!r})")
        p.js(f"(() => {{ const f = document.querySelector({value[0]!r}); f.value = {value[1]!r};"
             " f.dispatchEvent(new Event('change', { bubbles: true })); })()")
        _button(p, "Save as defaults")
    p.wait("!!document.querySelector('.tree') && document.querySelector('.tree') !== window.old", 20)
    time.sleep(0.3)
    assert p.js(boxes) == chosen
    if change == "language":
        p.wait("document.documentElement.lang === 'de'")
    else:
        if change == "defaults":
            _button(p, "Back")
        p.click(START)
        p.wait("document.body.innerText.includes('The run has finished')", 60)
        assert {f.name for f in tmp_path.rglob("*.jxl")} == {"2.jxl"}


def test_a_preset_fills_in_the_form(folder, tmp_path, page):
    """A field changed afterwards makes the values one's own, and they come back; asm stays throughout."""
    config = tmp_path / "c.json"
    config.write_text('{"cpu_x265_params": "asm=avx2:aq-mode=3:no-sao=1", "cpu_crf": 21}')
    p = page(folder("b5", "photo.jpg"), "--config", config)
    value = "document.querySelector('#f-{}').value"
    pick = ("(() => {{ const s = document.querySelector('#f-preset-video'); s.value = {!r};"
            " s.dispatchEvent(new Event('change', {{ bubbles: true }})); }})()")
    shown, crf, params = (value.format(n) for n in ("preset-video", "cpu_crf", "cpu_x265_params"))
    assert p.js(shown) == "" and p.js(value.format("preset-image")) == "standard"
    p.js(pick.format("film"))
    p.wait(f"{shown} === 'film' && {crf} === '22'")
    assert p.js(params) == "asm=avx2" and p.js(value.format("cpu_tune")) == "grain"
    p.js(pick.format(""))
    p.wait(f"{shown} === '' && {crf} === '21' && {params} === 'asm=avx2:aq-mode=3:no-sao=1'")
    p.js(pick.format("standard"))
    p.wait(f"{shown} === 'standard' && {params} === 'asm=avx2:aq-mode=3:no-sao=1'")


# --- the notification when a run has ended -----------------------------------------
# In place of the browser's own: nothing shows on a desktop. *looking*: the page is in front.
STAND_IN = """(() => { window.sent = []; window.looking = false; document.hasFocus = () => window.looking;
    window.Notification = class { constructor(title, options) { sent.push(options.body); } close() {} };
    Notification.requestPermission = async () => (Notification.permission = window.allowed); })()"""
SWITCH = ".notify input"
IS_ON = f"document.querySelector({SWITCH!r}).checked"
DONE = "The run has finished."
PREVIEW = "The preview has finished. You can run it for real now."


def switch_on(p, allowed="granted"):
    p.js(STAND_IN)
    p.js(f"window.allowed = {allowed!r}")
    p.click(SWITCH)


def finished(p, heading):
    p.wait(f"document.querySelector('.finished h1')?.innerText === {heading!r}", 60)
    p.js("new Promise((done) => setTimeout(done, 200))")


@pytest.mark.parametrize("looking, on, expected", [(False, True, [PREVIEW, DONE]), (True, True, []), (False, False, [])],
                         ids=["elsewhere", "looking", "off"])
def test_a_finished_run_is_told_to_who_looks_elsewhere(folder, page, looking, on, expected):
    p = page(folder("n1", "photo.jpg"), "-n", "--no-log", "--no-journal")
    p.js(STAND_IN)
    if on:
        switch_on(p)
        p.wait(f"{IS_ON} && sent.length === 1")               # how it looks, at once
    p.js(f"window.sent = []; window.looking = {str(looking).lower()}")
    p.click(START)
    finished(p, "The preview has finished.")
    assert p.js("sent") == expected[:1]
    time.sleep(2.5)                                           # the page asks again: told once
    assert p.js("sent") == expected[:1]
    p.click(".finished .btn-primary")
    finished(p, DONE)
    assert p.js("sent") == expected


@pytest.mark.parametrize("how", ["stopped", "background"])
def test_a_run_the_reader_knows_about_is_not_told(folder, page, stub, how):
    """Stopped by the reader, or in the background, where the desktop's notification tells it."""
    stub("notify-send", "exit 0\n")
    stub("cjxl", 'sleep 3\nPATH="${PATH#*:}" exec cjxl "$@"\n')
    p = page(folder("n2", "photo.jpg"), "--no-log", "--no-journal")
    switch_on(p)
    p.wait("sent.length === 1")
    p.js("window.sent = []; window.confirm = () => true")
    p.click(START)
    p.wait("!!document.querySelector('.stage.running')", 20)    # from here on the run handles Ctrl+C itself
    if how == "stopped":
        p.click(".topbar .btn-danger")
        finished(p, "The run was stopped. Its progress is saved: the next start offers to resume it.")
    else:
        p.click(".topbar .btn:not(.btn-danger)")
        p.wait("document.body.innerText.includes('Keeps running when you close this tab')")
        finished(p, DONE)
    assert p.js("sent") == []


def test_a_browser_that_refuses_notifications_says_so(folder, page):
    p = page(folder("n3", "photo.jpg"))
    switch_on(p, "denied")
    for _ in range(2):                                        # the switch goes back each time
        p.wait(f"document.querySelector('.notify').innerText.includes('blocks notifications') && !{IS_ON}")
        p.click(SWITCH)
    assert p.js("sent") == []


def test_a_closed_page_leaves_the_next_media_optimizer_alone(folder, page):
    """It would load itself again there, now that both have the same address."""
    p = page(folder("n4", "photo.jpg"))
    p.js("""(() => { window.asked = 0; const real = fetch; window.fetch = (...a) => { asked++; return real(...a); };
             [...document.querySelectorAll('.topbar .btn')].find((b) => b.textContent.trim() === 'Close').click(); })()""")
    p.wait("document.body.innerText.includes('You can close this tab')")
    p.js("new Promise((done) => setTimeout(done, 300)).then(() => { window.asked = 0; })")
    time.sleep(2.5)                                           # it asked again every two seconds
    assert p.js("asked") == 0
