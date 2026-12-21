"""MTK self-play can complete a case without validating either cross direction."""

from copy import deepcopy
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from deqp_report import checked_report, delta, render
from progress import FILES, markdown, snapshot
from regression_phase import current_phase
from repair_status import current_verdict


def row(group="binding_model", command="vkGetDescriptorSetLayoutSizeEXT"):
    digest = "a" * 64
    return dict(case=f"dEQP-VK.{group}.sample", index=1, native="Pass", status="mtk_only",
                vendor_unimplemented=command, readbacks=2, native_sha256=digest, mtk_capture_sha256=digest,
                mtk_self=dict(match=True, batch_size=1, replay_sha256=digest))


class SelfPlayReportTests(unittest.TestCase):
    def test_exact_command_native_and_both_mtk_hashes_required(self):
        for cmd in ("vkGetDescriptorSetLayoutSizeEXT", "vkGetMemoryFdKHR"):
            self.assertEqual(current_verdict(row(command=cmd)), "mtk_only")
        for change in (
            dict(native="Fail"), dict(readbacks=0), dict(readbacks=True), dict(readbacks=1.5),
            dict(native_sha256="b" * 64), dict(mtk_capture_sha256="b" * 64),
            dict(vendor_unimplemented="vkGetMemoryFdKHR2"), dict(vendor_unimplemented="vkOther"),
            dict(error="failed capture"), dict(pvr_to_mtk={}), dict(mtk_to_pvr={}), dict(vendor_self={}),
        ):
            with self.subTest(change=change):
                self.assertEqual(current_verdict(dict(row(), **change)), "unresolved")
        for bad in ("", "short", "z" * 64, None):
            r = row()
            r["native_sha256"] = r["mtk_capture_sha256"] = r["mtk_self"]["replay_sha256"] = bad
            self.assertEqual(current_verdict(r), "unresolved")

    def test_inline_template_needs_exact_command_family_and_verified_payload(self):
        case = "dEQP-VK.binding_model.descriptorset_random.sets4.iublimitlow.comp.1"
        r = dict(row(command="vkUpdateDescriptorSetWithTemplate"), case=case)
        self.assertEqual(current_verdict(r), "unresolved")
        r["inline_template"] = True
        self.assertEqual(current_verdict(r), "mtk_only")
        for change in (
            dict(case=case.replace(".iublimit", ".noiublimit")),
            dict(case=case.replace("descriptorset_random.", "descriptorset_random_other.")),
            dict(case=case.replace("binding_model.", "api.")),
            dict(inline_template=1), dict(inline_template=False), dict(case=None),
            dict(vendor_unimplemented="vkUpdateDescriptorSetWithTemplateKHR"),
            dict(mtk_capture_sha256="b" * 64), dict(pvr_to_mtk={}),
        ):
            with self.subTest(change=change):
                self.assertEqual(current_verdict(dict(r, **change)), "unresolved")

    def test_control_must_be_a_successful_singleton(self):
        for change in (dict(batch_size=2), dict(batch_size=True), dict(match=False), dict(match=1),
                       dict(error="incomplete"), dict(replay_sha256="b" * 64)):
            r = row()
            r["mtk_self"].update(change)
            self.assertEqual(current_verdict(r), "unresolved")
        for key in ("mtk_self", "native_sha256", "mtk_capture_sha256", "vendor_unimplemented"):
            r = row()
            del r[key]
            self.assertEqual(current_verdict(r), "unresolved")

    def fixture(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        path = Path(tmp.name)
        groups = ("api", "binding_model", "compute")
        for group in groups:
            folder = path / "fullvk-cross/batches" / group
            folder.mkdir(parents=True)
            item = row(group, "vkGetMemoryFdKHR" if group == "api" else "vkGetDescriptorSetLayoutSizeEXT")
            (folder / "1.json.gz").write_bytes(gzip.compress(json.dumps(dict(rows=[item])).encode()))

        def native(n):
            return dict(workloads=n, entered=n, completed=n, unentered=0, native={"Pass": n})

        checks = dict(checked=1, status={"mtk_only": 1})
        empty = dict(catalog=0, resolved=0, complete_qpa=0, pending=0, statuses={})
        gl = dict(cross={}, reference={}, pvr_record={}, mtk_record={}, pvr_to_mtk_result={}, mtk_to_pvr_result={})
        sources = {
            "vk": dict(catalogue=3, all=native(3), compute=native(1), cs_by_name=native(1), excluded={}),
            "vk_cross": dict(checked=3, native_pass=3, pending=0, current=None, status={"mtk_only": 3},
                             cs_by_name=checks["status"], families={g: checks for g in groups},
                             directions=dict(pvr_to_mtk={}, mtk_to_pvr={}), vendor_binary_diagnostic_cases={}),
            "gles": dict(installed=0, total=empty, compute=empty, excluded={}, awaiting_retry=0),
            "gles_cross": dict(state="Complete", attempted=0, native_pass=0, pending=0, driver_timing=[],
                               results=dict(total=gl)),
        }
        for name, data in sources.items():
            f = path / FILES[name]
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(dict(data, updated_utc="2026-01-01T00:00:00Z")))
        return path

    def test_verified_results_balance_without_cross_credit(self):
        root = self.fixture()
        report = checked_report(root)
        self.assertEqual(current_phase(root), "benchmark")
        self.assertEqual(report["verified_outputs"], {"Vulkan_mtk_only_readbacks": 6})
        self.assertEqual(report["unresolved"], [])
        self.assertEqual(report["apis"]["GLES"]["cross"]["mtk_only"], 0)
        for item in (report["totals"], report["apis"]["Vulkan"]):
            c = item["cross"]
            self.assertEqual(c["checked"], 3)
            self.assertEqual(c["mtk_only"], 3)
            for key in ("both", "one_direction", "neither", "no_reference", "pvr_to_mtk", "mtk_to_pvr",
                        "pending_native_pass"):
                self.assertEqual(c[key], 0)
        state = snapshot(root)
        self.assertIn("僅 MTK 自播相同", markdown(state))
        for section in [*state["apis"].values(), *state["compute"].values(), state["totals"]]:
            del section["cross"]["mtk_only"]
        self.assertIn("僅 MTK 自播相同", markdown(state))
        old = deepcopy(report)
        for section in [*old["apis"].values(), old["totals"]]:
            del section["cross"]["mtk_only"]
        report["delta"] = delta(report, old)
        self.assertEqual(report["delta"]["totals"]["mtk_only"], 3)
        self.assertIn("僅 MTK 自播相同 +3 例", render(report))

    def test_forged_self_play_blocks_reporting_and_completion_in_any_family(self):
        for group in ("api", "binding_model", "compute"):
            root = self.fixture()
            file = root / "fullvk-cross/batches" / group / "1.json.gz"
            broken = dict(row(group), mtk_capture_sha256="b" * 64)
            file.write_bytes(gzip.compress(json.dumps(dict(rows=[broken])).encode()))
            self.assertEqual(current_phase(root), "repair")
            with self.assertRaisesRegex(ValueError, "unverified MTK self-play"):
                checked_report(root)
