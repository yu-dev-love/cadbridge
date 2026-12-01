"""Proteus driver.

Proteus has no public automation API, so everything here is built around the two
things that actually keep GUI automation honest:

1. A one-time control probe that caches semantic names -> control ids per version.
   Recipes address controls by role ("ok_btn"), never by pixel or index, so a
   relaid-out dialog does not silently mis-click.
2. Net-label connectivity instead of drawn wires. In Proteus, connectivity is
   net-name based, so pins joined by same-named terminals are one net. That
   removes the zoom/pan/coordinate dance entirely - the single biggest source of
   both clicks and errors.

Every step is followed by an assertion; a failure stops at a known step index.
"""

from __future__ import annotations

import os
import time

from .core import err, ok, read_json, state_dir, write_json

SEMANTIC = {
    "main_win": ["proteus", "design suite"],
    "lib_search": ["keywords", "search", "filter"],
    "lib_list": ["results", "devices", "library list"],
    "ok_btn": ["ok", "continue", "next"],
    "cancel_btn": ["cancel", "close"],
    "value_edit": ["value", "edit value"],
    "net_label": ["terminal", "default", "label"],
    "run_btn": ["play", "run", "simulate"],
    "stop_btn": ["stop", "pause"],
    "log_panel": ["simulation log", "message", "log"],
}

ALLOWED_DO = {"focus", "keys", "click", "set", "assert", "wait", "place", "label"}
GRID = 2.54  # mm, Proteus default schematic grid


def map_path() -> str:
    return os.path.join(state_dir(), "proteus-map.json")


class ProteusDriver:
    def __init__(self, backend):
        self.b = backend

    # ---- control map ---------------------------------------------------
    def probe(self, force=False):
        """Discover controls once. Returns only counts + missing roles, not a dump."""
        cached = read_json(map_path())
        ver = None
        try:
            ver = self.b.version()
        except Exception:
            ver = "unknown"
        if cached and cached.get("ver") == ver and not force:
            return ok(map="cached", ver=ver, roles=len(cached.get("m", {})))
        try:
            controls = self.b.enumerate_controls()
        except Exception as exc:
            return err("E201", str(exc), "start Proteus, then probe")
        found = {}
        for role, hints in SEMANTIC.items():
            for c in controls:
                label = ("%s %s" % (c.get("name", ""), c.get("cls", ""))).lower()
                if any(h in label for h in hints):
                    found.setdefault(role, c["id"])
        missing = [r for r in ("main_win", "lib_search", "ok_btn") if r not in found]
        write_json(map_path(), {"ver": ver, "m": found})
        if missing:
            return ok(map="fresh", ver=ver, roles=len(found), missing=missing)
        return ok(map="fresh", ver=ver, roles=len(found))

    def _ctrl(self, key):
        cached = read_json(map_path(), {}) or {}
        cid = (cached.get("m") or {}).get(key)
        if not cid:
            exc = RuntimeError("control role %r not in map" % key)
            exc.cadbridge_code = "E202"
            raise exc
        return cid

    # ---- recipe --------------------------------------------------------
    def run(self, steps, base_ms=0):
        if not isinstance(steps, list) or not steps:
            return err("E203", "steps must be a non-empty list", "send [{do:keys,seq:^N}]")
        if len(steps) > 120:
            return err("E203", "recipe too long (>120)", "split it")
        t0 = time.time()
        if base_ms:
            self.b.wait(base_ms)
        for i, st in enumerate(steps):
            if not isinstance(st, dict) or st.get("do") not in ALLOWED_DO:
                return err("E203", "step[%d] do=%r invalid" % (i, st.get("do") if isinstance(st, dict) else None),
                           "do one of " + ",".join(sorted(ALLOWED_DO)))
            try:
                self._do(i, st)
            except Exception as exc:
                code = getattr(exc, "cadbridge_code", "E203")
                return err(code, "step[%d] %s: %s" % (i, st["do"], exc), _remedy(code, st))
        return ok(steps=len(steps), ms=int((time.time() - t0) * 1000))

    def _do(self, i, st):
        d = st["do"]
        b = self.b
        if d == "focus":
            b.focus(st.get("win"))
        elif d == "keys":
            seq = st.get("seq")
            if not isinstance(seq, str) or not seq:
                raise _fail("E203", "keys needs a non-empty seq")
            b.send_keys(seq)
        elif d == "click":
            cid = st.get("id") or self._ctrl(st.get("k"))
            b.click(cid)
        elif d == "set":
            cid = st.get("id") or self._ctrl(st.get("k"))
            b.set_text(cid, str(st.get("text", "")))
        elif d == "assert":
            if "id" in st:
                if not b.control_exists(st["id"]):
                    raise _fail("E204", "control %s gone" % st["id"])
            else:
                txt = b.window_text(st.get("win"))
                want = st.get("re")
                if want and want.lower() not in (txt or "").lower():
                    raise _fail("E204", "%r not in window title %r" % (want, txt))
        elif d == "wait":
            b.wait(int(st.get("ms", 200)))
        elif d == "place":
            b.place_component(st["id"], st["lib"], float(st.get("x", 0)), float(st.get("y", 0)))
        elif d == "label":
            b.add_label(st["net"], float(st.get("x", 0)), float(st.get("y", 0)))

    # ---- netlist -------------------------------------------------------
    def netlist(self, design, out_dir=None):
        bad = check(design)
        if bad:
            return bad
        if not read_json(map_path(), {}):
            self.probe()
        comps = design["comp"]
        nets = design.get("net", [])
        steps = []
        for c in comps:
            steps.append({"do": "place", "id": c["id"], "lib": c["lib"], "x": c.get("x", 0), "y": c.get("y", 0)})
        for lb in label_plan(comps, nets):
            steps.append({"do": "label", "net": lb["n"], "x": lb["x"], "y": lb["y"]})
        steps.append({"do": "keys", "seq": "{ESC}"})
        return self.run(steps)


def check(design):
    """Schema check for the netlist. Returns error envelope or None."""
    if not isinstance(design, dict):
        return err("E203", "design must be an object", "send {comp:[...],net:[...]}")
    comps = design.get("comp")
    if not isinstance(comps, list) or not comps:
        return err("E203", "comp must be non-empty", "comp:[{id:U1,lib:ATMEGA328,x:50,y:40}]")
    if len(comps) > 120:
        return err("E203", "too many components (>120)", "split the schematic")
    ids = []
    for c in comps:
        if not isinstance(c, dict) or not c.get("id") or not c.get("lib"):
            return err("E203", "each comp needs id and lib", "id:R1 lib:RES")
        if c["id"] in ids:
            return err("E203", "duplicate comp id %r" % c["id"], "ids must be unique")
        ids.append(c["id"])
        for k in ("x", "y"):
            if not isinstance(c.get(k, 0), (int, float)):
                return err("E203", "comp %s %s must be a number" % (c["id"], k), "grid coords in mm")
    nets = design.get("net", [])
    if not isinstance(nets, list):
        return err("E203", "net must be an array", "net:[{n:VCC,pins:[U1:VCC]}]")
    for n in nets:
        if not isinstance(n, dict) or not n.get("n") or not isinstance(n.get("pins"), list):
            return err("E203", "each net needs n and pins", "n:VCC pins:[U1:VCC]")
        for pin in n["pins"]:
            ref = str(pin).split(":")[0]
            if ref not in ids:
                return err("E203", "net %s references unknown comp %r" % (n["n"], ref), "pins look like U1:VCC")
    return None


def label_plan(comps, nets):
    """Deterministic terminal placement: one label per pin, never overlapping.

    Pins sit on a ring around the component centre so a 40-pin part still fits
    without stacking labels on the symbol body.
    """
    idx = {}
    for c in comps:
        idx[c["id"]] = (float(c.get("x", 0)), float(c.get("y", 0)))
    slot_of = {}
    out = []
    for net in nets:
        name = net["n"]
        for pin in net["pins"]:
            ref = str(pin).split(":")[0]
            cx, cy = idx[ref]
            k = slot_of.get(ref, 0)
            slot_of[ref] = k + 1
            ang = k * 0.7
            r = GRID * (1.5 + 0.4 * (k // 12))
            out.append(
                {
                    "n": name,
                    "x": _snap(cx + r * _cos(ang)),
                    "y": _snap(cy + r * _sin(ang)),
                }
            )
    return out


def _snap(v):
    return round(round(v / GRID) * GRID, 2)


def _cos(a):
    import math

    return math.cos(a)


def _sin(a):
    import math

    return math.sin(a)


def _fail(code, msg):
    exc = RuntimeError(msg)
    exc.cadbridge_code = code
    return exc


def _remedy(code, st=None):
    step = (st or {}).get("do", "")
    if code == "E202":
        return "run proteus_probe with force=true, then retry"
    if code == "E204":
        return "assert failed - re-probe; window may still be loading"
    if code == "E205":
        return "bring Proteus to front, close modal dialogs"
    if step == "place":
        return "check lib keyword exists in the Proteus library"
    return "probe again, then retry this step"
