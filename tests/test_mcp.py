"""MCP server end to end: a real `delegate serve` + `delegate mcp` spoken to over stdio like Claude does."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests"))
from test_e2e import free_port  # noqa: E402


class MCPClient:
    def __init__(self, env, cwd):
        self.p = subprocess.Popen([sys.executable, "-m", "delegate", "mcp"], env=env, cwd=cwd, text=True,
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        self.n = 0

    def call(self, method, params=None):
        self.n += 1
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "id": self.n, "method": method, "params": params or {}}) + "\n")
        self.p.stdin.flush()
        resp = json.loads(self.p.stdout.readline())
        assert resp["id"] == self.n, resp
        return resp

    def notify(self, method):
        self.p.stdin.write(json.dumps({"jsonrpc": "2.0", "method": method}) + "\n")
        self.p.stdin.flush()

    def tool(self, name, **args):
        r = self.call("tools/call", {"name": name, "arguments": args})["result"]
        return r["content"][0]["text"], r["isError"]

    def close(self):
        self.p.stdin.close()
        self.p.wait(5)


class MCPTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        port = free_port()
        base = {**os.environ, "PYTHONPATH": str(ROOT)}
        cls.srv = subprocess.Popen([sys.executable, "-m", "delegate", "serve", "--host", "127.0.0.1",
                                    "--port", str(port), "--no-bench"], env={**base, "DELEGATE_HOME": str(cls.tmp / "srv")},
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(50):
            try:
                urllib.request.urlopen(f"http://127.0.0.1:{port}/api/health", timeout=1)
                break
            except OSError:
                time.sleep(0.1)
        token = (cls.tmp / "srv" / "server" / "token").read_text().strip()
        cls.env = {**base, "DELEGATE_HOME": str(cls.tmp / "cli")}
        subprocess.run([sys.executable, "-m", "delegate", "connect", f"http://127.0.0.1:{port}", token,
                        "--name", "laptop", "--no-bench"], env=cls.env, check=True, capture_output=True)
        cls.proj = cls.tmp / "proj"
        cls.proj.mkdir()
        (cls.proj / "data.txt").write_text("hello from the laptop\n")

    @classmethod
    def tearDownClass(cls):
        cls.srv.terminate()
        cls.srv.wait(5)

    def test_handshake_and_tools(self):
        c = MCPClient(self.env, self.proj)
        try:
            init = c.call("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                         "clientInfo": {"name": "test", "version": "1"}})["result"]
            self.assertEqual(init["serverInfo"]["name"], "delegate")
            self.assertIn("tools", init["capabilities"])
            c.notify("notifications/initialized")
            names = [t["name"] for t in c.call("tools/list")["result"]["tools"]]
            self.assertIn("delegate_run", names)

            # runs in the synced workspace on the server, returns output + exit code
            text, err = c.tool("delegate_run", command="cat data.txt && echo made > out.txt && exit 3",
                               artifacts=["out.txt"])
            self.assertFalse(err, text)
            self.assertIn("failed (exit code 3)", text)
            self.assertIn("hello from the laptop", text)
            jid = text.split()[1].rstrip(":")

            text, _ = c.tool("delegate_jobs")
            self.assertIn(jid, text)
            text, _ = c.tool("delegate_status", id=jid, tail_lines=5)
            self.assertIn("exit code 3", text)
            dest = self.tmp / "pulled"
            text, err = c.tool("delegate_pull", id=jid, dest=str(dest))
            self.assertFalse(err, text)
            self.assertEqual((dest / "out.txt").read_text().strip(), "made")

            # no-wait + cancel
            text, _ = c.tool("delegate_run", command="sleep 30", wait=False)
            jid2 = text.split()[2]
            text, _ = c.tool("delegate_cancel", id=jid2)
            self.assertIn("cancelled", text)
            text, _ = c.tool("delegate_machines")
            self.assertIn("★", text)

            text, err = c.tool("delegate_status", id="nope")
            self.assertTrue(err)
            self.assertEqual(c.call("bogus/method").get("error", {}).get("code"), -32601)
        finally:
            c.close()

    def test_not_set_up_is_a_tool_error_not_a_crash(self):
        c = MCPClient({**self.env, "DELEGATE_HOME": str(self.tmp / "empty")}, self.proj)
        try:
            c.call("initialize", {"protocolVersion": "2025-06-18"})
            text, err = c.tool("delegate_jobs")
            self.assertTrue(err)
            self.assertIn("delegate connect", text)
        finally:
            c.close()


if __name__ == "__main__":
    unittest.main()
