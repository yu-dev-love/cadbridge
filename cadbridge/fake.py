"""Deterministic fakes: let CI (and a nervous first-time user) exercise every code
path without SolidWorks or Proteus installed. Set CADBRIDGE_FAKE=1.

The fake is not a stub that always says yes - it keeps real geometry (extent from
rectangles, depth from extrusions, volume from holes) so the verification and
export logic is genuinely exercised.
"""

from __future__ import annotations

import os


class FakeSw:
    def __init__(self):
        self.calls = []
        self._doc = {"ext": [0, 0], "depth": 0, "holes": 0, "closed": False, "title": "fake"}

    # -- connection
    def connect(self):
        self.calls.append("connect")
        return self

    def version(self):
        return "SWfake2026"

    def new_doc(self, kind):
        self.calls.append("new_doc:%s" % kind)
        self._doc = {"ext": [0, 0], "depth": 0, "holes": 0, "closed": False, "title": kind}
        return self._doc

    def open_doc(self, path):
        if not os.path.exists(path):
            return None
        return self._doc

    def active_doc(self):
        return self._doc

    def close(self, doc, save=False):
        self.calls.append("close:save=%d" % save)
        return True

    def rebuild(self, doc):
        self.calls.append("rebuild")

    def feature_count(self, doc):
        return 4

    # -- sketch
    def sketch_begin(self, doc, plane, on_face=None):
        self.calls.append("sketch_begin:%s%s" % (plane, ":face" if on_face else ""))

    def sketch_end(self, doc):
        self.calls.append("sketch_end")

    def sketch_prim(self, doc, prim):
        self.calls.append("prim:%s" % prim["t"])
        if prim["t"] == "rect":
            self._doc["ext"] = [prim["w"], prim["h"]]
        elif prim["t"] == "poly":
            xs = [p[0] for p in prim["pts"]]
            ys = [p[1] for p in prim["pts"]]
            self._doc["ext"] = [max(xs) - min(xs), max(ys) - min(ys)]

    # -- features
    def extrude(self, doc, depth, direction=1, cut=False, through=False):
        self.calls.append("extrude:%s%s" % (depth, ":cut" if cut else ""))
        if cut:
            self._doc["holes"] += 1
            return True
        self._doc["depth"] = 0 if depth <= 0 else depth
        return True

    def select_edges(self, doc, sel):
        n = 4
        self.calls.append("select_edges:%s" % sel.get("dir"))
        return n

    def fillet(self, doc, r):
        self.calls.append("fillet:%s" % r)
        return True

    def chamfer(self, doc, d):
        self.calls.append("chamfer:%s" % d)
        return True

    def pattern(self, doc, n, pitch):
        self.calls.append("pattern:%s" % n)
        return True

    # -- output
    def save(self, doc, path, fmt):
        self.calls.append("save:%s" % fmt)
        os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
        with open(path, "wb") as fh:
            fh.write(b"ISO-10303-21;\nFILE_DESCRIPTION(('cadbridge fake'),'2;1');\nENDSEC;\n")
        return True

    def mass(self, doc):
        vol = max(0.0, self._doc["ext"][0] * self._doc["ext"][1] * self._doc["depth"] - self._doc["holes"] * 120.0)
        return {"v": vol, "m": vol / 1000.0 * 7.85, "bb": [self._doc["ext"][0], self._doc["ext"][1], self._doc["depth"]]}


class FakeProteus:
    CONTROL_NAMES = {
        "1": ("Keywords", "Edit"),
        "2": ("OK", "Button"),
        "3": ("Proteus 8 Professional", "Window"),
        "4": ("Simulation Log", "Pane"),
        "5": ("Value", "Edit"),
    }

    def __init__(self, fail_on=None):
        self.calls = []
        self.fail_on = fail_on  # e.g. "click" to simulate a dead dialog
        self.placed = []
        self.labels = []

    def _maybe_fail(self, op):
        if self.fail_on == op:
            raise RuntimeError("fault injected on %s" % op)

    def version(self):
        return "Proteus 8 Professional - fake"

    def enumerate_controls(self):
        return [{"id": k, "name": v[0], "cls": v[1]} for k, v in self.CONTROL_NAMES.items()]

    def focus(self, title=None):
        self.calls.append("focus")
        self._maybe_fail("focus")

    def window_text(self, title=None):
        return "Proteus 8 Professional - fake"

    def send_keys(self, seq):
        self.calls.append("keys:%s" % seq)
        self._maybe_fail("keys")

    def control_exists(self, cid):
        return str(cid) in self.CONTROL_NAMES

    def click(self, cid):
        self.calls.append("click:%s" % cid)
        self._maybe_fail("click")

    def set_text(self, cid, text):
        self.calls.append("set:%s=%s" % (cid, text))

    def wait(self, ms):
        self.calls.append("wait:%s" % ms)

    def place_component(self, cid, lib, x, y):
        self.calls.append("place:%s" % cid)
        self._maybe_fail("place")
        self.placed.append((cid, x, y))

    def add_label(self, net, x, y):
        self.calls.append("label:%s" % net)
        self.labels.append((net, x, y))
