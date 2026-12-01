"""MCP stdio server. Zero third-party runtime deps, so it starts on any Python 3.9+.

Design rules that keep token cost low:
  * 9 tools only, one-line descriptions.
  * one call = one whole job (batch by default, never per-feature chat).
  * every result passes through core.pack(), hard-capped at CADBRIDGE_BUDGET chars.
  * no screenshots, no logs, no echo of the input job.
"""

from __future__ import annotations

import json
import os
import sys

from .core import DEFAULT_BUDGET, err, ok, pack, state_dir
from .dsl import normalize

PROTO = "2024-11-05"
BUDGET = int(os.environ.get("CADBRIDGE_BUDGET", DEFAULT_BUDGET))


def _sw():
    from .solidworks import SwRunner

    if os.environ.get("CADBRIDGE_FAKE") == "1":
        from .fake import FakeSw

        return SwRunner(FakeSw())
    from .backend_win import SolidComApi

    return SwRunner(SolidComApi())


def _pt():
    from .proteus import ProteusDriver

    if os.environ.get("CADBRIDGE_FAKE") == "1":
        from .fake import FakeProteus
        from .proteus import ProteusDriver

        return ProteusDriver(FakeProteus())
    from .backend_win import ProteusUiaApi

    return ProteusDriver(ProteusUiaApi())


# ---- handlers ----------------------------------------------------------
def h_sw_job(a):
    norm, bad = normalize(a.get("job"))
    if bad:
        return bad
    return _sw().run(norm, force=bool(a.get("force")))


def h_sw_export(a):
    path, fmts = a.get("path"), a.get("formats")
    if not isinstance(path, str) or not path:
        return err("E103", "path required", "path:\"C:/cad/x.SLDPRT\"")
    if not isinstance(fmts, list) or not fmts:
        return err("E101", "formats must be an array", "formats:[\"step\",\"stl\"]")
    return _sw().export_existing(path, [str(f).lower() for f in fmts], a.get("out"), bool(a.get("force")))


def h_sw_query(a):
    return _sw().query(a.get("path"))


def h_sw_selftest(a):
    return _sw().selftest()


def h_pt_probe(a):
    return _pt().probe(bool(a.get("force")))


def h_pt_recipe(a):
    return _pt().run(a.get("steps"), int(a.get("settle_ms", 0)))


def h_pt_netlist(a):
    return _pt().netlist(a.get("design") or {}, a.get("out"))


def h_pt_sim(a):
    sec = a.get("sec", 5)
    steps = [
        {"do": "focus"},
        {"do": "keys", "seq": "{F12}"},
        {"do": "wait", "ms": int(max(1, float(sec)) * 1000)},
        {"do": "assert", "re": "proteus"},
        {"do": "keys", "seq": "{F12}"},
    ]
    return _pt().run(steps)


def h_env(a):
    info = {"ok": 1, "py": sys.version.split()[0], "home": state_dir(), "budget": BUDGET}
    files = sorted(os.listdir(state_dir()))
    info["cache"] = files[:6]
    try:
        info["sw"] = _sw().api.version()
    except Exception:
        info["sw"] = None
    try:
        info["pt"] = _pt().b.version()
    except Exception:
        info["pt"] = None
    return info


TOOLS = [
    {
        "name": "cad_sw_job",
        "description": "Build a SolidWorks part/assembly from one job JSON and export it. Whole model in one call.",
        "inputSchema": {
            "type": "object",
            "required": ["job"],
            "properties": {
                "job": {
                    "type": "object",
                    "required": ["name", "ops"],
                    "properties": {
                        "name": {"type": "string", "description": "file stem"},
                        "units": {"type": "string", "enum": ["mm", "cm", "in"], "default": "mm"},
                        "template": {"type": "string", "enum": ["part", "assembly", "drawing"], "default": "part"},
                        "plane": {"type": "string", "default": "front"},
                        "ops": {"type": "array", "items": {"type": "object"}, "description": "rect|circle|slot|poly|line|extrude|cut|hole|fillet|chamfer|pattern"},
                        "export": {"type": "array", "items": {"type": "string"}, "description": "step|stl|iges|dxf|pdf|png|sldprt"},
                        "out": {"type": "string", "description": "output dir"},
                        "bbox": {"type": "array", "items": {"type": "number"}, "description": "optional [x,y,z] check in units"},
                    },
                },
                "force": {"type": "boolean", "default": False, "description": "overwrite existing exports"},
            },
        },
    },
    {
        "name": "cad_sw_export",
        "description": "Export an existing .SLDPRT/.SLDASM to step/iges/stl/dxf/pdf.",
        "inputSchema": {
            "type": "object",
            "required": ["path", "formats"],
            "properties": {
                "path": {"type": "string"},
                "formats": {"type": "array", "items": {"type": "string"}},
                "out": {"type": "string"},
                "force": {"type": "boolean"},
            },
        },
    },
    {
        "name": "cad_sw_query",
        "description": "Read volume, mass, bbox and feature count from an open or on-disk model.",
        "inputSchema": {"type": "object", "properties": {"path": {"type": "string"}}},
    },
    {
        "name": "cad_sw_selftest",
        "description": "Run the canonical plate+4 holes+fillet job and export STEP. Proves the COM map on this machine.",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "proteus_probe",
        "description": "Discover and cache Proteus controls by role, once per version.",
        "inputSchema": {"type": "object", "properties": {"force": {"type": "boolean"}}},
    },
    {
        "name": "proteus_recipe",
        "description": "Run a declarative step recipe (focus/keys/click/set/assert/wait/place/label) with fail-fast assertions.",
        "inputSchema": {
            "type": "object",
            "required": ["steps"],
            "properties": {
                "steps": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "properties": {
                            "do": {"type": "string", "enum": ["focus", "keys", "click", "set", "assert", "wait", "place", "label"]},
                            "k": {"type": "string", "description": "semantic control role"},
                            "id": {"type": "string", "description": "raw control id"},
                            "seq": {"type": "string"},
                            "text": {"type": "string"},
                            "re": {"type": "string"},
                            "ms": {"type": "number"},
                        },
                        "required": ["do"],
                    },
                },
                "settle_ms": {"type": "number"},
            },
        },
    },
    {
        "name": "proteus_netlist",
        "description": "Place components and join nets by net-name terminals (no wire drawing).",
        "inputSchema": {
            "type": "object",
            "required": ["design"],
            "properties": {
                "design": {
                    "type": "object",
                    "properties": {
                        "comp": {"type": "array", "items": {"type": "object"}, "description": "[{id,lib,x,y}]"},
                        "net": {"type": "array", "items": {"type": "object"}, "description": "[{n,pins:[\"U1:VCC\"]}]"},
                    },
                }
            },
        },
    },
    {
        "name": "proteus_sim",
        "description": "Run the active Proteus simulation for N seconds, then stop it.",
        "inputSchema": {"type": "object", "properties": {"sec": {"type": "number", "default": 5}}},
    },
    {
        "name": "cad_env",
        "description": "Report Python, SolidWorks/Proteus reachability, cache files and token budget.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]

HANDLERS = {
    "cad_sw_job": h_sw_job,
    "cad_sw_export": h_sw_export,
    "cad_sw_query": h_sw_query,
    "cad_sw_selftest": h_sw_selftest,
    "proteus_probe": h_pt_probe,
    "proteus_recipe": h_pt_recipe,
    "proteus_netlist": h_pt_netlist,
    "proteus_sim": h_pt_sim,
    "cad_env": h_env,
}


def call_tool(name, args):
    fn = HANDLERS.get(name)
    if fn is None:
        return err("E301", "unknown tool %r" % name, "call tools/list")
    try:
        res = fn(args or {})
    except Exception as exc:
        return err("E100", str(exc)[:200], "cad_env for reachability")
    return pack(res, int((args or {}).get("budget") or BUDGET))


def handle(msg):
    mid = msg.get("id")
    method = msg.get("method")
    if method == "initialize":
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "protocolVersion": PROTO,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "cadbridge", "version": "1.0.0"},
        }}
    if method in ("notifications/initialized", "notifications/cancelled"):
        return None
    if method == "ping":
        return {"jsonrpc": "2.0", "id": mid, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": mid, "result": {"tools": TOOLS}}
    if method == "tools/call":
        p = msg.get("params") or {}
        result = call_tool(p.get("name"), p.get("arguments"))
        text = json.dumps(result, ensure_ascii=False)
        return {"jsonrpc": "2.0", "id": mid, "result": {
            "content": [{"type": "text", "text": text}],
            "isError": bool(result.get("ok") == 0),
        }}
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": -32601, "message": "unknown method %r" % method}}


def main():
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": None,
                                         "error": {"code": -32700, "message": "parse error"}}) + "\n")
            sys.stdout.flush()
            continue
        out = handle(msg)
        if out is not None:
            sys.stdout.write(json.dumps(out, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
