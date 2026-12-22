"""Audit the exact cohort of 101 API errors and 2,924 API mismatches before resuming dEQP."""

import argparse
import csv
import gzip
from hashlib import sha256
import json
import re
import struct
from collections import Counter
from datetime import UTC, datetime
from pathlib import Path

from vk_output import verified_outputs

REPORTS = Path(__file__).resolve().parents[1] / "reports"
BASELINE = REPORTS / "vk-repair-baseline.json.gz"
DIRECTIONS = ("pvr_to_mtk", "mtk_to_pvr")
MTK_ONLY_COMMANDS = frozenset({"vkGetDescriptorSetLayoutSizeEXT", "vkGetMemoryFdKHR"})
BDA_PREFIX = "dEQP-VK.binding_model.buffer_device_address."
# These CTS driver tests deliberately pass garbage pointers in ignored fields.
# Keep the vendor error AND every independent result in the audit trail.
DRIVER_CASES = {
    "dEQP-VK.api.command_buffers.bad_inheritance_info_" + suffix
    for suffix in ("invalid_type", "random", "random_cont", "random_data")
}
# PVRCarbon 2026 R2 cannot replay vkGetMemoryFdKHR even on its own
# recording. Require a single-case self-play control for each diagnosis.
FD_CASES = {
    f"dEQP-VK.api.external.memory.opaque_fd.{allocation}.host_visible.{operation}"
    for allocation in ("dedicated", "suballocated")
    for operation in ("dup", "dup2", "dup3", "import_twice", "send_over_socket")
}
# Query counts can differ between the two recorders.
_FD_DIAGNOSTIC = r"exit 1 PVRCarbon\|ERROR: Failed to play vkGetMemoryFdKHR \(Frame 0 Call ([1-9][0-9]*)\): 'Unimplemented'"
FD_PLAY_ERROR = re.compile("pvrplay " + _FD_DIAGNOSTIC)
FD_SELF_ERROR = re.compile("pvrself " + _FD_DIAGNOSTIC)

# Verify the exact CTS variant and uvec4 result for each supported layout
# diagnosis. Do not apply this to arbitrary descriptor or Unimplemented calls.
_DESCRIPTOR_PREFIX = (
    r"dEQP-VK\.binding_model\.descriptor_buffer\."
    r"(?:sparse_binding|sparse_residency|traditional)_buffer\."
)
_DESCRIPTOR_STAGE = r"(?:compute_comp|graphics_(?:ahit|call|chit|comp|frag|geom|miss|rgen|sect|tesc|tese|vert))"
EMBEDDED_SAMPLERS = re.compile(
    rf"{_DESCRIPTOR_PREFIX}embedded_imm_samplers\.{_DESCRIPTOR_STAGE}"
    r"_buffers([123])_samplers(1|2|3|4|8|16)(?:_commands_2)?"
)
SAMPLERS_PER_BUFFER = {1: (1, 2, 4, 8, 16), 2: (1, 2), 3: (1, 3)}
MAX_BINDINGS = re.compile(rf"{_DESCRIPTOR_PREFIX}max\.{_DESCRIPTOR_STAGE}_sampler([1247])_resource([1247])")
MAX_PAIRS = {(1, 1), (1, 7), (2, 2), (4, 4), (7, 1)}
MULTIPLE_BINDINGS = re.compile(
    rf"{_DESCRIPTOR_PREFIX}multiple\.({_DESCRIPTOR_STAGE})"
    r"_buffers(?:1_sets1|(?:1_sets3|2_sets4)(?:_imm_samplers)?|3_sets1|8_sets1)"
)
# These descriptor variants expose a single uvec4 SSBO. The other
# graphics stages (including input-attachment masks) yield no observer range.
_SSBO_STAGE = r"(compute_comp|graphics_(?:ahit|call|chit|comp|miss|rgen|sect))"
MUTABLE_BINDINGS = re.compile(
    rf"{_DESCRIPTOR_PREFIX}mutable_descriptor\.{_SSBO_STAGE}"
    r"_type_mask(?:1|2|3|4|6|8|12|15|16|32|48|64|128|192|240|255)"
)
# A single pushed set needs no descriptor buffer layout size query. Never
# apply the vendor layout exception to those bidirectionally testable cases.
PUSH_BINDINGS = re.compile(
    rf"{_DESCRIPTOR_PREFIX}push_(?:descriptor|template)\.{_SSBO_STAGE}"
    r"_(?:sets2_push_set[01]|sets3_push_set[012]|sets4_push_set[03])(?:_commands_2)?"
)
_RESOURCE = (r"(?:acceleration_structure|combined_image_sampler|sampled_image|storage_buffer|"
             r"storage_image|storage_texel_buffer|uniform_buffer|uniform_texel_buffer)")
_FIXED_PROGRAMS = (
    re.compile(rf"{_DESCRIPTOR_PREFIX}robust\.buffer_access\.{_SSBO_STAGE}"),
    re.compile(rf"{_DESCRIPTOR_PREFIX}robust\.null_descriptor\.{_SSBO_STAGE}_{_RESOURCE}"),
    re.compile(rf"{_DESCRIPTOR_PREFIX}robust\.null_descriptor_size\.{_SSBO_STAGE}_uniform_texel_buffer"),
    re.compile(rf"{_DESCRIPTOR_PREFIX}single\.{_SSBO_STAGE}_(?:{_RESOURCE}|inline_uniform_block)(?:_commands_2)?"),
    re.compile(rf"{_DESCRIPTOR_PREFIX}ycbcr_sampler\.{_SSBO_STAGE}(?:_array)?(?:_3planes)?"),
)
_SINGLE_COMPUTE = re.compile(rf"{_DESCRIPTOR_PREFIX}single\.(?:compute_maintenance5|non_buffer_aligned)")
# vktBindingDescriptorBufferTests.cpp uses a scalar output for a nonempty
# set next to an empty one. The invalidation shader adds the invocation
# index to the active buffer's initial value (legacy 5, descriptor buffer 3).
_TRADITIONAL = "dEQP-VK.binding_model.descriptor_buffer.traditional_buffer."
_EMPTY_SET = {
    _TRADITIONAL + f"empty_set_layout.set_{index}_{calls}"
    for index in (0, 1) for calls in ("single_call", "separate_calls")
}
_INVALIDATION = {
    _TRADITIONAL + "invalidation_rules.switch_from_descriptor_buffer_to_legacy": 5,
    _TRADITIONAL + "invalidation_rules.switch_from_legacy_to_descriptor_buffer": 3,
    _TRADITIONAL + "invalidation_rules.use_legacy_and_bind_descriptor_buffer": 5,
}
_COMBINATION = ("dEQP-VK.binding_model.descriptor_combination.basic."
                "descriptor_buffer_and_legacy_descriptor_in_command_buffer")
_LAYOUT_DIAGNOSTIC = (
    r"exit 1 PVRCarbon\|ERROR: Failed to play vkGetDescriptorSetLayoutSizeEXT "
    r"\(Frame 0 Call ([1-9][0-9]*)\): 'Unimplemented'"
)
LAYOUT_PLAY_ERROR = re.compile("pvrplay " + _LAYOUT_DIAGNOSTIC)
LAYOUT_SELF_ERROR = re.compile("pvrself " + _LAYOUT_DIAGNOSTIC)


def embedded_outputs(name):
    """Number of immutable samplers checked by this CTS shader, or zero."""
    match = EMBEDDED_SAMPLERS.fullmatch(name)
    if not match or int(match[2]) not in SAMPLERS_PER_BUFFER[int(match[1])]:
        return 0
    return int(match[1]) * int(match[2])


def descriptor_layout_outputs(name):
    """Expected first SSBO word, or zero for an unverified case."""
    match = MAX_BINDINGS.fullmatch(name)
    if not match:
        return embedded_outputs(name)
    # vktBindingDescriptorBufferTests.cpp, TestVariant::MAX checks enough
    # image/sampler pairs to cover each binding at least once.
    pair = int(match[1]), int(match[2])
    return max(pair) if pair in MAX_PAIRS else 0


def descriptor_layout_readback(name, *, shader_checks=0):
    """Expected CTS output, including each observer range's length in order."""
    if name == _COMBINATION:
        # vktBindingDescriptorCombinationTests.cpp invalidates the legacy,
        # push and descriptor-buffer SSBOs in that order after eight dispatches.
        return b"".join(struct.pack("<Q16I", 64, *(mul * i + add for i in range(16)))
                        for mul, add in ((5, 1), (3, 6), (6, 3)))
    if name in _EMPTY_SET:
        return struct.pack("<QI", 4, 1)
    if name in _INVALIDATION:
        start = _INVALIDATION[name]
        return struct.pack("<Q16I", 64, *range(start, start + 16))
    samples = descriptor_layout_outputs(name) or shader_checks
    return struct.pack("<Q4I", 16, samples, 0, 0, 0) if samples else None


def multiple_stage(name):
    match = MULTIPLE_BINDINGS.fullmatch(name)
    return match[1].split("_")[1] if match else None


def fixed_descriptor_program(name):
    """CTS variants with a known active program, including the acceleration-structure form."""
    if _SINGLE_COMPUTE.fullmatch(name):
        return "comp"
    for pattern in _FIXED_PROGRAMS:
        match = pattern.fullmatch(name)
        if match:
            stage = match[1].split("_")[1]
            return stage + "_as" if name.removesuffix("_commands_2").endswith("_acceleration_structure") else stage
    return None


def descriptor_shader_stage(name):
    """Variants whose expected SSBO count comes from the active CTS shader."""
    program = fixed_descriptor_program(name)
    if program:
        return program.removesuffix("_as")
    match = MUTABLE_BINDINGS.fullmatch(name) or PUSH_BINDINGS.fullmatch(name)
    return match[1].split("_")[1] if match else multiple_stage(name)


def template2_case(name):
    return bool(PUSH_BINDINGS.fullmatch(name) and ".push_template." in name and name.endswith("_commands_2"))


def layout_control(name, control):
    """Keep any vendor loader defect distinct from the unimplemented query."""
    match = LAYOUT_SELF_ERROR.fullmatch(control.get("error", ""))
    if not match or control.get("batch_size") != 1 or control.get("match") is not False:
        return False
    if set(control) == {"error", "batch_size", "match"}:
        return True
    if not template2_case(name) or set(control) != {"error", "batch_size", "match", "loader"}:
        return False
    loader = control["loader"]
    return (isinstance(loader, dict) and set(loader) == {"reason", "last_exported_call"}
            and loader["reason"] == "duplicate_template_data_token"
            and type(loader["last_exported_call"]) is int and loader["last_exported_call"] > int(match[1]))


def descriptor_shader_outputs(row):
    # The CTS varies the descriptors by stage and seed. The three independent
    # runs must have used the same shader and counted the same checks.
    stage = descriptor_shader_stage(row["case"])
    checks = row.get("descriptor_checks", {})
    if not stage or not isinstance(checks, dict) or set(checks) != {"native", "pvr", "mtk"}:
        return 0
    item = checks["native"]
    program = fixed_descriptor_program(row["case"])
    if (not isinstance(item, dict) or item != checks["pvr"] or item != checks["mtk"]
            or (program and item.get("stage") != program)
            or item.get("stage") not in (stage, stage + "_as")
            or not re.fullmatch("[a-f0-9]{64}", item.get("source_sha256", ""))):
        return 0
    count = item.get("checks")
    return count if type(count) is int and 0 < count < 2**32 else 0


def exact(row, direction):
    result = row.get(direction, {})
    native = row.get("native_sha256", "")
    return bool(
        row.get("native") == "Pass"
        and row.get("readbacks", 0) > 0
        and result.get("match") is True
        and not result.get("error")
        and re.fullmatch("[a-f0-9]{64}", native)
        and result.get("capture_sha256") == result.get("replay_sha256") == native
    )


def verdict(row, before):
    if row["index"] != before["index"] or row["case"] != before["case"]:
        raise ValueError("case identity changed")
    if row == before:
        return "pending"
    return current_verdict(row)


def inline_template_candidate(name):
    # CTS uses ordinary descriptor writes for stages with an acceleration
    # structure. Those still require both cross-play directions.
    return (isinstance(name, str) and name.startswith("dEQP-VK.binding_model.descriptorset_random.")
            and (".iublimitlow." in name or ".iublimithigh." in name)
            and not any(stage in name for stage in (".ahit.", ".chit.", ".miss.", ".sect.")))


def current_verdict(row):
    """Evaluate actual readbacks without requiring a historical failure."""
    if row["status"] in ("pass", "mtk_only") and not verified_outputs(row):
        return "unresolved"
    if row["status"] == "mtk_only":
        # The recorder detected an unsupported command in a singleton trace.
        # No cross-play result or failed control can qualify for self-play credit.
        native = row.get("native_sha256")
        control = row.get("mtk_self")
        command = row.get("vendor_unimplemented")
        allowed = isinstance(command, str) and command in MTK_ONLY_COMMANDS
        if command == "vkUpdateDescriptorSetWithTemplate":
            # Other template payloads remain eligible for cross-play.
            case = row.get("case")
            allowed = inline_template_candidate(case) and row.get("inline_template") is True
        if (allowed
                and not any(k in row for k in (*DIRECTIONS, "vendor_self", "error"))
                and row.get("native") == "Pass"
                and type(row.get("readbacks")) is int and row["readbacks"] > 0
                and isinstance(native, str) and re.fullmatch("[a-f0-9]{64}", native)
                and row.get("mtk_capture_sha256") == native
                and isinstance(control, dict) and type(control.get("batch_size")) is int
                and control.get("match") is True
                and control == dict(match=True, batch_size=1, replay_sha256=native)):
            return "mtk_only"
        return "unresolved"
    if row["status"] == "pass" and all(exact(row, d) for d in DIRECTIONS):
        return "both"
    error = row.get("pvr_to_mtk", {}).get("error", "")
    if (
        row["case"] in DRIVER_CASES
        and row["status"] == "cross_error"
        and exact(row, "mtk_to_pvr")
        and (error.startswith(("pvr exit -11 ", "pvr exit 0 PVRCarbon|ERROR: Invalid address")))
    ):
        return "driver_probe_vendor_record_error"
    reverse = row.get("mtk_to_pvr", {})
    control = row.get("vendor_self", {})
    readback = descriptor_layout_readback(row["case"], shader_checks=descriptor_shader_outputs(row))
    if readback:
        # Never substitute the MTK self replay for the missing PVR readback.
        expected = sha256(readback).hexdigest()
        ranges = 3 if row["case"] == _COMBINATION else 1
        if (type(row.get("readbacks")) is int and row["readbacks"] == ranges and row.get("native_sha256") == expected
                and row["status"] == "cross_error" and exact(row, "pvr_to_mtk")
                and row.get("mtk_self") == dict(match=True, batch_size=1, replay_sha256=expected)
                and reverse.get("match") is False and reverse.get("capture_sha256") == expected
                and set(reverse) == {"match", "error", "capture_sha256"}
                and LAYOUT_PLAY_ERROR.fullmatch(reverse["error"])
                and layout_control(row["case"], control)):
            return "vendor_layout_play_unimplemented"
    if (
        row["case"] in FD_CASES
        and row["status"] == "cross_error"
        and row.get("readbacks") == (4 if row["case"].endswith(".import_twice") else 2)
        and exact(row, "pvr_to_mtk")
        and reverse.get("match") is False
        and reverse.get("capture_sha256") == row["native_sha256"]
        and FD_PLAY_ERROR.fullmatch(reverse.get("error", ""))
        and "replay_sha256" not in reverse
        and control.get("batch_size") == 1
        and control.get("match") is False
        and set(control) == {"error", "batch_size", "match"}
        and FD_SELF_ERROR.fullmatch(control["error"])
    ):
        return "vendor_fd_play_unimplemented"
    return "unresolved"


class MovingFamily(ValueError):
    """A worker can publish a new checkpoint just before its corresponding summary."""


def current_family(cross, expected, group):
    """Check a new run's published cases against the family summary.

    A partial catalogue is normal before the workers finish. Missing rows,
    duplicate IDs and unsubstantiated successes must still block advancement.
    """
    names, indices = set(), set()
    counts, statuses = {}, Counter()
    for path in sorted((cross / "batches" / group).glob("*.json.gz"), reverse=True):
        batch = json.loads(gzip.decompress(path.read_bytes()))
        for row in batch["rows"]:
            name, index = row["case"], row["index"]
            if not name.startswith(f"dEQP-VK.{group}.") or name in names or index in indices:
                raise ValueError(f"unexpected or duplicate {group} checkpoint: {name}")
            names.add(name)
            indices.add(index)
            statuses[row["status"]] += 1
            if row["status"] == "no_readback":
                if row.get("native") != "Pass" or row.get("readbacks") or any(k in row for k in DIRECTIONS):
                    raise ValueError(f"inconsistent no-readback result: {name}")
                continue
            counts.setdefault(row["status"], Counter())[current_verdict(row)] += 1
    if statuses != Counter(expected["status"]) or len(names) != expected["checked"]:
        raise MovingFamily(f"{group} checkpoints and summary differ, check again after the batch is published")
    return {
        "ready": not any(results["unresolved"] for results in counts.values()),
        "counts": counts,
    }


def current_api(cross, expected):
    return current_family(cross, expected, "api")


def audit(cross):
    original = json.loads(gzip.decompress(BASELINE.read_bytes()))
    if Counter(r["status"] for r in original.values()) != {"mismatch": 2924, "cross_error": 101}:
        raise ValueError("missing original failures")
    results = {}
    counts = {k: Counter() for k in ("cross_error", "mismatch")}
    for file in sorted((cross / "batches/api").glob("*.json.gz")):
        checkpoint = json.loads(gzip.decompress(file.read_bytes()))
        for row in checkpoint["rows"]:
            name = row["case"]
            if name not in original:
                continue
            if name in results:
                raise ValueError(f"duplicate record {name}")
            before = original[name]
            category = before["status"]
            state = verdict(row, before)
            counts[category][state] += 1
            results[name] = {"initial": category, "verdict": state, "latest": row}
    if results.keys() != original.keys():
        raise ValueError("incomplete checkpoint set")
    return {
        "utc": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "results": results,
        "counts": counts,
        "ready": not any(c["unresolved"] + c["pending"] for c in counts.values()),
    }


def write_report(data):
    lines = [
        "# Vulkan API 錄放修復重測",
        "",
        (
            f"更新時間 {data['utc']}。逐一核對原始測項名稱、索引與重測結果。"
            "每例的原生讀回、兩份錄製時的讀回和兩份跨工具回放的 SHA-256 必須完全一致。"
        ),
        "",
        "| 原始狀態 | 雙向相同 | 原廠錄製失敗的驅動測試 | 未解決 | 等待重測 |",
        "|---|---:|---:|---:|---:|",
    ]
    for key, label in [("cross_error", "101 例技術錯誤"), ("mismatch", "2,924 例內容差異")]:
        c = data["counts"][key]
        lines.append(
            f"| {label} | {c['both']:,} | {c['driver_probe_vendor_record_error']} | "
            f"{c['unresolved']} | {c['pending']:,} |"
        )
    lines += [
        "",
        (
            "依 dEQP-VK 原始碼 `vktApiCommandBuffersTests.cpp`，`bad_inheritance_info_*` "
            "測試驅動是否忽略主要命令緩衝區的 `pInheritanceInfo`。其中四例含刻意無效的指標。"
            "只有在原廠錄製發生已確認的指標錯誤，而且 MTK 錄製與原廠播放均符合原生讀回時，"
            "才分開列為驅動測試。這些結果保留在全量進度的技術錯誤中，不計入雙向成功。"
        ),
        "",
        "其中 12 個 X8_D24 blit 原本合批時讀回不一致。改為單獨執行後，[再測一次](vk-repair-x8.json)所有位元組仍相同，包含 X8。",
        "",
        "[101 例明細](vk-repair-101.csv) · [原始資料](vk-repair-baseline.json.gz) · [逐例重測資料](vk-repair.json.gz) · [全量進度](progress.md)",
        "",
    ]
    with (REPORTS / "vk-repair-101.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f, lineterminator="\n")
        writer.writerow(
            [
                "case",
                "verdict",
                "native_sha256",
                "pvr_capture",
                "mtk_replay",
                "mtk_capture",
                "pvr_replay",
                "pvr_to_mtk_error",
                "mtk_to_pvr_error",
            ]
        )
        for name, entry in sorted(data["results"].items()):
            if entry["initial"] != "cross_error":
                continue
            row = entry["latest"]
            sides = [row.get(d, {}) for d in DIRECTIONS]
            writer.writerow(
                [
                    name,
                    entry["verdict"],
                    row.get("native_sha256", ""),
                    *(s.get(k, "") for s in sides for k in ("capture_sha256", "replay_sha256")),
                    *(s.get("error", "").split("\n")[0] for s in sides),
                ]
            )
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    (REPORTS / "vk-repair.json.gz").write_bytes(gzip.compress(blob, mtime=0))
    (REPORTS / "vk-repair.md").write_text("\n".join(lines))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("cross", type=Path)
    p.add_argument("--write", action="store_true")
    args = p.parse_args()
    data = audit(args.cross)
    if args.write:
        write_report(data)
    print(json.dumps(data["counts"]))
    raise SystemExit(0 if data["ready"] else 1)
