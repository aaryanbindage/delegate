"""Delegate Live: session auth, WebSocket streaming, input relay, server registry, app API.
Uses the synthetic screen (DELEGATE_LIVE_FAKE) so it never touches the real display or input."""
import base64
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

try:
    import PIL  # noqa: F401
    HAVE_PIL = True
except ImportError:
    HAVE_PIL = False

from delegate import live  # noqa: E402


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class WSClient:
    """Minimal browser-like WebSocket client (masks its frames)."""

    def __init__(self, url):
        assert url.startswith("ws://")
        hostport, path = url[5:].split("/", 1)
        host, port = hostport.rsplit(":", 1)
        self.s = socket.create_connection((host, int(port)), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /{path} HTTP/1.1\r\nHost: {hostport}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.f = self.s.makefile("rb")
        self.status = int(self.f.readline().split()[1])
        while self.f.readline() not in (b"\r\n", b""):
            pass

    def recv(self):
        b1, b2 = self.f.read(2)
        n = b2 & 0x7F
        if n == 126:
            n = struct.unpack(">H", self.f.read(2))[0]
        elif n == 127:
            n = struct.unpack(">Q", self.f.read(8))[0]
        data = self.f.read(n)
        op = b1 & 0x0F
        if op == 8:
            raise ConnectionError("closed")
        return data.decode() if op == 1 else data

    def send(self, obj):
        data = json.dumps(obj).encode()
        mask = os.urandom(4)
        head = bytes([0x81]) + (bytes([0x80 | len(data)]) if len(data) < 126
                                else bytes([0x80 | 126]) + struct.pack(">H", len(data)))
        self.s.sendall(head + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))

    def close(self):
        self.s.close()


@unittest.skipUnless(HAVE_PIL, "Pillow not installed")
class LiveHostTest(unittest.TestCase):
    def setUp(self):
        self.token = "t0ken"
        self.screen = live.FakeScreen()
        self.host = live.LiveHost(self.token, "bigbox", bind="127.0.0.1", port=free_port(),
                                  screen=self.screen).start()

    def tearDown(self):
        self.host.stop()

    def connect(self, viewer="laptop"):
        info = live.open_session(self.host.url, self.token, viewer)
        ws = WSClient(info["ws"])
        self.assertEqual(ws.status, 101)
        hello = json.loads(ws.recv())
        self.assertEqual(hello["t"], "hello")
        return info, ws, hello

    def wait_for(self, pred, timeout=3):
        end = time.time() + timeout
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.02)
        return False

    def test_bad_token_rejected(self):
        with self.assertRaises(live.LiveError):
            live.open_session(self.host.url, "wrong", "evil")

    def test_stream_input_and_single_use_ticket(self):
        info, ws, hello = self.connect()
        self.assertTrue(hello["control"])
        self.assertEqual(info["name"], "bigbox")
        f1 = ws.recv()
        self.assertTrue(f1.startswith(b"\xff\xd8"), "expected a JPEG frame")
        ws.send({"t": "ack"})
        f2 = ws.recv()
        self.assertTrue(f2.startswith(b"\xff\xd8"))
        self.assertEqual([v["name"] for v in self.host.viewer_list()], ["laptop"])
        ws.send({"t": "m", "x": 0.5, "y": 0.25})
        ws.send({"t": "d", "b": 0, "x": 0.5, "y": 0.25, "n": 2})
        ws.send({"t": "u", "b": 0, "x": 0.5, "y": 0.25})
        ws.send({"t": "w", "dx": 0, "dy": 120})
        ws.send({"t": "k", "c": "KeyA", "p": 1})
        ws.send({"t": "k", "c": "KeyA", "p": 0})
        ws.send({"t": "text", "s": "héllo"})
        self.assertTrue(self.wait_for(lambda: len(self.screen.events) >= 7), self.screen.events)
        self.assertEqual(self.screen.events, [("move", 0.5, 0.25), ("button", 0, True), ("button", 0, False),
                                              ("wheel", 0.0, 120.0), ("key", "KeyA", True),
                                              ("key", "KeyA", False), ("text", "héllo")])
        # the ticket was consumed by the first connection
        again = WSClient(info["ws"])
        self.assertEqual(again.status, 403)
        again.close()
        # host can kick the viewer
        self.host.kick()
        with self.assertRaises((ConnectionError, OSError, ValueError)):
            for _ in range(10):
                ws.recv()
        self.assertTrue(self.wait_for(lambda: not self.host.viewer_list()))
        ws.close()

    def test_view_only_ignores_input(self):
        self.host.view_only = True
        _, ws, hello = self.connect()
        self.assertFalse(hello["control"])
        ws.recv()
        ws.send({"t": "k", "c": "KeyA", "p": 1})
        ws.send({"t": "m", "x": 0.1, "y": 0.1})
        time.sleep(0.3)
        self.assertEqual(self.screen.events, [])
        ws.close()

    def test_frames_wait_for_acks(self):
        _, ws, _ = self.connect()
        for _ in range(live.IN_FLIGHT):
            self.assertTrue(ws.recv().startswith(b"\xff\xd8"))
        time.sleep(0.5)  # the screen keeps changing, but nothing more may be sent until the viewer acks
        sent = lambda: next(iter(self.host.viewers.values())).frames  # noqa: E731
        self.assertEqual(sent(), live.IN_FLIGHT)
        ws.send({"t": "ack"})
        self.assertTrue(ws.recv().startswith(b"\xff\xd8"))
        self.assertEqual(sent(), live.IN_FLIGHT + 1)
        ws.close()

    def test_fps_and_quality_switch(self):
        _, ws, _ = self.connect()
        t0, n = time.time(), 0
        while time.time() - t0 < 1.0:
            ws.recv()
            ws.send({"t": "ack"})
            n += 1
        # Shared CI runners vary wildly (11-60 fps), so CI only checks that frames keep flowing.
        # Run with DELEGATE_PERF=1 on a real machine to check speed (~50-60 fps on a laptop).
        floor = 40 if os.environ.get("DELEGATE_PERF") else 4
        self.assertGreater(n, floor, f"only {n} fps from a constantly changing screen")
        ws.send({"t": "q", "v": "sharp"})
        self.assertTrue(self.wait_for(lambda: next(iter(self.host.viewers.values())).quality == "sharp"))
        ws.close()


@unittest.skipUnless(HAVE_PIL, "Pillow not installed")
class LiveAppTest(unittest.TestCase):
    """Server registry + the desktop app's Live API, against a real `delegate serve`."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.port, cls.live_port = free_port(), free_port()
        senv = {**os.environ, "DELEGATE_HOME": str(cls.tmp / "srv"), "PYTHONPATH": str(ROOT)}
        cls.srv = subprocess.Popen([sys.executable, "-m", "delegate", "serve", "--host", "127.0.0.1",
                                    "--port", str(cls.port), "--no-bench"],
                                   env=senv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/api/health", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        cls.token = (cls.tmp / "srv" / "server" / "token").read_text().strip()
        cls.env_backup = {k: os.environ.get(k) for k in ("DELEGATE_HOME", "DELEGATE_LIVE_FAKE",
                                                         "DELEGATE_LIVE_BIND", "DELEGATE_LIVE_PORT")}
        os.environ.update({"DELEGATE_HOME": str(cls.tmp / "app"), "DELEGATE_LIVE_FAKE": "1",
                           "DELEGATE_LIVE_BIND": "127.0.0.1", "DELEGATE_LIVE_PORT": str(cls.live_port)})
        (cls.tmp / "app").mkdir()
        (cls.tmp / "app" / "client.json").write_text(json.dumps(
            {"server": f"http://127.0.0.1:{cls.port}", "token": cls.token, "device": "studio", "role": "device"}))

    @classmethod
    def tearDownClass(cls):
        cls.srv.terminate()
        cls.srv.wait(5)
        for k, v in cls.env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_share_list_connect_stop(self):
        from delegate.app import Api
        from delegate.config import client_config
        self.assertEqual(client_config().get("device"), "studio", "test config wasn't picked up")
        api = Api()
        self.assertFalse(api.live_state()["on"])
        self.assertEqual(api.live_set(True), {"ok": True})
        try:
            st = api.live_state()
            self.assertTrue(st["on"] and st["running"])
            self.assertTrue(self.wait_for(lambda: any(t["name"] == "studio" for t in api.live_targets())))
            t = next(t for t in api.live_targets() if t["name"] == "studio")
            self.assertEqual(t["url"], f"http://127.0.0.1:{self.live_port}")
            self.assertEqual(t["platform"], "fake")
            info = api.live_connect("studio")
            self.assertIn("ws", info, info)
            ws = WSClient(info["ws"])
            self.assertEqual(ws.status, 101)
            json.loads(ws.recv())
            self.assertTrue(ws.recv().startswith(b"\xff\xd8"))
            self.assertTrue(self.wait_for(lambda: [v["name"] for v in api.live_state()["viewers"]] == ["studio"]))
            ws.close()
            self.assertIn("error", api.live_connect("nonexistent"))
        finally:
            api.live_set(False)
        self.assertFalse(api.live_state()["running"])
        self.assertFalse(any(t["name"] == "studio" for t in api.live_targets()), "turning Live off unlists it")

    def wait_for(self, pred, timeout=4):
        end = time.time() + timeout
        while time.time() < end:
            if pred():
                return True
            time.sleep(0.05)
        return False


class KeymapTest(unittest.TestCase):
    def test_common_keys_mapped_on_every_os(self):
        common = ["KeyA", "KeyZ", "Digit0", "Enter", "Escape", "Backspace", "Tab", "Space", "ShiftLeft",
                  "ControlLeft", "AltLeft", "MetaLeft", "ArrowLeft", "ArrowDown", "F1", "F12", "Delete",
                  "Home", "End", "PageUp", "Minus", "Slash", "Quote", "BracketLeft", "Numpad5"]
        for name, table in (("mac", live.MAC_KEYS), ("win", live.WIN_KEYS), ("x11", live.X11_KEYS)):
            missing = [k for k in common if k not in table]
            self.assertEqual(missing, [], f"{name} keymap missing {missing}")
        self.assertEqual(len(set(live.MAC_KEYS.values())), len(live.MAC_KEYS), "duplicate mac keycodes")


if __name__ == "__main__":
    unittest.main()
