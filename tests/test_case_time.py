"""Check that the draw budget cannot be consumed by setup or by other calls."""
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import case_time as timing

DRAW = (b"<call no='43' class='pipe_context' method='draw_vbo'>\n"
        b"<arg name='indirect'><null/></arg>\n"
        b"<arg name='num_draws'><uint>1</uint></arg>")
END = b"<time><int>2000000</int></time></call>\n"


class DrawClockTests(unittest.TestCase):
    def setUp(self):
        self.clock = timing.MesaDraw()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.qpa = self.work / "run.qpa"

    def test_flushed_qpa_upper_bounds_include_poll_uncertainty(self):
        with patch("case_time.time.monotonic_ns", side_effect=[1, 3, 4, 6, 7, 12, 13]):
            bounds = timing.QpaBounds()
            self.qpa.write_bytes(b"case1\n#endTestCas")
            bounds.poll(self.qpa)
            with self.qpa.open("ab") as stream:
                stream.write(b"eResult\ncase2\n#endTestCaseResult\ncase3")
            bounds.poll(self.qpa)
            with self.qpa.open("ab") as stream:
                stream.write(b"\n#endTestCaseResult\n")
            bounds.poll(self.qpa)
            self.assertEqual(bounds.windows, [7 - 1, 7 - 3, 13 - 3])

    @patch.object(timing, "DRAW_LIMIT_NS", 1)
    @patch.dict(os.environ, MTK_MESA_DRAW_WATCH="1")
    def test_sparse_windows_never_trigger_a_draw_timeout(self):
        script = """
import os
from pathlib import Path
assert not any(key.startswith('GALLIUM_TRACE') for key in os.environ)
Path('run.qpa').write_bytes(b'#beginTestCaseResult a\\n#endTestCaseResult\\n')
"""
        env = dict(os.environ, GALLIUM_TRACE="inherited", GALLIUM_TRACE_NIR="1")
        bounds = timing.QpaBounds()
        result = timing.run_timed([sys.executable, "-c", script], self.work, env, 5,
                                  ["a"], qpa_bounds=bounds)
        self.assertEqual(result, ("", None))
        self.assertEqual(len(bounds.windows), 1)
        self.assertGreater(bounds.windows[0], timing.DRAW_LIMIT_NS)
        self.assertFalse((self.work / "draw-timeout.json").exists())
        self.assertEqual(env["GALLIUM_TRACE"], "inherited")

    def test_short_draws_do_not_accumulate(self):
        for i in range(4):
            now = (10 + i * 3) * 10**9
            self.clock.feed(DRAW[:-8], now - 1)
            self.assertIsNone(self.clock.call)
            self.clock.feed(DRAW[-8:], now)
            self.assertEqual(self.clock.elapsed(now + 2_000_000_000), 2_000_000_000)
            self.clock.feed(END[:6], now + 2_000_000_000)
            self.assertEqual(self.clock.elapsed(now + 20_000_000_000), 0)
            self.clock.feed(END[6:], now + 2_000_000_001)

    def test_ambiguous_unsupported_and_completed_calls_never_arm(self):
        for record in (DRAW.replace(b"draw_vbo", b"launch_grid"),
                       DRAW.replace(b"<null/>", b"<ptr>1234</ptr>"),
                       DRAW.replace(b">1<", b">2<"), DRAW + END,
                       DRAW + END + b"<call no='44' class='pipe_context' method='flush'>",
                       b"unrelated" * 10000):
            self.clock.feed(record, 0)
            self.assertIsNone(self.clock.call)
            self.assertEqual(self.clock.elapsed(6_000_000_000), 0)
            self.assertLessEqual(len(self.clock.tail), 8192)

    def test_unambiguous_open_case_required(self):
        for suffix in (b"#endTestCaseResult\n", b'<Result StatusCode="Pass">', b"#beginTestCaseResult z\n"):
            self.qpa.write_bytes(b"#beginTestCaseResult a\n" + suffix)
            self.assertIsNone(timing.open_case(self.qpa, ["a"]))
        self.qpa.write_bytes(b"#beginTestCaseResult a\r\n")
        self.assertEqual(timing.open_case(self.qpa, ["a"]), "a")

    def test_boundary_and_evidence(self):
        found = {"a": ["Pass", ""], "b": ["Interrupted", ""]}
        evidence = self.work / "draw-timeout.json"
        with self.assertRaises(ValueError):
            timing.apply_case_limit(found, self.qpa, "b")
        for name, elapsed in (("b", 5_000_000_000), ("a", 5_000_000_001)):
            evidence.write_text(json.dumps(dict(case=name, elapsed_ns=elapsed, call=43)))
            with self.assertRaises(ValueError):
                timing.apply_case_limit(found, self.qpa, "b")
        self.assertEqual(found["b"][0], "Interrupted")
        evidence.write_text(json.dumps(dict(case="b", elapsed_ns=5_000_000_001, call=43)))
        timing.apply_case_limit(found, self.qpa, "b")
        self.assertEqual([v[0] for v in found.values()], ["Pass", "SlowTimeout"])

    @patch.dict(os.environ, MTK_MESA_DRAW_WATCH="1")
    @patch.object(timing, "DRAW_LIMIT_NS", 30_000_000)
    def test_subprocess_terminates_only_during_unfinished_draw(self):
        script = """
import os,sys,time
from pathlib import Path
qpa = Path("run.qpa")
qpa.write_text("#beginTestCaseResult a\\n#endTestCaseResult\\n#beginTestCaseResult b\\n")
with open(os.environ["GALLIUM_TRACE"], "wb", buffering=0) as p:
    time.sleep(0.1)
    p.write(sys.argv[1].encode())
    time.sleep(float(sys.argv[2]))
"""
        for record, seconds, expected in ((DRAW + END, 0.1, ("", None)),
                                          (DRAW, 3, ("draw timeout", "b"))):
            cmd = [sys.executable, "-c", script, record.decode(), str(seconds)]
            result = timing.run_timed(cmd, self.work, os.environ.copy(), 2, ["a", "b", "c"])
            self.assertEqual(result, expected)
        self.assertEqual(json.loads((self.work / "draw-timeout.json").read_text())["call"], 43)
