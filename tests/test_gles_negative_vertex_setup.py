"""Keep negative vertex draws on a context that can compile their GLSL ES 3.20 setup."""

import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from gles_coverage import cross, cross_environment


class VertexSetupTests(unittest.TestCase):
    def test_draws_preserve_es32_before_checking_draw_errors(self):
        draws = ("draw_arrays", "draw_arrays_instanced", "draw_elements",
                 "draw_elements_instanced", "draw_range_elements")
        names = [op + tail for op in draws
                 for tail in ("", "_invalid_program", "_incomplete_primitive")]
        names += [op + "_base_vertex" + tail for op in draws if "elements" in op
                  for tail in ("", "_primitive_mode_mismatch")]
        for mode in ("callbacks", "log", "get_error"):
            prefix = f"dEQP-GLES31.functional.debug.negative_coverage.{mode}.vertex_array."
            for name in names:
                with self.subTest(mode=mode, name=name):
                    env = cross_environment(prefix + name)
                    self.assertNotIn("MESA_EXTENSION_OVERRIDE", env)
                    self.assertNotIn("MESA_GLES_VERSION_OVERRIDE", env)
                    self.assertEqual(env["MTK_GLES_VERTEX_PROBE"], "2")

    def test_draw_probe_does_not_change_unrelated_setups(self):
        prefix = "dEQP-GLES31.functional.debug.negative_coverage.callbacks.vertex_array."
        for case in ("vertex_attribf", "vertex_attrib_i_format", "enable_vertex_attrib_array"):
            env = cross_environment(prefix + case)
            self.assertEqual(env["MTK_GLES_VERTEX_PROBE"], "1")
            self.assertIn("MESA_EXTENSION_OVERRIDE", env)
        for case in (prefix + "draw_arrays_extra", prefix + "draw_indirect", prefix + "draw_arrays_base_vertex",
                     prefix + "draw_range_elements_instanced", prefix + "draw_elements_primitive_mode_mismatch",
                     prefix.replace("callbacks", "other") + "draw_elements",
                     prefix.replace("vertex_array", "shader") + "draw_elements",
                     prefix.replace("GLES31", "GLES3") + "draw_elements"):
            env = cross_environment(case)
            self.assertNotIn("MTK_GLES_VERTEX_PROBE", env)
            self.assertIn("MESA_EXTENSION_OVERRIDE", env)

    def test_only_vendor_gets_the_unused_indices_and_must_report_one_substitution(self):
        prefix = "dEQP-GLES31.functional.debug.negative_coverage.callbacks.vertex_array.draw_elements_instanced"
        args = SimpleNamespace(work=None, suite=Path("."), pvr=Path("."), timeout=15, egl="", gles="")
        marker = "GLES debug probe: zeroed unused indices glDrawElementsInstanced mode=0\n"

        def invoke(path, cmd, env, timeout, logfile, *, case):
            self.assertEqual("LD_PRELOAD" in env, guarded and logfile == "pvr_record.log")
            (path / logfile).write_text(log if logfile == "pvr_record.log" else "")
            return "0"

        with patch("gles_coverage.invoke", invoke), patch("gles_coverage.subprocess.run"), \
                patch("gles_coverage.observed", lambda path, env, name: env.copy()), \
                patch("gles_coverage.result", return_value=("Pass", "")):
            for suffix, log, guarded, verified in (
                ("", marker, True, True),
                ("_invalid_program", "", True, False),
                ("", marker * 2, True, False),
                ("_incomplete_primitive", marker, True, False),
                ("_base_vertex", marker, True, False),
                ("_base_vertex_primitive_mode_mismatch", "", False, True),
            ):
                with self.subTest(suffix=suffix, log=log):
                    row = cross(args, prefix + suffix)
                    self.assertEqual(row.get("pvr_zero_unused_indices", False), guarded)
                    self.assertEqual(row["pvr_record"], "Pass" if verified else "UnverifiedBufferProbe")
