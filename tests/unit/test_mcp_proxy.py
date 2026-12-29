"""Unit tests for tools/mcp_proxy.mjs.

Runs offline via Node ESM import; skips cleanly only when `node` is not on PATH.
"""

import json
import os
import pathlib
import shutil
import subprocess
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

REPO_ROOT = pathlib.Path(__file__).resolve().parents[2]
PROXY_PATH = REPO_ROOT / "tools" / "mcp_proxy.mjs"
NODE_BIN = shutil.which("node")


def _run_node(script: str, env: dict | None = None, timeout: int = 15):
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    proxy_url = PROXY_PATH.as_uri()
    full_script = f"import * as proxy from {json.dumps(proxy_url)};\n{script}\n"
    proc = subprocess.run(
        [NODE_BIN, "--input-type=module", "-e", full_script],
        capture_output=True,
        text=True,
        env=merged_env,
        timeout=timeout,
    )
    if proc.returncode != 0:
        raise AssertionError(
            f"node exited with {proc.returncode}\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}"
        )
    return json.loads(proc.stdout.strip())


def _start_server(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, server.server_address[1]


@unittest.skipUnless(NODE_BIN, "node is not on PATH")
class TestMcpProxyHelpers(unittest.TestCase):
    def test_parse_steam_library_vdf(self):
        vdf = r'''
"libraryfolders"
{
    "0"
    {
        "path"      "C:\\Program Files (x86)\\Steam"
        "label"     ""
    }
    "1"
    {
        "path"      "E:\\SteamLibrary"
    }
    "2"
    {
        "path"      "e:\\SteamLibrary\\"
    }
    "3"
    {
        "path"      "D:\\Games\\Steam"
    }
}
'''
        result = _run_node(
            f"const out = proxy.parseSteamLibraryVdf({json.dumps(vdf)});\n"
            "console.log(JSON.stringify({\n"
            "  parsed: out,\n"
            "  empty: proxy.parseSteamLibraryVdf(''),\n"
            "  nonStr: proxy.parseSteamLibraryVdf(null),\n"
            "}));"
        )
        self.assertEqual(
            result["parsed"],
            [
                r"C:\Program Files (x86)\Steam",
                r"E:\SteamLibrary",
                r"D:\Games\Steam",
            ],
        )
        self.assertEqual(result["empty"], [])
        self.assertEqual(result["nonStr"], [])

    def test_compare_versions_desc(self):
        result = _run_node(
            "const versions = ['4.2', '5.2', '5.10', '4.11', '5.2.1'];\n"
            "versions.sort(proxy.compareVersionsDesc);\n"
            "console.log(JSON.stringify({\n"
            "  sorted: versions,\n"
            "  cmp_510_52: proxy.compareVersionsDesc('5.10', '5.2'),\n"
            "  cmp_52_42: proxy.compareVersionsDesc('5.2', '4.2'),\n"
            "  cmp_eq: proxy.compareVersionsDesc('5.2', '5.2'),\n"
            "}));"
        )
        self.assertEqual(result["sorted"], ["5.10", "5.2.1", "5.2", "4.11", "4.2"])
        self.assertLess(result["cmp_510_52"], 0)
        self.assertLess(result["cmp_52_42"], 0)
        self.assertEqual(result["cmp_eq"], 0)

    def test_request_timeout_for_message(self):
        env_clean = {k: v for k, v in os.environ.items() if k != "BLENDER_COPILOT_MCP_TIMEOUT_MS"}
        script = (
            "console.log(JSON.stringify({\n"
            "  render_image: proxy.requestTimeoutForMessage({method:'tools/call',params:{name:'render_image'}}),\n"
            "  render_animation: proxy.requestTimeoutForMessage({method:'tools/call',params:{name:'render_animation'}}),\n"
            "  bake_material: proxy.requestTimeoutForMessage({method:'tools/call',params:{name:'bake_material'}}),\n"
            "  inspect_scene: proxy.requestTimeoutForMessage({method:'tools/call',params:{name:'inspect_scene'}}),\n"
            "  ping: proxy.requestTimeoutForMessage({method:'ping'}),\n"
            "}));"
        )
        proxy_url = PROXY_PATH.as_uri()
        proc = subprocess.run(
            [NODE_BIN, "--input-type=module", "-e", f"import * as proxy from {json.dumps(proxy_url)};\n{script}"],
            capture_output=True,
            text=True,
            env=env_clean,
            timeout=15,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)
        defaults = json.loads(proc.stdout.strip())
        self.assertGreaterEqual(defaults["render_image"], 615000)
        self.assertGreaterEqual(defaults["render_animation"], 615000)
        self.assertGreaterEqual(defaults["bake_material"], 615000)
        self.assertEqual(defaults["inspect_scene"], 120000)
        self.assertEqual(defaults["ping"], 120000)

        low_override = _run_node(script, env={"BLENDER_COPILOT_MCP_TIMEOUT_MS": "45000"})
        self.assertEqual(low_override["inspect_scene"], 45000)
        self.assertGreaterEqual(low_override["render_image"], 615000)
        self.assertGreaterEqual(low_override["bake_material"], 615000)

        high_override = _run_node(script, env={"BLENDER_COPILOT_MCP_TIMEOUT_MS": "900000"})
        self.assertEqual(high_override["inspect_scene"], 900000)
        self.assertEqual(high_override["render_image"], 900000)

    def test_get_blender_config_roots(self):
        result = _run_node(
            "console.log(JSON.stringify({\n"
            "  win: proxy.getBlenderConfigRoots('win32', { APPDATA: 'C:\\\\Users\\\\A\\\\AppData\\\\Roaming' }, 'C:\\\\Users\\\\A'),\n"
            "  mac: proxy.getBlenderConfigRoots('darwin', {}, '/Users/a'),\n"
            "  linuxDefault: proxy.getBlenderConfigRoots('linux', {}, '/home/a'),\n"
            "  linuxXdg: proxy.getBlenderConfigRoots('linux', { XDG_CONFIG_HOME: '/custom/cfg' }, '/home/a'),\n"
            "}));"
        )
        self.assertEqual(result["win"], [r"C:\Users\A\AppData\Roaming\Blender Foundation\Blender"])
        self.assertEqual(result["mac"], ["/Users/a/Library/Application Support/Blender"])
        self.assertEqual(result["linuxDefault"], ["/home/a/.config/blender"])
        self.assertEqual(result["linuxXdg"], ["/custom/cfg/blender"])


@unittest.skipUnless(NODE_BIN, "node is not on PATH")
class TestMcpProxyLiveProbe(unittest.TestCase):
    def setUp(self):
        self._servers = []

    def tearDown(self):
        for srv in self._servers:
            srv.shutdown()
            srv.server_close()

    def _make_server(self, handler_cls):
        srv, port = _start_server(handler_cls)
        self._servers.append(srv)
        return port

    def test_probe_and_fallback_selection(self):
        valid_token = "good-secret-token"
        seen_pings = []

        class GoodHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                body = json.loads(self.rfile.read(length).decode("utf-8"))
                auth = self.headers.get("Authorization", "")
                if auth != f"Bearer {valid_token}":
                    self.send_response(401)
                    self.send_header("Content-Type", "application/json")
                    payload = b'{"error":"unauthorized"}'
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                    return
                seen_pings.append(body)
                payload = json.dumps({"jsonrpc": "2.0", "id": body.get("id"), "result": {}}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        class NonJsonHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                payload = b"<html>not json</html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        class ServerErrorHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                payload = b'{"error":"boom"}'
                self.send_response(500)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        class RpcErrorHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def do_POST(self):
                length = int(self.headers.get("Content-Length", "0"))
                self.rfile.read(length)
                payload = b'{"jsonrpc":"2.0","id":"__proxy_ping__","error":{"code":-32601,"message":"no ping"}}'
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        good_port = self._make_server(GoodHandler)
        nonjson_port = self._make_server(NonJsonHandler)
        err500_port = self._make_server(ServerErrorHandler)
        rpcerr_port = self._make_server(RpcErrorHandler)

        good = {"url": f"http://127.0.0.1:{good_port}/mcp", "token": valid_token, "source": "good"}
        bad_tok = {"url": f"http://127.0.0.1:{good_port}/mcp", "token": "wrong", "source": "bad-token"}
        non_json = {"url": f"http://127.0.0.1:{nonjson_port}/mcp", "token": valid_token, "source": "non-json"}
        err_500 = {"url": f"http://127.0.0.1:{err500_port}/mcp", "token": valid_token, "source": "http-500"}
        rpc_err = {"url": f"http://127.0.0.1:{rpcerr_port}/mcp", "token": valid_token, "source": "rpc-error"}

        result = _run_node(
            f"const good = {json.dumps(good)};\n"
            f"const badTok = {json.dumps(bad_tok)};\n"
            f"const nonJson = {json.dumps(non_json)};\n"
            f"const err500 = {json.dumps(err_500)};\n"
            f"const rpcErr = {json.dumps(rpc_err)};\n"
            "const picked = await proxy.findLiveBridge([badTok, nonJson, err500, rpcErr, good], 1500);\n"
            "const none = await proxy.findLiveBridge([badTok, nonJson, err500, rpcErr], 1500);\n"
            "console.log(JSON.stringify({\n"
            "  goodOk: await proxy.probeLiveBridge(good, 1500),\n"
            "  badTokOk: await proxy.probeLiveBridge(badTok, 1500),\n"
            "  nonJsonOk: await proxy.probeLiveBridge(nonJson, 1500),\n"
            "  err500Ok: await proxy.probeLiveBridge(err500, 1500),\n"
            "  rpcErrOk: await proxy.probeLiveBridge(rpcErr, 1500),\n"
            "  pickedSource: picked ? picked.source : null,\n"
            "  nonePicked: none,\n"
            "}));"
        )

        self.assertTrue(result["goodOk"])
        self.assertFalse(result["badTokOk"])
        self.assertFalse(result["nonJsonOk"])
        self.assertFalse(result["err500Ok"])
        self.assertFalse(result["rpcErrOk"])
        self.assertEqual(result["pickedSource"], "good")
        self.assertIsNone(result["nonePicked"])
        self.assertTrue(any(p.get("method") == "ping" and p.get("id") == "__proxy_ping__" for p in seen_pings))


if __name__ == "__main__":
    unittest.main()
