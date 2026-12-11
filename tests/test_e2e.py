"""End-to-end test: real server + real client in temp dirs. Run: python -m unittest -v"""
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


class E2E(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.port = free_port()
        cls.senv = {**os.environ, "DELEGATE_HOME": str(cls.tmp / "srv"), "PYTHONPATH": str(ROOT)}
        cls.cenv = {**os.environ, "DELEGATE_HOME": str(cls.tmp / "cli"), "PYTHONPATH": str(ROOT)}
        cls.srv = subprocess.Popen([sys.executable, "-m", "delegate", "serve", "--host", "127.0.0.1",
                                    "--port", str(cls.port), "--no-bench", "--slots", "1"],
                                   env=cls.senv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{cls.port}/api/health", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        cls.token = (cls.tmp / "srv" / "server" / "token").read_text().strip()
        cls.cli("connect", f"http://127.0.0.1:{cls.port}", cls.token, "--name", "laptop", "--no-bench")
        cls.proj = cls.tmp / "myproj"
        cls.proj.mkdir()

    @classmethod
    def tearDownClass(cls):
        cls.srv.terminate()
        cls.srv.wait(5)

    @classmethod
    def cli(cls, *args, cwd=None, check=True):
        r = subprocess.run([sys.executable, "-m", "delegate", *args], env=cls.cenv, cwd=cwd,
                           capture_output=True, text=True, timeout=60)
        if check and r.returncode not in (0,):
            raise AssertionError(f"{args} exited {r.returncode}\n{r.stdout}\n{r.stderr}")
        return r

    def ws(self):
        return self.tmp / "srv" / "server" / "projects" / "myproj"

    def test_1_run_sync_and_exit_code(self):
        (self.proj / "a.txt").write_text("hello from laptop")
        (self.proj / "gone.txt").write_text("x")
        (self.proj / "node_modules").mkdir()
        (self.proj / "node_modules" / "junk").write_text("should not ship")
        r = self.cli("run", "--", "cat a.txt; touch generated.cache; exit 3", cwd=self.proj, check=False)
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("hello from laptop", r.stdout)
        self.assertIn("failed", r.stdout)
        self.assertFalse((self.ws() / "node_modules").exists())
        # delete a file locally -> removed on server; job-generated file is kept
        (self.proj / "gone.txt").unlink()
        r = self.cli("run", "--", "ls", cwd=self.proj)
        self.assertNotIn("gone.txt", r.stdout)
        self.assertIn("generated.cache", r.stdout)

    def test_2_queue_cancel(self):
        r = self.cli("run", "-d", "--", "sleep 30", cwd=self.proj)
        long_id = r.stdout.split("queued job ")[1].split()[0]
        r = self.cli("run", "-d", "--", "echo never", cwd=self.proj)
        queued_id = r.stdout.split("queued job ")[1].split()[0]
        time.sleep(1)
        ls = self.cli("ls").stdout
        self.assertIn("running", ls)
        self.assertIn("queued", ls)
        self.assertIn("removed", self.cli("cancel", queued_id).stdout)
        self.assertIn("stopping", self.cli("cancel", long_id).stdout)
        for _ in range(40):
            st = self.cli("status", long_id).stdout
            if "cancelled" in st:
                break
            time.sleep(0.25)
        self.assertIn("cancelled", st)

    def test_3_artifacts_and_env(self):
        r = self.cli("run", "-e", "GREETING=hi", "-a", "out/*.txt", "--",
                     "mkdir -p out && echo $GREETING > out/result.txt", cwd=self.proj)
        jid = r.stdout.split("queued job ")[1].split()[0]
        dest = self.tmp / "pulled"
        self.cli("pull", jid, "-o", str(dest))
        self.assertEqual((dest / "out" / "result.txt").read_text().strip(), "hi")

    def test_4_browser_submit_and_auth(self):
        base = f"http://127.0.0.1:{self.port}"
        req = urllib.request.Request(base + "/api/jobs", data=b'{"cmd":"echo x","project":"myproj"}',
                                     headers={"Content-Type": "application/json"}, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req)
        self.assertEqual(e.exception.code, 401)
        req.add_header("Authorization", f"Bearer {self.token}")
        jid = json.loads(urllib.request.urlopen(req).read())["id"]
        r = self.cli("logs", "-f", jid)
        self.assertIn("generated.cache", self.cli("run", "--no-upload", "--", "ls", cwd=self.proj).stdout)
        self.assertIn("x", r.stdout)
        self.assertIn(b"delegate", urllib.request.urlopen(base + "/").read())


FAKE_TS = """#!/bin/sh
cat <<'JSON'
{"BackendState": "Running",
 "Self": {"HostName": "bigbox", "DNSName": "localhost.", "TailscaleIPs": ["127.0.0.1", "fd7a::1"], "Online": true},
 "Peer": {"k1": {"HostName": "phone", "DNSName": "phone.tail.ts.net.", "TailscaleIPs": ["192.0.2.1"], "Online": true},
          "k2": {"HostName": "old", "DNSName": "old.tail.ts.net.", "TailscaleIPs": ["192.0.2.2"], "Online": false}}}
JSON
"""


class TailscaleE2E(unittest.TestCase):
    """Uses a fake `tailscale` binary that reports this machine's tailnet IP as 127.0.0.1."""

    def test_serve_tailscale_and_connect_auto(self):
        tmp = Path(tempfile.mkdtemp())
        fake = tmp / "tailscale"
        fake.write_text(FAKE_TS)
        fake.chmod(0o755)
        port = free_port()
        base = {**os.environ, "PYTHONPATH": str(ROOT), "DELEGATE_TAILSCALE": str(fake)}
        senv = {**base, "DELEGATE_HOME": str(tmp / "srv")}
        cenv = {**base, "DELEGATE_HOME": str(tmp / "cli")}
        srv = subprocess.Popen([sys.executable, "-m", "delegate", "serve", "--tailscale", "--no-bench", "--port", str(port)],
                               env=senv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        try:
            for _ in range(50):
                try:
                    urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1)
                    break
                except OSError:
                    time.sleep(0.1)
            token = (tmp / "srv" / "server" / "token").read_text().strip()

            def cli(*args):
                return subprocess.run([sys.executable, "-m", "delegate", *args], env=cenv,
                                      capture_output=True, text=True, timeout=30)

            r = cli("discover", "--port", str(port))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn(f"http://localhost:{port}", r.stdout)
            r = cli("connect", "auto", token, "--no-bench", "--port", str(port))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("found", r.stdout)
            r = cli("setup", "--role", "device", "--token", token, "--port", str(port))
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertIn("All set", r.stdout)
            r = cli("run", "--no-upload", "--", "echo over-tailnet")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("over-tailnet", r.stdout)
        finally:
            srv.terminate()
            out = srv.communicate(timeout=5)[0]
        self.assertIn(f"delegate connect {token}", out)
        self.assertIn("Tailscale interface only", out)


if __name__ == "__main__":
    unittest.main()
