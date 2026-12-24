import asyncio
import hashlib
import json
import math
import os
import sys
import tempfile
import unittest
from pathlib import Path

from steady_line_comparison import Revision, compare_revisions


def source():
    frame = {"columns": ["from_bus", "to_bus"], "index": [10, 20, 30], "data": [[4, 9]] * 3}
    return json.dumps({"_class": "pandapowerNet", "_object": {"line": {"_object": json.dumps(frame)}}}).encode()


def observation(blob, args, pf=6, qf=8, pt=-6, qt=-8):
    sf, st = math.hypot(pf, qf), math.hypot(pt, qt)
    magnitude = max(sf, st)
    result = {"status": "success", "profile": "basic-ac-flat-nr", **args,
              "from_bus": 4, "to_bus": 9, "p_from_mw": pf, "q_from_mvar": qf,
              "p_to_mw": pt, "q_to_mvar": qt, "s_from_mva": sf, "s_to_mva": st,
              "max_terminal_mva": magnitude, "margin_mva": args["limit_mva"] - magnitude,
              "overload": magnitude > args["limit_mva"]}
    return {"source_sha256": hashlib.sha256(blob).hexdigest(),
            "provenance": {"implementation": "controlled adapter"}, "result": result}


def adapter(label, fn):
    async def call(blob, args):
        return fn(blob, args)
    return Revision(label, call)


def run(before, after, rating=9, tol=1e-5):
    return asyncio.run(compare_revisions(source(), [10, 20], 30, rating,
                                         adapter("old", before), adapter("new", after), power_tolerance=tol))


class LineComparison(unittest.TestCase):
    def test_mcp_missing_tool_reason_is_preserved(self):
        from types import SimpleNamespace

        from steady_line_comparison.__main__ import unpack
        error = SimpleNamespace(is_error=True, content=[SimpleNamespace(type="text", text="Unknown tool: assess")])
        self.assertEqual(unpack(error), {"status": "unavailable", "overload": None, "message": "Unknown tool: assess"})

    def test_identical_revisions_snapshot_both_outcomes(self):
        records = []
        def retained(blob, args):
            value = observation(blob, args)
            records.append(value)
            return value
        report = run(retained, retained)
        self.assertEqual(report["source_sha256"], hashlib.sha256(source()).hexdigest())
        self.assertEqual(report["native_line_rows"][-1], {"id": 30, "from_bus": 4, "to_bus": 9})
        self.assertEqual(report["comparison"]["classification"], "agreement")
        self.assertEqual(report["before"]["revision"], "old")
        self.assertEqual(report["after"]["revision"], "new")
        records[0]["provenance"]["implementation"] = "mutated"
        records[0]["result"]["overload"] = False
        self.assertTrue(report["before"]["measurement"]["overload"])
        self.assertEqual(report["before"]["provenance"]["implementation"], "controlled adapter")

    def test_classifies_physical_or_near_rating_verdict_changes(self):
        def higher(blob, args):
            return observation(blob, args, pt=-9, qt=-12)
        for rating, expected in ((12, "verdict_flip"), (10, "verdict_flip_near_rating"),
                                 (5, "same_verdict_changed_powers")):
            with self.subTest(rating=rating):
                report = run(observation, higher, rating)
                self.assertEqual(report["comparison"]["classification"], expected)
                self.assertEqual(report["comparison"]["change_in_max_terminal_mva"], 5)
        def different_orientation(blob, args):
            return observation(blob, args, pf=-6, qf=-8)
        self.assertEqual(run(observation, different_orientation)["comparison"]["classification"],
                         "same_verdict_changed_powers")

    def test_rejects_forged_threshold_orientation_ids_and_nonfinite_values(self):
        for name, value in (("overload", False), ("from_bus", 9), ("outage_line_ids", [0, 1]),
                            ("limit_mva", 5), ("profile", "another profile"), ("max_terminal_mva", 99),
                            ("margin_mva", 7), ("s_to_mva", 11), ("q_from_mvar", float("nan"))):
            def bad(blob, args, name=name, value=value):
                out = observation(blob, args)
                out["result"][name] = value
                return out
            with self.subTest(field=name):
                report = run(observation, bad)
                self.assertEqual(report["comparison"]["classification"], "unassessed")
                self.assertEqual(report["after"]["measurement"]["status"], "error")
                self.assertTrue(report["before"]["measurement"]["overload"])

    def test_rejects_numerically_equal_wrong_receipt_types(self):
        from steady_line_comparison.workflow import verify

        args = {"outage_line_ids": [1, 2], "monitor_line_id": 0, "limit_mva": 1.0}
        line = {"from_bus": 4, "to_bus": 9}
        valid = observation(b"source", args)["result"]
        self.assertEqual(verify(valid, args, line)["status"], "assessed")
        for name, value in (("outage_line_ids", [True, 2]), ("outage_line_ids", [1.0, 2]),
                            ("monitor_line_id", False), ("monitor_line_id", 0.0),
                            ("limit_mva", True)):
            with self.subTest(name=name, value=value), self.assertRaises(ValueError):
                verify({**valid, name: value}, args, line)

    def test_unavailable_and_changed_source(self):
        def unavailable(blob, args):
            out = observation(blob, args)
            out["result"] = {"status": "unavailable", "overload": None, "message": "island"}
            return out
        def wrong(blob, args):
            out = observation(blob, args)
            out["source_sha256"] = "other"
            return out
        report = run(unavailable, wrong)
        self.assertEqual(report["before"]["measurement"], {"status":"unavailable","message":"island"})
        self.assertEqual(report["after"]["measurement"]["status"], "error")
        self.assertEqual(report["comparison"]["classification"], "unassessed")

    def test_rejects_source_or_request_before_calling(self):
        async def fail_if_called(_case, _args):
            raise AssertionError("unexpected execution")
        first, second = Revision("a", fail_if_called), Revision("b", fail_if_called)
        for ids, monitor, limit in (([0, 1], 2, 1), ([10, 10], 30, 1), ([10, 20], 10, 1),
                                   ([10, 20], 30, 0), ([10, True], 30, 1)):
            with self.subTest(ids=ids, monitor=monitor), self.assertRaises(ValueError):
                asyncio.run(compare_revisions(source(), ids, monitor, limit, first, second))

    @unittest.skipUnless(os.environ.get("POWERWF_LINE_MCP_SERVER"), "provide candidate server for real stdio test")
    def test_two_real_mcp_sessions_on_synthetic_network(self):
        from steady_line_comparison.__main__ import stdio_revision
        from steady_line_comparison.example_case import build
        server = Path(os.environ["POWERWF_LINE_MCP_SERVER"])
        python = os.environ.get("POWERWF_LINE_MCP_PYTHON", sys.executable)
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "case.json"
            build(path)
            old = stdio_revision("session one", python, server, 120)
            new = stdio_revision("session two", python, server, 120)
            out = asyncio.run(compare_revisions(path.read_bytes(), [10, 20], 30, 10, old, new))
        self.assertEqual(out["comparison"]["classification"], "agreement", out)
        for key in ("before", "after"):
            row = out[key]
            self.assertTrue(row["measurement"]["overload"])
            self.assertGreater(row["measurement"]["max_terminal_mva"], 12)
            self.assertLess(row["measurement"]["max_terminal_mva"], 13)
            self.assertIn("mcp_protocol", row["provenance"])
            self.assertEqual(row["source_sha256"], out["source_sha256"])
