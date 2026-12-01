"""Windows backends: SolidWorks via COM (pywin32), Proteus via UIA (pywinauto).

Nothing is imported at module load, so the package installs and tests cleanly on
Linux/macOS. Every SolidWorks call goes through a signature variant table: when a
SW release shifts an argument list, the first variant raising a COM error is
skipped and the winner is cached in ~/.cadbridge/sw-sig.json. That is what keeps
one adapter working across SW 2019-2026 instead of one build per version.
"""

from __future__ import annotations

import os

from .core import fail, read_json, write_json, state_dir

PLANE_NAME = {"front": "Front Plane", "top": "Top Plane", "right": "Right Plane",
              "back": "Back Plane", "bottom": "Bottom Plane", "left": "Left Plane"}
END_BLIND, END_THROUGH = 0, 1
SW_DOC_PART, SW_DOC_ASSEMBLY, SW_DOC_DRAWING = 1, 2, 3


def _sig_path():
    return os.path.join(state_dir(), "sw-sig.json")


class SolidComApi:
    """Implements the API surface used by solidworks.SwRunner."""

    def __init__(self):
        self.sw = None
        self.sig = read_json(_sig_path(), {}) or {}
        self._tpl = {}

    # ---- connection ----------------------------------------------------
    def connect(self):
        if self.sw is not None:
            return self.sw
        try:
            import win32com.client as win32
            import pythoncom
        except ImportError as exc:
            raise fail("E102", "pywin32 not installed: %s" % exc)

        pythoncom.CoInitialize()
        try:
            self.sw = win32.GetActiveObject("SldWorks.Application")
        except Exception:
            try:
                self.sw = win32.Dispatch("SldWorks.Application")
            except Exception as exc:
                raise fail("E102", "cannot start SolidWorks: %s" % str(exc)[:120])
        try:
            self.sw.Visible = True
        except Exception:
            pass
        return self.sw

    def version(self):
        self.connect()
        try:
            return "SW%s" % self.sw.RevisionNumber()
        except Exception:
            return "SW?"

    def _template(self, kind):
        if kind in self._tpl:
            return self._tpl[kind]
        env = {"part": "CADBRIDGE_TPL_PART", "assembly": "CADBRIDGE_TPL_ASM", "drawing": "CADBRIDGE_TPL_DRW"}
        p = os.environ.get(env.get(kind, ""), "")
        if not p:
            try:
                pref = {"part": "swDefaultTemplatePart", "assembly": "swDefaultTemplateAssembly",
                        "drawing": "swDefaultTemplateDrawing"}[kind]
                p = self.sw.GetUserPreferenceStringValue(getattr(self.sw, pref, 0)) or ""
            except Exception:
                p = ""
        self._tpl[kind] = p
        return p

    def new_doc(self, kind):
        self.connect()
        tpl = self._template(kind)
        code = {"part": SW_DOC_PART, "assembly": SW_DOC_ASSEMBLY, "drawing": SW_DOC_DRAWING}[kind]
        doc = None
        if tpl:
            try:
                doc = self.sw.NewDocument(tpl, 0, 0, 0)
            except Exception:
                doc = None
        if doc is None:
            doc = self.sw.NewDocument("", 0, 0, 0)  # let SW pick its default
        if doc is None:
            raise RuntimeError("NewDocument returned None (template: %r)" % tpl)
        return doc

    def open_doc(self, path):
        self.connect()
        if not os.path.exists(path):
            return None
        doc, e1, e2 = self.sw.OpenDoc6(path, SW_DOC_PART, 1, "", 0, 0)
        return doc

    def active_doc(self):
        self.connect()
        return self.sw.IActiveDoc2

    def close(self, doc, save=False):
        self.sw.CloseDoc(doc.GetTitle())
        return True

    def rebuild(self, doc):
        try:
            doc.EditRebuild3()
        except Exception:
            doc.EditRebuild()

    def feature_count(self, doc):
        try:
            return int(doc.FeatureManager.GetFeatureCount(True))
        except Exception:
            return -1

    # ---- sketch --------------------------------------------------------
    def select_plane(self, doc, plane):
        name = PLANE_NAME.get(plane, plane)
        for cand in (name, plane, plane.title() + " Plane"):
            if doc.Extension.SelectByID2(cand, "PLANE", 0, 0, 0, False, 0, None, 0):
                return True
        raise RuntimeError("cannot select plane %r" % name)

    def sketch_begin(self, doc, plane, on_face=None):
        doc.ClearSelection2(True)
        if on_face:
            self.select_face_by_normal(doc, [0, 0, 1])  # build-up direction is +Z
        else:
            self.select_plane(doc, plane)
        doc.SketchManager.InsertSketch(True)
        return True

    def sketch_end(self, doc):
        doc.SketchManager.InsertSketch(True)
        return True

    def sketch_prim(self, doc, prim):
        sk = doc.SketchManager
        t = prim["t"]
        if t == "rect":
            cx, cy = prim.get("cx", 0.0), prim.get("cy", 0.0)
            sk.CreateCenterRectangle(cx, cy, 0, cx + prim["w"] / 2.0, cy + prim["h"] / 2.0, 0)
        elif t == "circle":
            sk.CreateCircle(prim.get("cx", 0.0), prim.get("cy", 0.0), 0, prim["dia"] / 2.0)
        elif t == "poly":
            for i in range(len(prim["pts"])):
                a = prim["pts"][i]
                b = prim["pts"][(i + 1) % len(prim["pts"])]
                sk.CreateLine(a[0], a[1], 0, b[0], b[1], 0)
        elif t == "line":
            sk.CreateLine(prim["x1"], prim["y1"], 0, prim["x2"], prim["y2"], 0)
        elif t == "slot":
            L, d = prim["len"], prim["dia"]
            sk.CreateLine(-L / 2.0 + d / 2.0, d / 2.0, 0, L / 2.0 - d / 2.0, d / 2.0, 0)
            sk.CreateLine(-L / 2.0 + d / 2.0, -d / 2.0, 0, L / 2.0 - d / 2.0, -d / 2.0, 0)
            sk.CreateArc(-L / 2.0 + d / 2.0, 0, 0, 0, d / 2.0, 0, -1)
            sk.CreateArc(L / 2.0 - d / 2.0, 0, 0, 0, d / 2.0, 0, 1)
        else:
            raise RuntimeError("unsupported sketch primitive %r" % t)
        return True

    # ---- features ------------------------------------------------------
    def extrude(self, doc, depth, direction=1, cut=False, through=False):
        """Build an extrusion. Depth 0 with through=True means through-all."""
        args = self._extrude_args(doc, depth, direction, cut, through)
        fm = doc.FeatureManager
        name = "FeatureCut4" if cut else "FeatureExtrusion3"
        variants = self.sig.get(name) or ([name] if not cut else [name])
        last = None
        for variant in variants:
            fn = getattr(fm, variant, None)
            if fn is None:
                continue
            for argv in (args, args[:-1], args[:-2]):
                try:
                    feat = fn(*argv)
                except Exception as exc:
                    last = exc
                    continue
                if feat is not None:
                    self.sig[name] = variant
                    write_json(_sig_path(), self.sig)
                    return True
        if last:
            raise RuntimeError("extrude failed: %s" % str(last)[:160])
        return False

    def _extrude_args(self, doc, depth, direction, cut, through):
        t1 = END_THROUGH if (through or depth <= 0) else END_BLIND
        d1 = 0.0 if t1 == END_THROUGH else depth
        base = [False, False, direction, t1, END_BLIND, d1, 0.0, through, False, False, False, 0.0, 0.0,
                False, False, False, False, True]
        if cut:
            return base + [True, False, True, None]   # + NormalCut, UseFeat, UseAuto, Scope
        return base + [False, True, True, None]       # + Merge, UseFeat, UseAuto, Scope

    def select_edges(self, doc, sel):
        """Select eligible edges by geometry; returns how many were selected."""
        doc.ClearSelection2(True)
        edges = self.describe_edges(doc)
        from .solidworks import match_edges

        idx = match_edges(edges, sel)
        picked = 0
        for i in idx:
            e = edges[i]
            if doc.Extension.SelectByID2(e["id"], "EDGE", *e["p1"], False, 0, None, 1):
                picked += 1
        return picked

    def describe_edges(self, doc):
        """Compact geometric description of every edge on the first solid body."""
        out = []
        try:
            body = doc.IBody2 if hasattr(doc, "IBody2") else None
            part = doc
            bodies = part.GetBodies2(0, True) or []
            if not bodies:
                return out
            body = bodies[0]
            edges = body.GetEdges() or []
        except Exception:
            return out
        for i, e in enumerate(edges):
            try:
                v1, v2 = e.GetStartVertex(), e.GetEndVertex()
                p1 = list(v1.GetPoint() )[:3]
                p2 = list(v2.GetPoint())[:3]
                r = None
                try:
                    if e.GetCurve().IsCircle():
                        r = float(e.GetCurve().GetRadius())
                except Exception:
                    pass
                out.append({"id": e.GetID() if hasattr(e, "GetID") else None, "p1": p1, "p2": p2, "r": r})
            except Exception:
                continue
        return out

    def select_face_by_normal(self, doc, normal):
        part = doc
        try:
            bodies = part.GetBodies2(0, True) or []
            for body in bodies:
                for face in body.GetFaces() or []:
                    surf = face.GetSurface()
                    if not surf.IsPlane():
                        continue
                    prm = list(surf.PlaneParams)
                    n = prm[0:3]
                    if abs(n[0] * normal[0] + n[1] * normal[1] + n[2] * normal[2]) > 0.98:
                        if doc.Extension.SelectByID2(face.GetID(), "FACE", 0, 0, 0, False, 0, None, 0):
                            return True
        except Exception:
            return False
        return False

    def fillet(self, doc, r):
        fm = doc.FeatureManager
        variants = self.sig.get("FeatureFillet3") or ["FeatureFillet3"]
        for variant in variants:
            fn = getattr(fm, variant, None)
            if fn is None:
                continue
            for argv in ([True, r, 0, False, False, False, False], [r, True, False], [r]):
                try:
                    feat = fn(*argv)
                except Exception:
                    continue
                if feat is not None:
                    self.sig["FeatureFillet3"] = variant
                    write_json(_sig_path(), self.sig)
                    return True
        return False

    def chamfer(self, doc, d):
        fm = doc.FeatureManager
        for argv in ([False, False, d, 0, 0, False, False, False], [d, 0, False]):
            fn = getattr(fm, "FeatureChamfer4", None) or getattr(fm, "FeatureChamfer", None)
            if fn is None:
                return False
            try:
                if fn(*argv) is not None:
                    return True
            except Exception:
                continue
        return False

    def pattern(self, doc, n, pitch):
        fm = doc.FeatureManager
        try:
            seed = doc.SelectionManager.GetSelectedObject6(1, -1) if doc.SelectionManager else None
            axis = doc.Extension.SelectByID2("", "EDGE", 0, 0, 0, True, 1, None, 0)
            feat = fm.FeatureLinearPattern4(int(n), float(pitch[0] or pitch[1] or pitch[2]), 1, 0.0,
                                            False, False, "NULL", "NULL", True, False)
            return feat is not None
        except Exception:
            return False

    # ---- output --------------------------------------------------------
    def save(self, doc, path, fmt):
        ext = os.path.splitext(path)[1]
        try:
            doc.Extension.SaveAs3(path, 0, 1, None, None, 0, 0)
            if os.path.exists(path):
                return True
        except Exception:
            pass
        try:
            doc.Extension.SaveAs(path, 0, 1, None, 0, 0)
            return os.path.exists(path)
        except Exception:
            return False

    def mass(self, doc):
        vol, mass = 0.0, 0.0
        try:
            mp = doc.Extension.CreateMassProperty()
            vol = float(mp.Volume)
            mass = float(mp.Mass)
        except Exception:
            pass
        bb = [0.0, 0.0, 0.0]
        try:
            bodies = doc.GetBodies2(0, True) or []
            box = list(bodies[0].GetBodyBox())
            bb = [round(box[3] - box[0], 3), round(box[4] - box[1], 3), round(box[5] - box[2], 3)]
        except Exception:
            pass
        return {"v": vol, "m": mass, "bb": bb}


class ProteusUiaApi:
    """UIA backend for proteus.ProteusDriver."""

    def __init__(self):
        self.app = None
        self.win = None

    def _ensure(self):
        if self.win is not None:
            return self.win
        from pywinauto import Desktop

        d = Desktop(backend="uia")
        for w in d.windows():
            try:
                if "proteus" in (w.window_text() or "").lower():
                    self.win = w
                    break
            except Exception:
                continue
        if self.win is None:
            raise RuntimeError("no Proteus window found")
        return self.win

    def version(self):
        return (self._ensure().window_text() or "proteus").strip()[:40]

    def focus(self, title=None):
        w = self._ensure()
        try:
            w.set_focus()
        except Exception:
            w.maximize()
            w.set_focus()
        return True

    def window_text(self, title=None):
        try:
            return self._ensure().window_text() or ""
        except Exception:
            return ""

    def send_keys(self, seq):
        from pywinauto.keyboard import send_keys

        send_keys(seq, with_spaces=True, pause=0.02)
        return True

    def enumerate_controls(self):
        w = self._ensure()
        out = []
        try:
            kids = w.descendants()
        except Exception:
            kids = []
        for c in kids:
            try:
                out.append({"id": str(c.control_id()), "name": c.window_text() or "", "cls": c.element_info.control_type or ""})
            except Exception:
                continue
        return out

    def _ctl(self, cid):
        w = self._ensure()
        for c in w.descendants():
            try:
                if str(c.control_id()) == str(cid):
                    return c
            except Exception:
                continue
        raise RuntimeError("control %s not found" % cid)

    def control_exists(self, cid):
        try:
            self._ctl(cid)
            return True
        except Exception:
            return False

    def click(self, cid):
        self._ctl(cid).click_input()
        return True

    def set_text(self, cid, text):
        c = self._ctl(cid)
        c.set_focus()
        c.type_keys("^a{%s}" % "BACKSPACE" * 8 + text, with_spaces=True)
        return True

    def wait(self, ms):
        import time

        time.sleep(max(0, ms) / 1000.0)
        return True

    def place_component(self, cid, lib, x, y):
        # ensure the object selector is open, then click the canvas at grid coords
        self.send_keys("^s" if False else "{F3}")
        self.wait(300)
        self.send_keys(lib + "{ENTER}")
        self.wait(400)
        self.win.click_input(coords=(int(x * 10), int(y * 10)))
        return True

    def add_label(self, net, x, y):
        self.send_keys("{F4}")
        self.wait(250)
        self.send_keys(net + "{ENTER}")
        self.wait(200)
        self.win.click_input(coords=(int(x * 10), int(y * 10)))
        return True
