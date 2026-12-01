"""SolidWorks executor.

The executor never talks to COM directly: it drives an injected API object (see
backend_win.SolidComApi for the real one, tests.FakeSw for the fake). That keeps
the whole feature plan testable off-Windows and keeps the model away from COM
details, which is where token spend and flakiness come from.
"""

from __future__ import annotations

import os
import time

from .core import err, ok
from .dsl import build_plan, export_paths

TOL = 1.0  # mm, allowed bbox deviation during verification


def match_edges(edges, sel):
    """Pick edges from a compact geometric description.

    edges: [{"p1":[x,y,z], "p2":[x,y,z], "r":radius or None}]
    sel:   {"dir":"z|y|x|any", "len_min":.., "len_max":.., "r":..}
    Returns the indices to select. Pure, deterministic, unit-testable.
    """
    keep = []
    want_dir = sel.get("dir", "z")
    for i, e in enumerate(edges):
        p1, p2 = e["p1"], e["p2"]
        d = [p2[0] - p1[0], p2[1] - p1[1], p2[2] - p1[2]]
        length = (d[0] ** 2 + d[1] ** 2 + d[2] ** 2) ** 0.5
        if "len_min" in sel and length < sel["len_min"]:
            continue
        if "len_max" in sel and length > sel["len_max"]:
            continue
        if "r" in sel and e.get("r") is not None and abs(e["r"] - sel["r"]) > 1e-6:
            continue
        if want_dir != "any":
            axis = {"x": 0, "y": 1, "z": 2}[want_dir]
            other = [abs(d[k]) for k in range(3) if k != axis]
            # the edge must be parallel-ish to the requested axis
            if max(other) > 0.2 * max(length, 1e-9) or abs(d[axis]) < 1e-9:
                continue
        keep.append(i)
    return keep


class SwRunner:
    def __init__(self, api, budget_files=True):
        self.api = api
        self.budget_files = budget_files
        self._reused = False

    # ---- job ------------------------------------------------------------
    def run(self, norm, force=False):
        t0 = time.time()
        steps = build_plan(norm)
        doc = None
        built = 0
        try:
            self.api.connect()
            doc = self.api.new_doc(norm["template"])
            for st in steps:
                self._step(doc, st, norm)
                built += 1
            self.api.rebuild(doc)
            mass = self.api.mass(doc)
            bbox = mass.get("bb") or [0, 0, 0]
            bad = self._verify(norm, mass, bbox)
            if bad:
                self.api.close(doc, save=False)
                return err("E107", bad, "relax bbox or fix dims")
            files = self._export(doc, norm, force)
            self.api.close(doc, save=True)
        except Exception as exc:  # COM raises bare pywin32 errors
            try:
                if doc is not None:
                    self.api.close(doc, save=False)
            except Exception:
                pass
            code = getattr(exc, "cadbridge_code", None) or ("E102" if built == 0 else "E104")
            return err(code, "%s | step %d/%d" % (exc, built + 1, len(steps)), _remedy(code))
        res = ok(
            id=norm["id"],
            steps=len(steps),
            v=round(float(mass.get("v", 0)), 3),
            m=round(float(mass.get("m", 0)), 3),
            bb=[round(float(x), 2) for x in bbox],
            files={k: v for k, v in files.items()},
            reuse=1 if self._reused else None,
            ms=int((time.time() - t0) * 1000),
        )
        return res

    def _step(self, doc, st, norm):
        s = st["s"]
        api = self.api
        if s == "sketch":
            api.sketch_begin(doc, st["plane"], st.get("on_face"))
            for prim in st["prims"]:
                api.sketch_prim(doc, prim)
            api.sketch_end(doc)
        elif s == "extrude":
            ok_flag = api.extrude(doc, st["d"], st.get("dir", 1), bool(st.get("cut")), through=False)
            if not ok_flag:
                raise _fail("E104", "extrude rejected by SolidWorks")
        elif s == "cut_through":
            if not api.extrude(doc, 0, -1, True, through=True):
                raise _fail("E104", "through-cut rejected")
        elif s == "fillet":
            n = api.select_edges(doc, st["sel"])
            if n == 0:
                raise _fail("E105", "no edges match %s" % st["sel"])
            if not api.fillet(doc, st["r"]):
                raise _fail("E104", "fillet r=%s failed" % st["r"])
        elif s == "chamfer":
            n = api.select_edges(doc, st["sel"])
            if n == 0:
                raise _fail("E105", "no edges match %s" % st["sel"])
            if not api.chamfer(doc, st["r"]):
                raise _fail("E104", "chamfer failed")
        elif s == "pattern":
            if not api.pattern(doc, st["n"], st["pitch"]):
                raise _fail("E104", "pattern failed")
        elif s == "sketch_close":
            api.sketch_end(doc)

    def _verify(self, norm, mass, bbox):
        vol = float(mass.get("v", 0))
        if vol <= 0:
            return "volume is 0, the model did not close"
        target = norm.get("bbox")
        if target:
            for i in range(3):
                if abs(float(bbox[i]) - float(target[i])) > TOL:
                    return "bbox[%d]=%.2f expected %.2f" % (i, bbox[i], target[i])
        return None

    def _export(self, doc, norm, force):
        files = {}
        if not norm["export"]:
            return files
        for fmt, path in export_paths(norm, norm.get("out")):
            if os.path.exists(path) and not force and os.path.getsize(path) > 0:
                files[fmt] = path
                self._reused = True
                continue
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
            if not self.api.save(doc, path, fmt):
                raise _fail("E106", "save %s failed" % fmt)
            if not os.path.exists(path) or os.path.getsize(path) == 0:
                raise _fail("E106", "%s not written (%s)" % (fmt, path))
            files[fmt] = path
        return files

    # ---- standalone calls ----------------------------------------------
    def export_existing(self, path, formats, out_dir=None, force=False):
        doc = None
        try:
            self.api.connect()
            doc = self.api.open_doc(path)
            if doc is None:
                return err("E103", "cannot open %s" % path, "check the path exists")
            base = os.path.splitext(os.path.basename(path))[0]
            files = {}
            for fmt, ext in [("step", ".step"), ("stl", ".stl"), ("iges", ".igs"), ("pdf", ".pdf"), ("dxf", ".dxf")]:
                if fmt not in formats:
                    continue
                tgt = os.path.join(out_dir or os.path.dirname(os.path.abspath(path)), base + ext)
                if os.path.exists(tgt) and not force:
                    files[fmt] = tgt
                    continue
                if not self.api.save(doc, tgt, fmt):
                    return err("E106", "export %s failed" % fmt, "check the model has a body")
                files[fmt] = tgt
            mass = self.api.mass(doc)
            self.api.close(doc, save=False)
            return ok(files=files, v=round(float(mass.get("v", 0)), 3), bb=mass.get("bb"))
        except Exception as exc:
            return err("E106", str(exc), _remedy("E106"))

    def query(self, path=None):
        try:
            self.api.connect()
            doc = self.api.open_doc(path) if path else self.api.active_doc()
            if doc is None:
                return err("E103", "no model open", "pass path or open a model")
            mass = self.api.mass(doc)
            return ok(
                v=round(float(mass.get("v", 0)), 3),
                m=round(float(mass.get("m", 0)), 3),
                bb=[round(float(x), 2) for x in (mass.get("bb") or [0, 0, 0])],
                feats=self.api.feature_count(doc),
                ver=self.api.version(),
            )
        except Exception as exc:
            return err("E102", str(exc), "is SolidWorks installed and running?")

    def selftest(self):
        """Canonical thin plate + 4 holes + fillet. One call proves the API map."""
        job = {
            "name": "cadbridge_selftest",
            "units": "mm",
            "ops": [
                {"t": "rect", "w": 60, "h": 40},
                {"t": "extrude", "d": 8},
                {"t": "hole", "x": 10, "y": 10, "dia": 6, "nx": 2, "ny": 2, "dx": 40, "dy": 20},
                {"t": "fillet", "r": 2, "sel": {"dir": "z", "len_min": 30}},
            ],
            "export": ["step"],
            "out": os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "selftest-out"),
            "bbox": [60, 40, 8],
        }
        from .dsl import normalize

        norm, bad = normalize(job)
        if bad:
            return bad
        return self.run(norm, force=True)


def _fail(code, msg):
    exc = RuntimeError(msg)
    exc.cadbridge_code = code
    return exc


def _remedy(code):
    return {
        "E102": "install/start SolidWorks, or run cad_sw_selftest",
        "E103": "verify template path and part name",
        "E104": "check feature params, run selftest to refresh API map",
        "E105": "loosen sel (dir/len_min) or add sel:{\"dir\":\"any\"}",
        "E106": "check the output dir is writable and not open in Excel/Explorer",
        "E107": "fix dims or drop bbox check",
    }.get(code, "run cad_sw_selftest")
