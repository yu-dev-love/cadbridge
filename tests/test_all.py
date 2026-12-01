"""Acceptance suite. Runs on Linux with no CAD software: every code path is driven
through the fakes, and the token budget is asserted, not assumed.

    python -m pytest tests -q      (or: python tests/test_all.py)
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cadbridge.core import DEFAULT_BUDGET, pack
from cadbridge.dsl import build_plan, normalize
from cadbridge.fake import FakeProteus, FakeSw
from cadbridge.proteus import ProteusDriver, check, label_plan
from cadbridge.solidworks import SwRunner, match_edges

JOB = {
    "name": "plate",
    "units": "mm",
    "ops": [
        {"t": "rect", "w": 60, "h": 40},
        {"t": "extrude", "d": 8},
        {"t": "hole", "x": 10, "y": 10, "dia": 6, "nx": 2, "ny": 2, "dx": 40, "dy": 20},
        {"t": "fillet", "r": 2, "sel": {"dir": "z", "len_min": 30}},
    ],
    "export": ["step", "stl"],
    "bbox": [60, 40, 8],
}


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="cadbridge-")
        os.environ["CADBRIDGE_HOME"] = os.path.join(self.dir, "state")

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)


class TestSchema(Tmp):
    def test_bad_type_is_actionable(self):
        norm, bad = normalize({"name": "x", "ops": [{"t": "cone", "r": 1}]})
        self.assertIsNone(norm)
        self.assertEqual(bad["e"], "E101")
        self.assertIn("extrude", bad["fix"])

    def test_missing_name(self):
        norm, bad = normalize({"ops": [{"t": "rect", "w": 1, "h": 1}]})
        self.assertEqual(bad["e"], "E101")

    def test_extrude_needs_sketch(self):
        norm, bad = normalize({"name": "x", "ops": [{"t": "extrude", "d": 5}]})
        self.assertEqual(bad["e"], "E101")
        self.assertIn("rect", bad["fix"])

    def test_inch_units_scale_to_mm(self):
        norm, bad = normalize({"name": "x", "units": "in", "ops": [{"t": "rect", "w": 2, "h": 1}, {"t": "extrude", "d": 0.5}]})
        self.assertIsNone(bad)
        self.assertAlmostEqual(norm["ops"][0]["w"], 50.8, places=3)
        self.assertAlmostEqual(norm["ops"][1]["d"], 12.7, places=3)

    def test_digest_is_stable_and_parameter_sensitive(self):
        a, _ = normalize(JOB)
        b, _ = normalize(json.loads(json.dumps(JOB)))
        c, _ = normalize(json.loads(json.dumps(JOB).replace('"h": 40', '"h": 41')))
        self.assertEqual(a["id"], b["id"])
        self.assertNotEqual(a["id"], c["id"])

    def test_export_whitelist(self):
        norm, bad = normalize({"name": "x", "ops": [{"t": "rect", "w": 1, "h": 1}], "export": ["dwg"]})
        self.assertEqual(bad["e"], "E101")
        self.assertIn("dxf", bad["fix"])


class TestPlan(Tmp):
    def test_order_and_pattern_expansion(self):
        norm, bad = normalize(JOB)
        self.assertIsNone(bad)
        plan = build_plan(norm)
        self.assertEqual([s["s"] for s in plan], ["sketch", "extrude", "sketch", "cut_through", "fillet"])
        holes = plan[2]["prims"]
        self.assertEqual(len(holes), 4)
        self.assertEqual(plan[2]["plane"], "top")
        self.assertEqual(holes[3]["cx"], 50.0)
        self.assertEqual(holes[0]["dia"], 6.0)

    def test_first_sketch_flag(self):
        norm, _ = normalize(JOB)
        self.assertEqual(build_plan(norm)[0]["mode"], "first")

    def test_edge_filter_by_direction_and_length(self):
        edges = [
            {"p1": [0, 0, 0], "p2": [60, 0, 0], "r": None},   # X 60mm
            {"p1": [0, 0, 0], "p2": [0, 40, 0], "r": None},   # Y 40mm
            {"p1": [0, 0, 0], "p2": [0, 0, 8], "r": None},    # Z 8mm
            {"p1": [0, 0, 0], "p2": [5, 5, 0], "r": None},    # skew
        ]
        self.assertEqual(match_edges(edges, {"dir": "z"}), [2])
        self.assertEqual(match_edges(edges, {"dir": "z", "len_min": 30}), [])
        self.assertEqual(sorted(match_edges(edges, {"dir": "any", "len_min": 40})), [0, 1])


class TestSolidWorks(Tmp):
    def test_full_job_builds_and_exports(self):
        api = FakeSw()
        runner = SwRunner(api)
        norm, _ = normalize(dict(JOB, out=self.dir))
        res = runner.run(norm)
        self.assertEqual(res["ok"], 1, res)
        self.assertEqual(res["steps"], 5)
        self.assertAlmostEqual(res["bb"][0], 60.0)
        self.assertGreater(res["v"], 0)
        for fmt in ("step", "stl"):
            self.assertTrue(os.path.exists(res["files"][fmt]))
        self.assertIn("close:save=1", api.calls)

    def test_reuse_skips_rewrite(self):
        api = FakeSw()
        runner = SwRunner(api)
        norm, _ = normalize(dict(JOB, out=self.dir))
        first = runner.run(norm, force=True)
        self.assertNotIn("reuse", first)
        second = SwRunner(api).run(norm)
        self.assertEqual(second.get("reuse"), 1)

    def test_bbox_mismatch_is_e107(self):
        norm, _ = normalize(dict(JOB, out=self.dir, bbox=[60, 40, 12]))
        res = SwRunner(FakeSw()).run(norm)
        self.assertEqual(res["ok"], 0)
        self.assertEqual(res["e"], "E107")
        self.assertIn("bbox", res["d"])

    def test_dead_com_is_e102_and_has_fix(self):
        class Dead(FakeSw):
            def connect(self):
                raise RuntimeError("Dispatch failed")

        res = SwRunner(Dead()).selftest()
        self.assertEqual(res["e"], "E102")
        self.assertTrue(res["fix"])


class TestProteus(Tmp):
    def setUp(self):
        super().setUp()
        self.b = FakeProteus()
        self.d = ProteusDriver(self.b)

    def test_probe_then_cached(self):
        first = self.d.probe(force=True)
        self.assertEqual(first["map"], "fresh")
        self.assertGreaterEqual(first["roles"], 3)
        self.assertNotIn("missing", first)
        second = self.d.probe()
        self.assertEqual(second["map"], "cached")

    def test_role_resolution_drives_click(self):
        self.d.probe(force=True)
        res = self.d.run([{"do": "click", "k": "ok_btn"}])
        self.assertEqual(res["ok"], 1, res)
        self.assertIn("click:2", self.b.calls)

    def test_missing_role_is_e202(self):
        res = self.d.run([{"do": "click", "k": "ok_btn"}])  # never probed
        self.assertEqual(res["e"], "E202")
        self.assertIn("probe", res["fix"])

    def test_assert_failure_stops_with_index(self):
        self.d.probe(force=True)
        res = self.d.run([{"do": "wait", "ms": 1}, {"do": "assert", "re": "Logisim"}])
        self.assertEqual(res["e"], "E204")
        self.assertIn("step[1]", res["d"])

    def test_injected_fault_reports_position(self):
        b = FakeProteus(fail_on="place")
        d = ProteusDriver(b)
        d.probe(force=True)
        res = d.run([{"do": "place", "id": "R1", "lib": "RES", "x": 10, "y": 10}])
        self.assertEqual(res["ok"], 0)
        self.assertEqual(res["e"], "E203")
        self.assertIn("step[0]", res["d"])

    def test_bad_step_rejected_before_touching_ui(self):
        res = self.d.run([{"do": "explode"}])
        self.assertEqual(res["e"], "E203")
        self.assertEqual(self.b.calls, [])

    def test_label_plan_one_per_pin_snapped_and_unique(self):
        comps = [{"id": "U1", "lib": "ATMEGA328P", "x": 50, "y": 40}, {"id": "R1", "lib": "RES", "x": 80, "y": 40}]
        nets = [{"n": "VCC", "pins": ["U1:VCC", "R1:1"]}, {"n": "GND", "pins": ["U1:GND"]}]
        plan = label_plan(comps, nets)
        self.assertEqual(len(plan), 3)
        self.assertEqual([p["n"] for p in plan], ["VCC", "VCC", "GND"])
        for p in plan:
            self.assertAlmostEqual(p["x"] / 2.54, round(p["x"] / 2.54), places=6)
            self.assertAlmostEqual(p["y"] / 2.54, round(p["y"] / 2.54), places=6)
        self.assertEqual(len({(p["x"], p["y"]) for p in plan}), 3)

    def test_netlist_rejects_unknown_pin_owner(self):
        bad = check({"comp": [{"id": "R1", "lib": "RES"}], "net": [{"n": "VCC", "pins": ["U9:1"]}]})
        self.assertEqual(bad["e"], "E203")
        self.assertIn("U9", bad["d"])

    def test_netlist_end_to_end(self):
        design = {"comp": [{"id": "R1", "lib": "RES", "x": 50, "y": 40}, {"id": "D1", "lib": "LED", "x": 60, "y": 40}],
                  "net": [{"n": "A", "pins": ["R1:1", "D1:A"]}]}
        res = self.d.netlist(design)
        self.assertEqual(res["ok"], 1, res)
        self.assertEqual(len(self.b.placed), 2)
        self.assertEqual(len(self.b.labels), 2)


class TestBudget(Tmp):
    def test_pack_truncates_and_marks(self):
        big = {"ok": 1, "files": {"x": "y" * 2000}}
        out = pack(big, 300)
        self.assertEqual(out["trunc"], 1)
        self.assertLess(len(json.dumps(out)), 400)

    def test_pack_leaves_small_payloads_intact(self):
        small = {"ok": 1, "v": 1}
        self.assertEqual(pack(small, 300), small)

    def test_job_result_is_small(self):
        norm, _ = normalize(dict(JOB, out=self.dir))
        res = SwRunner(FakeSw()).run(norm)
        size = len(json.dumps(res, ensure_ascii=False))
        self.assertLess(size, 420, res)

    def test_tool_catalog_is_cheap(self):
        from cadbridge.mcp_server import TOOLS

        size = len(json.dumps(TOOLS, ensure_ascii=False))
        self.assertLess(size, 7000, "tool catalog must stay under ~7k chars")


class TestMcp(Tmp):
    def test_initialize_and_list(self):
        from cadbridge.mcp_server import handle

        init = handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        self.assertEqual(init["result"]["protocolVersion"], "2024-11-05")
        listed = handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        names = [t["name"] for t in listed["result"]["tools"]]
        self.assertEqual(len(names), 9)
        self.assertIn("proteus_recipe", names)

    def test_tool_call_returns_text_content(self):
        os.environ["CADBRIDGE_FAKE"] = "1"
        from cadbridge.mcp_server import handle

        resp = handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                       "params": {"name": "proteus_recipe", "arguments": {"steps": [{"do": "focus"}]}}})
        body = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(body["ok"], 1)
        self.assertFalse(resp["result"]["isError"])

    def test_bad_schema_short_circuits_ui(self):
        os.environ["CADBRIDGE_FAKE"] = "1"
        from cadbridge.mcp_server import handle

        resp = handle({"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                       "params": {"name": "cad_sw_job", "arguments": {"job": {"name": "x", "ops": [{"t": "cube"}]}}}})
        body = json.loads(resp["result"]["content"][0]["text"])
        self.assertEqual(body["e"], "E101")
        self.assertTrue(resp["result"]["isError"])

    def test_unknown_method(self):
        from cadbridge.mcp_server import handle

        self.assertEqual(handle({"jsonrpc": "2.0", "id": 9, "method": "x"})["error"]["code"], -32601)


if __name__ == "__main__":
    unittest.main(verbosity=2)
