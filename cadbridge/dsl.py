"""Job schema: validation, normalisation and a deterministic feature plan.

The model sends one compact job; this module turns it into an ordered, geometric
plan with no CAD round trips. Everything here is pure, so it is cheap to test and
impossible to make the UI hang.
"""

from __future__ import annotations

import re

from .core import digest, err

PLANES = {"front", "top", "right", "back", "bottom", "left"}
EXPORT_FMT = {
    "step": ".step",
    "stp": ".step",
    "iges": ".igs",
    "igs": ".igs",
    "stl": ".stl",
    "3mf": ".3mf",
    "dxf": ".dxf",
    "pdf": ".pdf",
    "png": ".png",
    "sldprt": ".SLDPRT",
    "sldasm": ".SLDASM",
}
SKETCH_PRIM = {"rect", "circle", "slot", "poly", "line"}
SOLIDS = {"extrude", "cut", "hole", "fillet", "chamfer", "pattern"}
MAX_OPS = 60


def _num(op, key, lo=None, hi=None, required=True, path=""):
    if key not in op:
        if required:
            return "%s.%s missing" % (path, key)
        return None
    val = op[key]
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return "%s.%s must be a number" % (path, key)
    if lo is not None and val < lo:
        return "%s.%s below %s" % (path, key, lo)
    if hi is not None and val > hi:
        return "%s.%s above %s" % (path, key, hi)
    return None


def _validate_prim(op, path):
    t = op["t"]
    if t == "rect":
        for k in ("w", "h"):
            bad = _num(op, k, 0.01, 1e5, path=path)
            if bad:
                return bad
        if "cx" in op or "cy" in op:
            bad = _num(op, "cx", path=path) or _num(op, "cy", path=path)
            if bad:
                return bad
    elif t == "circle":
        bad = _num(op, "dia", 0.01, 1e5, path=path) or _num(op, "cx", path=path, required=False) or _num(
            op, "cy", path=path, required=False
        )
        if bad:
            return bad
    elif t == "slot":
        bad = _num(op, "len", 0.01, 1e5, path=path) or _num(op, "dia", 0.01, 1e5, path=path)
        if bad:
            return bad
    elif t == "poly":
        pts = op.get("pts")
        if not isinstance(pts, list) or len(pts) < 3:
            return "%s.pts needs >=3 [x,y]" % path
        for p in pts:
            if not (isinstance(p, (list, tuple)) and len(p) == 2 and all(isinstance(v, (int, float)) for v in p)):
                return "%s.pts entries must be [x,y]" % path
    elif t == "line":
        for k in ("x1", "y1", "x2", "y2"):
            bad = _num(op, k, path=path)
            if bad:
                return bad
    return None


def _validate_sel(sel, path):
    if not isinstance(sel, dict):
        return "%s.sel must be an object" % path
    if "dir" in sel and sel["dir"] not in ("x", "y", "z", "any"):
        return "%s.sel.dir must be x|y|z|any" % path
    for k in ("len_min", "len_max", "r", "area_min"):
        if k in sel:
            bad = _num(sel, k, 0, 1e6, required=False, path=path + ".sel")
            if bad:
                return bad
            if isinstance(sel[k], bool):
                return "%s.sel.%s must be a number" % (path, k)
    return None


def normalize(job):
    """Return (normalized_job, None) or (None, error_envelope)."""
    if not isinstance(job, dict):
        return None, err("E101", "job must be a JSON object", "send {name,ops,export}")
    name = job.get("name")
    if not isinstance(name, str) or not re.match(r"^[\w .-]{1,64}$", name or ""):
        return None, err("E101", "name must be 1-64 chars of letters/digits/_-. ", "e.g. \"flange_01\"")

    units = job.get("units", "mm")
    if units not in ("mm", "cm", "in"):
        return None, err("E101", "units must be mm|cm|in", "use mm")
    scale = {"mm": 1.0, "cm": 10.0, "in": 25.4}[units]

    ops = job.get("ops")
    if not isinstance(ops, list) or not ops:
        return None, err("E101", "ops must be a non-empty array", "ops:[{\"t\":\"rect\",...}]")
    if len(ops) > MAX_OPS:
        return None, err("E101", "too many ops (max %d)" % MAX_OPS, "split into two jobs")

    norm = {"name": name, "units": "mm", "scale": scale, "template": job.get("template", "part"), "ops": []}
    if norm["template"] not in ("part", "assembly", "drawing"):
        return None, err("E101", "template must be part|assembly|drawing", "template:\"part\"")

    plane = job.get("plane", "front")
    if plane not in PLANES:
        return None, err("E101", "plane must be %s" % "|".join(sorted(PLANES)), "plane:\"front\"")

    for i, op in enumerate(ops):
        if not isinstance(op, dict) or "t" not in op:
            return None, err("E101", "ops[%d] needs t" % i, "each op is {\"t\":type,...}")
        t = op["t"]
        if t not in SKETCH_PRIM and t not in SOLIDS:
            return None, err("E101", "ops[%d].t=%r unknown" % (i, t), "use " + ",".join(sorted(SKETCH_PRIM | SOLIDS)))
        path = "ops[%d]" % i
        if t in SKETCH_PRIM:
            bad = _validate_prim(op, path)
            if bad:
                return None, err("E101", bad, "check sketch dims in mm")
        elif t == "extrude" or t == "cut":
            bad = _num(op, "d", 0.01, 1e5, path=path)
            if bad:
                return None, err("E101", bad, "d is depth in mm")
            # making a solid requires geometry on the sketch stack
            if not any(o["t"] in SKETCH_PRIM for o in norm["ops"]):
                return None, err("E101", "%s.%s has no sketch yet" % (path, t), "put rect/circle before extrude")
        elif t == "hole":
            bad = _num(op, "dia", 0.01, 1e5, path=path)
            if bad:
                return None, err("E101", bad, "dia in mm")
            for k in ("x", "y"):
                bad = _num(op, k, required=False, path=path)
                if bad:
                    return None, err("E101", bad, "hole centre x,y")
            for k in ("dx", "dy"):
                bad = _num(op, k, required=False, path=path)
                if bad:
                    return None, err("E101", bad, "pattern pitch in mm")
            for k in ("nx", "ny"):
                if k in op:
                    bad = _num(op, k, 1, 50, path=path)
                    if bad:
                        return None, err("E101", bad, "nx/ny 1..50")
        elif t == "fillet" or t == "chamfer":
            bad = _num(op, "r", 0.01, 1e4, path=path)
            if bad:
                return None, err("E101", bad, "r in mm")
            bad = _validate_sel(op.get("sel", {"dir": "z"}), path)
            if bad:
                return None, err("E101", bad, "sel:{dir:\"z\",len_min:0}")
        elif t == "pattern":
            bad = _num(op, "n", 1, 100, path=path)
            if bad:
                return None, err("E101", bad, "n 1..100")
            for k in ("dx", "dy", "dz"):
                bad = _num(op, k, required=False, path=path)
                if bad:
                    return None, err("E101", bad, "pitch in mm")

        clean = {k: v for k, v in op.items()}
        for k in ("w", "h", "d", "dia", "r", "x", "y", "cx", "cy", "dx", "dy", "dz", "len"):
            val = clean.get(k)
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                clean[k] = round(float(val) * scale, 4)
        if clean.get("sel"):
            clean["sel"] = dict(clean["sel"])
            for k in ("len_min", "len_max"):
                if isinstance(clean["sel"].get(k), (int, float)):
                    clean["sel"][k] = round(float(clean["sel"][k]) * scale, 4)
        norm["ops"].append(clean)
    norm["plane"] = plane

    ex = job.get("export", [])
    if isinstance(ex, str):
        ex = [ex]
    if not isinstance(ex, list):
        return None, err("E101", "export must be a string or array", "export:[\"step\",\"stl\"]")
    fmts = []
    for f in ex:
        key = str(f).lower().lstrip(".")
        if key not in EXPORT_FMT:
            return None, err("E101", "export fmt %r unsupported" % f, "use " + ",".join(sorted(EXPORT_FMT)))
        if key not in fmts:
            fmts.append(key)
    norm["export"] = fmts
    out = job.get("out")
    if out is not None and not isinstance(out, str):
        return None, err("E101", "out must be a path string", "out:\"C:/cad/out\"")
    norm["out"] = out or ""
    if job.get("bbox") is not None:
        bb = job["bbox"]
        if not (isinstance(bb, list) and len(bb) == 3 and all(isinstance(v, (int, float)) for v in bb)):
            return None, err("E101", "bbox must be [x,y,z] in units", "omit it if unsure")
        norm["bbox"] = [round(float(v) * scale, 3) for v in bb]
    norm["id"] = digest(norm)
    return norm, None


def build_plan(norm):
    """Collapse the op stream into the shortest sequence of API-level steps."""
    steps = []
    pending = []
    plane = norm["plane"]

    def flush():
        if pending:
            steps.append({"s": "sketch", "plane": plane, "prims": list(pending), "mode": "add"})
            pending.clear()

    for op in norm["ops"]:
        t = op["t"]
        if t in SKETCH_PRIM:
            pending.append(op)
            continue
        if t == "extrude":
            flush()
            steps.append({"s": "extrude", "d": op["d"], "dir": 1, "both": False})
        elif t == "cut":
            flush()
            steps.append({"s": "extrude", "d": op["d"], "dir": -1, "both": False, "cut": True})
        elif t == "hole":
            flush()
            circles = _hole_circles(op)
            steps.append({"s": "sketch", "plane": "top", "prims": circles, "mode": "add", "on_face": "top"})
            steps.append({"s": "cut_through", "d": 0})
        elif t == "fillet":
            flush()
            steps.append({"s": "fillet", "r": op["r"], "sel": op.get("sel", {"dir": "z"})})
        elif t == "chamfer":
            flush()
            steps.append({"s": "chamfer", "r": op["r"], "sel": op.get("sel", {"dir": "z"})})
        elif t == "pattern":
            steps.append(
                {
                    "s": "pattern",
                    "n": op.get("n", 2),
                    "pitch": [op.get("dx", 0), op.get("dy", 0), op.get("dz", 0)],
                }
            )
    flush()
    if steps and steps[0]["s"] == "sketch":
        steps[0]["mode"] = "first"
    return steps


def _hole_circles(op):
    nx = int(op.get("nx", 1))
    ny = int(op.get("ny", 1))
    dx = op.get("dx", 0)
    dy = op.get("dy", 0)
    x0 = op.get("x", 0)
    y0 = op.get("y", 0)
    out = []
    for i in range(nx):
        for j in range(ny):
            out.append({"t": "circle", "cx": round(x0 + i * dx, 4), "cy": round(y0 + j * dy, 4), "dia": op["dia"]})
    return out


def export_paths(norm, out_dir):
    """Resolve one path per requested format. Deterministic, no collision."""
    import os

    base = out_dir or os.path.join(os.getcwd(), "cadbridge-out")
    out = []
    for fmt in norm["export"]:
        ext = EXPORT_FMT[fmt]
        if fmt in ("stl", "3mf"):
            fn = "%s%s" % (norm["name"], ext)
        else:
            fn = "%s%s" % (norm["name"], ext)
        out.append((fmt, os.path.join(base, fn)))
    return out
