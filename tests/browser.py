"""A headless Chrome or Chromium for the tests of the page's script, driven over
its debugging pipe (the DevTools protocol), so it needs no package. It has its own
profile and home folder and reaches no other computer."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import time

CHROME = next(filter(None, map(shutil.which, ("google-chrome", "google-chrome-stable", "chromium",
                                              "chromium-browser", "chrome"))), None)


class Browser:
    """One tab: Browser(profile).open(url), then keys and clicks as a person makes them."""

    def __init__(self, profile, hosts: str = ""):
        """*hosts*: "MAP name:port address:port" for a page under another address."""
        read_commands, self._out = os.pipe()
        self._in, write_answers = os.pipe()
        rules = ", ".join(filter(None, (hosts, "MAP * ~NOTFOUND", "EXCLUDE 127.0.0.1")))
        # sh gives Chrome the two pipes as the numbers it expects.
        self.process = subprocess.Popen(
            ["sh", "-c", f'exec "$0" "$@" 3<&{read_commands} 4>&{write_answers}', CHROME, "--headless=new",
             "--remote-debugging-pipe", f"--user-data-dir={profile}", f"--host-resolver-rules={rules}",
             "--no-first-run", "--disable-background-networking", "--disable-component-update",
             "--disable-gpu", "--mute-audio", "--window-size=1200,900", "about:blank"],
            pass_fds=(read_commands, write_answers), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        os.close(read_commands)
        os.close(write_answers)
        self._buffer, self._id, self._session = b"", 0, None
        targets = self._call("Target.getTargets")["targetInfos"]
        page = next(t["targetId"] for t in targets if t["type"] == "page")
        self._session = self._call("Target.attachToTarget", targetId=page, flatten=True)["sessionId"]

    def _call(self, method, **params):
        self._id += 1
        message = {"id": self._id, "method": method, "params": params}
        if self._session:
            message["sessionId"] = self._session
        os.write(self._out, json.dumps(message).encode() + b"\0")
        while True:
            while b"\0" not in self._buffer:
                data = os.read(self._in, 1 << 16)
                assert data, "the browser has ended"
                self._buffer += data
            raw, _, self._buffer = self._buffer.partition(b"\0")
            answer = json.loads(raw)
            if answer.get("id") == self._id:           # everything else is an event
                assert "error" not in answer, (method, answer)
                return answer["result"]

    def open(self, url):
        self._call("Page.navigate", url=url)

    def js(self, expression):
        result = self._call("Runtime.evaluate", expression=expression, returnByValue=True, awaitPromise=True)
        assert "exceptionDetails" not in result, result
        return result["result"].get("value")

    def wait(self, expression, timeout=10):
        """The value of a JavaScript expression once it is true."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            value = self.js(expression)
            if value:
                return value
            time.sleep(0.05)
        raise AssertionError(f"not on the page: {expression}\n{self.js('document.body.innerText')[-800:]}")

    def press(self, key, repeats=0, interval=0.1):
        """A key, held for *repeats* repetitions as the keyboard sends them."""
        code, number, text = ("Enter", 13, "\r") if key == "Enter" else (f"Key{key.upper()}", ord(key.upper()), key)
        event = {"key": key, "code": code, "windowsVirtualKeyCode": number, "text": text}
        self._call("Input.dispatchKeyEvent", type="keyDown", **event)
        for _ in range(repeats):
            time.sleep(interval)
            self._call("Input.dispatchKeyEvent", type="keyDown", autoRepeat=True, **event)
        self._call("Input.dispatchKeyEvent", type="keyUp", **event)

    def click(self, selector):
        """A click with the mouse on the first element that matches."""
        x, y = self.wait(f"""(() => {{ const e = document.querySelector({json.dumps(selector)});
            if (!e) return null; e.scrollIntoView({{block: 'center'}}); const r = e.getBoundingClientRect();
            return [r.x + r.width / 2, r.y + r.height / 2]; }})()""")
        for kind in ("mousePressed", "mouseReleased"):
            self._call("Input.dispatchMouseEvent", type=kind, x=x, y=y, button="left", clickCount=1)

    def close(self):
        self.process.terminate()
        self.process.wait(timeout=20)
        os.close(self._out)
        os.close(self._in)
