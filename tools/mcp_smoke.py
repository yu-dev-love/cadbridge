"""Stdio smoke test: speaks real MCP framing to the server, then prints a token bill.

    python tools/mcp_smoke.py

Asserts the handshake, the tool list, one SolidWorks job and one Proteus recipe,
and reports exactly how many characters (approx tokens = chars/2.5 for mixed CJK)
a full build turn costs the model.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from cadbridge.dsl import normalize


def rpc(proc, payload):
    proc.stdin.write(json.dumps(payload) + "\n")
    proc.stdin.flush()
    line = proc.stdout.readline()
    if not line:
        raise SystemExit("server closed the pipe")
    return json.loads(line)


def main():
    env = dict(os.environ, CADBRIDGE_FAKE="1", PYTHONPATH=ROOT)
    out = tempfile.mkdtemp(prefix="cadbridge-smoke-")
    proc = subprocess.Popen([sys.executable, "-m", "cadbridge.mcp_server"], stdin=subprocess.PIPE,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env)
    chars = 0
    try:
        init = rpc(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert init["result"]["serverInfo"]["name"] == "cadbridge", init
        chars += len(json.dumps(init))

        listed = rpc(proc, {"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in listed["result"]["tools"]]
        assert len(names) == 9, names
        chars += len(json.dumps(listed))

        job = {
            "name": "smoke_plate", "units": "mm", "out": out, "export": ["step", "stl"],
            "ops": [
                {"t": "rect", "w": 60, "h": 40},
                {"t": "extrude", "d": 8},
                {"t": "hole", "x": 10, "y": 10, "dia": 6, "nx": 2, "ny": 2, "dx": 40, "dy": 20},
                {"t": "fillet", "r": 2, "sel": {"dir": "z", "len_min": 30}},
            ],
            "bbox": [60, 40, 8],
        }
        call = {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                "params": {"name": "cad_sw_job", "arguments": {"job": job, "force": True}}}
        resp = rpc(proc, call)
        body = json.loads(resp["result"]["content"][0]["text"])
        assert body["ok"] == 1, body
        assert os.path.exists(body["files"]["step"])
        chars += len(json.dumps(call)) + len(json.dumps(resp))

        recipe = {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                  "params": {"name": "proteus_recipe", "arguments": {"steps": [{"do": "focus"}, {"do": "assert", "re": "proteus"}]}}}
        resp = rpc(proc, recipe)
        body = json.loads(resp["result"]["content"][0]["text"])
        assert body["ok"] == 1, body
        chars += len(json.dumps(recipe)) + len(json.dumps(resp))

        norm, bad = normalize(job)
        assert not bad, bad
        print("handshake ok | tools=%d | sw job=%s | proteus steps=%d" % (len(names), norm["id"], body["steps"]))
        print("turn cost: %d chars (~%d tokens at 2.5 chars/token)" % (chars, int(chars / 2.5)))
    finally:
        proc.stdin.close()
        proc.wait(timeout=10)


if __name__ == "__main__":
    main()
