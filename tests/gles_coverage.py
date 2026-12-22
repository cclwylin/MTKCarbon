#!/usr/bin/env python3
"""Run stock dEQP GLES group probes or a sharded all-case sweep on Mesa EGL."""

import argparse
import csv
import ctypes
import hashlib
import json
import os
import re
import shutil
import signal
import struct
import subprocess
import sys
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
VERSIONS = ("2", "3", "31")


def _pbuffer(width, height):
    return [
        "--deqp-surface-type=pbuffer",
        f"--deqp-surface-width={width}",
        f"--deqp-surface-height={height}",
        "--deqp-gl-config-name=rgba8888d24s8",
    ]


DISPLAY = _pbuffer(160, 90)
COPY_DISPLAY = _pbuffer(160, 160)
ASTC_CUBE_DISPLAY = _pbuffer(192, 192)


def case_display(name):
    # CTS verifies block-aligned images (e.g. 132x124) through the pbuffer.
    # Keep native screening, observation and both recordings at the same size.
    if name.startswith(("dEQP-GLES31.functional.copy_image.compressed.",
                        "dEQP-GLES31.functional.copy_image.mixed.")):
        # CTS rounds cube faces up from 128 to the next common multiple
        # of the block dimensions. ASTC 12x10 needs 180x180. In mixed
        # copies only enlarge the surface if the ASTC side is a cube.
        formats, targets = name.rsplit(".", 2)[-2:]
        if ((targets.startswith("cubemap_to_")
             and formats.startswith(("rgba_astc_12x10_khr_", "srgb8_alpha8_astc_12x10_khr_")))
                or (targets.endswith("_to_cubemap") and formats.endswith("_astc_12x10_khr"))):
            return ASTC_CUBE_DISPLAY
        return COPY_DISPLAY
    return DISPLAY


def roster(suite):
    groups = defaultdict(list)
    for v in VERSIONS:
        source = suite / ("gles" + v) / ("dEQP-GLES" + v + "-cases.txt")
        if not source.is_file() or not source.stat().st_size:
            subprocess.run(
                [f"./deqp-gles{v}", "--deqp-runmode=txt-caselist", *DISPLAY],
                cwd=source.parent,
                env=environment(),
                check=True,
            )
        lines = source.read_text().splitlines()
        if not any(line.startswith("TEST: ") for line in lines):
            raise ValueError(
                "empty dEQP catalog, check EGL and GLES libraries " + str(source)
            )
        declared = {line[7:] for line in lines if line.startswith("GROUP: ")}
        seen = set()
        for line in lines:
            if not line.startswith("TEST: "):
                continue
            name = line[6:]
            if name in seen or not name.startswith("dEQP-GLES" + v + "."):
                raise ValueError("invalid case list entry " + name)
            seen.add(name)
            # Partition at the first child group under each category.
            # Direct leaves such as info.vendor stay under the category.
            key = ".".join(name.split(".")[:3])
            if key not in declared:
                key = ".".join(name.split(".")[:2])
            groups[key].append(name)
    return groups


def environment():
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith(("MESA_", "PVRCARBON_", "MTK_", "WATCH_", "LD_PRELOAD"))
    }
    env.update(
        EGL_PLATFORM="surfaceless",
        LIBGL_ALWAYS_SOFTWARE="1",
        LP_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        OPENBLAS_NUM_THREADS="1",
    )
    return env


def command(suite, name, *, display=DISPLAY):
    b = "deqp-" + name.split(".")[0].lower()[5:]
    return [
        suite / b.removeprefix("deqp-") / b,
        "--deqp-case=" + name,
        "--deqp-log-filename=result.qpa",
        *display,
    ]


def disk_use(path):
    total = 0
    for item in path.rglob("*"):
        try:
            total += item.lstat().st_blocks * 512
        except FileNotFoundError:
            pass
    return total


def rss_kib(pid):
    try:
        status = Path(f"/proc/{pid}/status").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return 0
    match = re.search(r"^VmRSS:\s+([0-9]+) kB", status, re.MULTILINE)
    return int(match[1]) if match else 0


LARGE_INDIRECT = "dEQP-GLES31.functional.draw_indirect.compute_interop.large."
INDIRECT_NEGATIVE = {
    "dEQP-GLES31.functional.draw_indirect.negative." + suffix
    for suffix in (
        "command_bad_alignment_1", "command_bad_alignment_2", "command_bad_alignment_3",
        "command_offset_partially_in_buffer", "command_offset_not_in_buffer",
        "command_offset_not_in_buffer_unsigned32_wrap", "command_offset_not_in_buffer_signed32_wrap",
        "client_vertex_attrib_array", "client_command_array", "default_vao",
        "invalid_mode_draw_arrays", "invalid_mode_draw_elements", "invalid_type_draw_elements",
    )
}


def probe_limits(name, logfile):
    """Return per-file, vendor RSS and allocated workspace limits in MiB."""
    # The all-units cube tests upload dozens of mip chains. A single
    # capture can need 89 MiB plus the vendor's staging files.
    if name.startswith("dEQP-GLES3.functional.texture.units."):
        if logfile == "pvr_record.log":
            return 32, 1536, 384
        if logfile == "mtk_record.log":
            return 128, 768, 128
    # Large compute-generated meshes need additional resident memory
    # during vendor capture even when the trace has no vertex payload.
    if name.startswith(LARGE_INDIRECT) and logfile == "pvr_record.log":
        return 32, 1024, 128
    return 32, 768, 128


def invoke(path, cmd, env, timeout, logfile, *, case=""):
    # Limit each isolated probe. Long stress and performance runs can be
    # retried with larger resource budgets. A timeout is never a CTS skip.
    # The vendor maps a large sparse file on startup. Limit allocated space
    # for each job instead of aborting ftruncate() on its logical length.
    file_mib, rss_mib, disk_mib = probe_limits(case, logfile)
    vendor = "PVRCARBON_filename" in env
    # PVR playback reserves ~1.8 GiB of virtual space for a 1000x1000
    # indexed mesh. Preserve the normal limits on all other stages.
    address_mib = 4096 if vendor else 1536
    if not vendor and logfile == "pvr_play.log" and case.startswith(LARGE_INDIRECT):
        address_mib = 2048
    limits = ["--core=0", f"--as={address_mib << 20}"]
    if not vendor:
        limits.append(f"--fsize={file_mib << 20}")
    cmd = ["prlimit", *limits, "--", *cmd]
    try:
        with (path / logfile).open("wb") as out:
            done = subprocess.Popen(
                cmd,
                cwd=path,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=out,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            deadline = time.monotonic() + timeout
            while True:
                try:
                    done.wait(timeout=0.08)
                    break
                except subprocess.TimeoutExpired:
                    if time.monotonic() >= deadline:
                        reason = "Timeout"
                    elif vendor and rss_kib(done.pid) > rss_mib * 1024:
                        reason = "ResidentMemoryLimit"
                    elif disk_use(path) > disk_mib * 1024 * 1024:
                        reason = "StorageLimit"
                    else:
                        continue
                    try:
                        os.killpg(done.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                    done.wait()
                    return reason
    except OSError as exc:
        return "LaunchError " + str(exc)
    return str(done.returncode)


def result(path, expected, rc):
    qpa = path / "result.qpa"
    text = qpa.read_bytes().decode("utf-8", "replace") if qpa.is_file() else ""
    cases = re.findall(r"^#beginTestCaseResult (\S+)", text, re.MULTILINE)
    statuses = re.findall(
        r'<Result StatusCode="([^"]+)">(.*?)</Result>', text, re.DOTALL
    )
    if cases != [expected] or len(statuses) != 1 or "#endTestCaseResult" not in text:
        return ("Timeout" if rc == "Timeout" else "Incomplete"), "process exit " + rc
    status, reason = statuses[0]
    if status == "Pass" and rc != "0":
        return ("Timeout" if rc == "Timeout" else "ProcessError"), "process exit " + rc
    return status, " ".join(reason.split())[:240]


def setup_job(suite, path):
    for v in VERSIONS:
        (path / ("gles" + v)).symlink_to(
            suite / ("gles" + v) / ("gles" + v), target_is_directory=True
        )


def native(args, name, large=False):
    with TemporaryDirectory(dir=args.work) as d:
        path = Path(d)
        setup_job(args.suite, path)
        cmd = command(args.suite, name)
        if large:
            cmd = [
                str(x)
                .replace("width=160", "width=256")
                .replace("height=90", "height=256")
                for x in cmd
            ]
            if ".multisample." in name:
                cmd[-1] += "ms4"
        rc = invoke(path, cmd, environment(), args.timeout, "native.log")
        status, reason = result(path, name, rc)
        if status == "Incomplete":
            reason += (
                " " + (path / "native.log").read_text(errors="replace")[-160:].strip()
            )
        if large:
            return {"name": name, "native256": status, "native256_reason": reason}
        return {"name": name, "native": status, "native_reason": reason}


def first(group, cases):
    if group.endswith(".compute"):
        return next(
            (n for n in cases if n.endswith(".basic.copy_ssbo_single_invocation")),
            cases[0],
        )
    if group.endswith(".primitive_bounding_box"):
        return next((n for n in cases if n.endswith(".clear.full_clear")), cases[0])
    return cases[0]


def widened(args, name):
    return native(args, name, True)


def load(work, stage):
    database = work / (stage + ".jsonl")
    if not database.is_file():
        return {}
    with database.open() as stream:
        return {r["name"]: r for r in map(json.loads, stream)}


def execute(args, stage, names, fn):
    database = args.work / (stage + ".jsonl")
    saved = load(args.work, stage)
    pending = [n for n in names if n not in saved]
    print(stage, len(saved), "completed", len(pending), "pending", flush=True)
    with database.open("a") as f, ThreadPoolExecutor(max_workers=args.jobs) as pool:

        def results():
            for start in range(0, len(pending), 256):
                yield from pool.map(lambda x: fn(args, x), pending[start : start + 256])

        counts = Counter(r.get(stage) for r in saved.values())
        for row in results():
            counts[row.get(stage)] += 1
            saved[row["name"]] = row
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            if len(saved) % 10 == 0:
                print(len(saved), counts, flush=True)
    return saved


def library(filename, symbol):
    so = ctypes.CDLL(filename)
    info = (ctypes.c_void_p * 4)()
    if not ctypes.CDLL(None).dladdr(getattr(so, symbol), ctypes.byref(info)):
        raise RuntimeError("cannot identify " + filename)
    return str(Path(os.fsdecode(ctypes.string_at(info[0]))).resolve())


def observed(path, env, out, direct_gles=False):
    import gles_record

    proxy = path / (out + ".proxy")
    current = gles_record.environment(proxy, path / (out + ".raw"))
    if direct_gles:
        # PowerVR can resolve texture, map and pixel reads directly from libGLESv2.
        # Expose the observer first, then the system GLES for all other calls.
        subprocess.run(
            [
                os.getenv("CC", "cc"),
                "-shared",
                "-Wl,--no-as-needed",
                gles_record.LAYER,
                "-l:libGLESv2.so.2",
                "-o",
                proxy / "libGLESv2.so",
            ],
            check=True,
        )
    return dict(
        env,
        MTK_GLES_RECTS=str(path / (out + ".rects")),
        MTK_GLES_SURFACES=str(path / (out + ".surfaces")),
        **{
            k: current[k]
            for k in ("LD_LIBRARY_PATH", "LD_PRELOAD", "MTK_GLES_EGL", "MTK_GLES_RGBA")
        },
    )


def typed_layout(log):
    """Preserve the ordered byte counts and read rectangles of the GL observer."""
    reads, regions = [], []
    for match in re.finditer(
        r"readback (90d2|92c0|8c2a|8d99|1406|1404|1403|1908|8892|8893|8f36|8f37|88eb|88ec|8c8e|8a11) "
        r"(\d+)(?: (\d+) (\d+) (\d+) (\d+))?", log
    ):
        tag, size, *rect = match.groups()
        reads.append((tag, int(size)))
        if rect[0] is not None:
            regions.append(tuple(map(int, rect)))
        elif tag in ("8d99", "1406", "1404", "1403", "1908"):
            return [], []
    return reads, regions


def vendor_ssbo(path, env, *, rgba8_egl=None):
    # The vendor can resolve glMapBufferRange from either EGL or GLES directly.
    proxy = path / ("watch_rgba8" if rgba8_egl else "watch")
    extra = []
    if rgba8_egl:
        # Keep the typed observer first. Use the same EGL config selection as
        # the swap observer for mixed reads. Otherwise Mesa picks RGB10_A2.
        import gles_record

        extra.append(gles_record.LAYER)
        env = dict(env, MTK_GLES_EGL=rgba8_egl, MTK_GLES_RGBA8="1", MTK_GLES_D24S8="1")
    proxy.mkdir()
    lib = proxy / "libEGL.so"
    subprocess.run(
        [
            os.getenv("CC", "cc"),
            "-O2",
            "-shared",
            "-fPIC",
            Path(__file__).with_name("ssbo.c"),
            "-o",
            lib,
            "-ldl",
            "-Wl,--no-as-needed",
            *extra,
            "-l:libGLESv2.so.2",
            "-l:libEGL.so.1",
        ],
        check=True,
    )
    (proxy / "libGLESv2.so").symlink_to(lib)
    return dict(
        env,
        WATCH_SSBO=str(path / "pvr_play.raw"),
        LD_PRELOAD=str(lib),
        LD_LIBRARY_PATH=f"{proxy}:" + env.get("LD_LIBRARY_PATH", ""),
    )


def tail(path):
    if not path.exists():
        return "missing log"
    lines = path.read_text(errors="replace").splitlines()
    return (lines[-1] if lines else "empty log")[:230]


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


IMAGE_PIXEL_BYTES = {"1908": 4, "1403": 8, "8d99": 16, "1404": 16, "1406": 16}


def image_spans(regions, reads=None):
    """Offsets of packed glReadPixels results within the full readback stream."""
    if reads is None:
        reads = [("1908", 4 * w * h) for _, _, w, h in regions]
    spans = []
    offset = 0
    for tag, size in reads:
        if size <= 0:
            return None
        # Mixed typed reads can contain maps (SSBO, atomic counter, etc.).
        # They advance the byte offset but are never classified as images.
        if tag in IMAGE_PIXEL_BYTES:
            if len(spans) >= len(regions):
                return None
            _, _, w, h = regions[len(spans)]
            if w <= 0 or h <= 0 or w * h * IMAGE_PIXEL_BYTES[tag] != size:
                return None
            spans.append((offset, offset + size))
        offset += size
    return spans if len(spans) == len(regions) else None


def image_hashes(raw, spans):
    pixels = memoryview(raw)
    return [hashlib.sha256(pixels[start:end]).hexdigest() for start, end in spans]


def direct_regions_match(expected, actual, sources, targets):
    """Require every read to come from the same sized and formatted attachment."""
    if not expected or actual != expected or targets != sources or len(sources) != len(expected):
        return False
    for rect, source in zip(expected, sources):
        if len(rect) != 4 or len(source) != 4:
            return False
        x, y, w, h = rect
        read, width, height, fmt = source
        if not (
            read == 1 and fmt in (0x1908, 0x80E1)
            and 0 <= x < x + w <= width <= 4096
            and 0 <= y < y + h <= height <= 4096
        ):
            return False
    return True


def replay_regions(raw, expected, actual, sources, targets):
    """Reconstruct native read rectangles from verified whole swap observations."""
    if not expected or not (len(expected) == len(actual) == len(sources) == len(targets)):
        return None
    pos = 0
    regions = bytearray()
    for rect, observed_rect, source, target in zip(expected, actual, sources, targets):
        if any(len(r) != 4 for r in (rect, observed_rect, source, target)):
            return None
        x, y, w, h = rect
        read, width, height, fmt = source
        if not (
            read == 1 and fmt in (0x1908, 0x80E1)
            and 0 <= x < x + w <= width <= 4096
            and 0 <= y < y + h <= height <= 4096
            and target == (0, width, height, fmt)
            and observed_rect == (0, 0, width, height)
        ):
            return None
        end = pos + 4 * width * height
        if end > len(raw):
            return None
        for dy in range(h):
            start = pos + 4 * ((y + dy) * width + x)
            regions.extend(raw[start : start + 4 * w])
        pos = end
    return regions if pos == len(raw) else None


def read_layout(path):
    if not path.is_file():
        return []
    try:
        return [tuple(map(int, line.split())) for line in path.read_text().splitlines()]
    except ValueError:
        return []


def feedback_layout(raw):
    """Validate ordered (offset, length, bytes) records from GL read maps."""
    layout = []
    pos = 0
    while pos < len(raw):
        if len(raw) - pos < 16:
            return None
        offset, size = struct.unpack_from("<QQ", raw, pos)
        pos += 16
        if not size or size > len(raw) - pos:
            return None
        layout.append((offset, size))
        pos += size
    return layout or None


def check_feedback(path, row):
    """A matching framebuffer alone cannot establish transform feedback."""
    reference = None
    for stage, direction in (
        ("observed", None),
        ("mtk_play", "pvr_to_mtk"),
        ("mtk_record", "mtk_to_pvr"),
        ("pvr_play", "mtk_to_pvr"),
    ):
        file = path / (stage + ".tf")
        raw = file.read_bytes() if file.is_file() else b""
        layout = feedback_layout(raw)
        if layout:
            row[stage + "_tf_sha256"] = hashlib.sha256(raw).hexdigest()
        if direction is None:
            if layout:
                reference = raw
                row["tf_maps"] = len(layout)
                row["tf_bytes"] = sum(size for _, size in layout)
            continue
        if row[direction] != "Match":
            continue
        if reference is None or not layout:
            row[direction] = "MissingFeedbackReadback"
        elif raw != reference:
            row[direction] = "FeedbackMismatch"
        if row[direction] != "Match":
            row[stage + "_tf_result"] = row[direction]


BUFFER_READ_PREFIX = "dEQP-GLES3.functional.buffer.map.read."
BUFFER_WRITE_READ_PREFIX = "dEQP-GLES3.functional.buffer.map.write.map_read."
BUFFER_READ_WRITE_PREFIX = "dEQP-GLES3.functional.buffer.map.read_write.map_read."
BUFFER_USAGES = {
    f"{frequency}_{direction}": base + i
    for frequency, base in (("stream", 0x88E0), ("static", 0x88E4), ("dynamic", 0x88E8))
    for i, direction in enumerate(("draw", "read", "copy"))
}


def buffer_read_map(name):
    """Expected final read-only mapping, independent of the upload method."""
    if name.startswith(BUFFER_WRITE_READ_PREFIX):
        mode, suffix = "map_read", name[len(BUFFER_WRITE_READ_PREFIX):]
    elif name.startswith(BUFFER_READ_WRITE_PREFIX):
        mode, suffix = "map_read", name[len(BUFFER_READ_WRITE_PREFIX):]
    elif name.startswith(BUFFER_READ_PREFIX):
        mode, _, suffix = name[len(BUFFER_READ_PREFIX):].partition(".")
        if mode not in ("map_write", "sub_data", "usage_hints"):
            return None
    else:
        return None
    if mode == "usage_hints":
        fields = suffix.rsplit("_", 2)
        if len(fields) != 3 or "_".join(fields[1:]) not in BUFFER_USAGES:
            return None
        target, extent = fields[0], "full"
    else:
        target, _, extent = suffix.rpartition("_")
    tag = {
        "array": "8892", "element_array": "8893", "copy_read": "8f36", "copy_write": "8f37",
        "pixel_pack": "88eb", "pixel_unpack": "88ec", "transform_feedback": "8c8e", "uniform": "8a11",
    }.get(target)
    if tag and extent in ("full", "partial"):
        # In both map_read groups the suffix describes the upload. The final
        # read covers the untouched prefix and suffix as well.
        offset, size = ("0", "1019") if extent == "full" or mode == "map_read" else ("17", "501")
        return tag, offset, size, "1"
    return None


def buffer_map_sequence(name):
    read = buffer_read_map(name)
    if not read:
        return []
    if name.startswith((BUFFER_WRITE_READ_PREFIX, BUFFER_READ_WRITE_PREFIX)):
        start, count = ("17", "501") if name.endswith("_partial") else ("0", "1019")
        if name.startswith(BUFFER_READ_WRITE_PREFIX):
            return [read, (read[0], start, count, "3"), read]
        return [(read[0], start, count, "2"), read]
    if name.startswith(BUFFER_READ_PREFIX + "map_write."):
        return [(read[0], "0", "1019", "2"), read]
    return [read]


def buffer_map_reads(name):
    # In read_write.map_read dEQP checks the entire store before and after
    # a read-modify-write. Only the two pure reads are output ranges.
    return [(tag, int(length)) for tag, _, length, access in buffer_map_sequence(name) if access == "1"]


def cross_environment(name):
    env = environment()
    if re.fullmatch(r"dEQP-GLES2\.functional\.state_query\.texture\.texture_(2d|cube_map)_texture_"
                    r"(wrap_[st]|(mag|min)_filter)_gettexparameter[if]", name):
        env["MTK_GLES_TEXTURE_QUERY"] = "1"
    if re.fullmatch(r"dEQP-GLES2\.functional\.state_query\.rbo\.renderbuffer_"
                    r"(size|internal_format|component_size_(color|depth))", name):
        env["MTK_GLES_RBO_QUERY"] = "1"
    if re.fullmatch(r"dEQP-GLES2\.functional\.state_query\.shader\.current_vertex_attrib_"
                    r"(initial|float|float_to_int)", name):
        env["MTK_GLES_ATTRIB_QUERY"] = "1"
    # GLES3 indexed blend and color-mask tests check EXT_draw_buffers_indexed
    # before querying state, even when the entry points are available in core.
    indexed_draw_buffer = re.fullmatch(
        r"dEQP-GLES3\.functional\.state_query\.indexed\.(?:blend_isenabledi|"
        r"(?:color_mask|blend_func|blend_equation(?:_advanced)?)_getinteger(?:64)?i_v)", name
    )
    # Hiding either extension family lowers Mesa to GLSL ES 3.10.
    # These groups compile #version 320 es shaders or check the actual
    # Android Extension Pack, including both of the hidden EXT names.
    if not indexed_draw_buffer and not name.startswith((
        "dEQP-GLES31.functional.shaders.", "dEQP-GLES31.functional.tessellation.",
        "dEQP-GLES31.functional.image_load_store.",
        "dEQP-GLES31.functional.synchronization.",
        "dEQP-GLES31.functional.geometry_shading.",
        "dEQP-GLES31.functional.tessellation_geometry_interaction.",
        "dEQP-GLES31.functional.sample_shading.",
        "dEQP-GLES31.functional.separate_shader.validation.es32.",
        "dEQP-GLES31.functional.fbo.color.texcubearray.",
        "dEQP-GLES31.functional.texture.format.",
        "dEQP-GLES31.functional.texture.gather.",
        "dEQP-GLES31.functional.texture.texture_buffer.",
        "dEQP-GLES31.functional.program_interface_query.",
        "dEQP-GLES31.functional.android_extension_pack.",
        "dEQP-GLES31.functional.copy_image.",
        "dEQP-GLES31.functional.blend_equation_advanced.",
        "dEQP-GLES31.functional.state_query.indexed.blend_",
    )) and not any(
        x in name for x in (".primitive_bounding_box.", ".draw_buffers_indexed.")
    ):
        env["MESA_EXTENSION_OVERRIDE"] = (
            "-GL_OES_draw_buffers_indexed -GL_EXT_draw_buffers_indexed "
            "-GL_EXT_primitive_bounding_box -GL_OES_primitive_bounding_box"
        )
    if name.startswith("dEQP-GLES31.functional.compute."):
        env["MESA_GLES_VERSION_OVERRIDE"] = "3.1"
    state = re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                         r"\.state\.([a-z0-9_]+)", name)
    if state:
        env["MTK_GLES_STATE_PROBE"] = state[2]
        # Program queries require a successful GLSL ES 3.20 link. Masking
        # extensions here also changes Mesa's indexed capability errors.
        if state[2].startswith(("get_uniform", "get_nuniform", "get_active")):
            env.pop("MESA_EXTENSION_OVERRIDE", None)
    # These negative cases also compile GLSL ES 3.20. With the extensions
    # hidden even valid shaders fail, and bad shaders can fail for the wrong reason.
    # The same override also crashes Mesa on uncached SSBO interface links.
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.(shader_directive\.(primitive_bounding_box|accessing_bounding_box_type)"
                    r"|precise\.precise_as_(variable_name|function_name|function_argument)"
                    r"|ssbo_block\.(ssbo_block_interface_matching|ssbo_using_shared_qualifier)_tests"
                    r"|shader_storage\.block_number_limits|(advanced_blend|tessellation|compute)\.[a-z_]+)", name):
        env.pop("MESA_EXTENSION_OVERRIDE", None)
    # Mesa can crash on the first mixed compute/vertex link if either
    # extension family is hidden, even without a recorder. Keep the native
    # context so dEQP can check all six expected link failures.
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.shader\.link_compute_shader", name):
        env.pop("MESA_EXTENSION_OVERRIDE", None)
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.fragment\.(scissor|depth_func|viewport|stencil_(func|op)(_separate)?|stencil_mask_separate"
                    r"|blend_(equation|func)(_separate)?i?|cull_face|front_face|line_width"
                    r"|(gen|delete)_queries|(begin|end)_query|fence_sync|wait_sync|client_wait_sync|delete_sync)", name):
        env["MTK_GLES_FRAGMENT_PROBE"] = "1"
        # Otherwise Mesa reports INVALID_OPERATION before checking the
        # invalid factor or draw buffer index in these two negative tests.
        if name.endswith((".blend_funci", ".blend_func_separatei")):
            env.pop("MESA_EXTENSION_OVERRIDE", None)
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.vertex_array\.(vertex_attrib(fv?|i4v?|_(i_)?(pointer|format)|_divisor)"
                    r"|(enable|disable)_vertex_attrib_array|(gen|delete)_vertex_arrays|bind_vertex_array"
                    r"|draw_((arrays|elements)(_instanced)?|range_elements)(_invalid_program|_incomplete_primitive)?"
                    r"|draw_(elements(_instanced)?|range_elements)_base_vertex(_primitive_mode_mismatch)?)", name):
        draw = ".vertex_array.draw_" in name
        env["MTK_GLES_VERTEX_PROBE"] = "2" if draw else "1"
        # The geometry tests require GLSL ES 3.20, even for a rejected draw.
        if draw:
            env.pop("MESA_EXTENSION_OVERRIDE", None)
    if buffer_read_map(name):
        env["MTK_GLES_BUFFER_READ"] = "1"
        if name.startswith((BUFFER_WRITE_READ_PREFIX, BUFFER_READ_WRITE_PREFIX)):
            env["MTK_GLES_BUFFER_USAGE"] = str(BUFFER_USAGES["static_draw"])
            mode = "map_read_write" if name.startswith(BUFFER_READ_WRITE_PREFIX) else "map_write"
            env["MTK_GLES_BUFFER_UPLOAD"] = mode + ("_partial" if name.endswith("_partial") else "")
        elif name.startswith(BUFFER_READ_PREFIX + "map_write."):
            env["MTK_GLES_BUFFER_UPLOAD"] = "map_write"
        elif name.startswith(BUFFER_READ_PREFIX + "usage_hints."):
            usage = "_".join(name.rsplit("_", 2)[1:])
            env["MTK_GLES_BUFFER_USAGE"] = str(BUFFER_USAGES[usage])
    if (name.startswith("dEQP-GLES31.functional.debug.negative_coverage.")
            and name.endswith((".buffer.blit_framebuffer", ".buffer.blit_framebuffer_multisample"))):
        env["MTK_GLES_BLIT_PROBE"] = "1"
    if (name.startswith("dEQP-GLES31.functional.debug.negative_coverage.")
            and name.endswith(".buffer.copy_image_sub_data")):
        env["MTK_GLES_COPY_PROBE"] = "1"
    if (name.startswith("dEQP-GLES31.functional.debug.negative_coverage.")
            and name.endswith(".texture.generatemipmap")):
        env["MTK_GLES_MIPMAP_PROBE"] = "1"
    if name.startswith("dEQP-GLES31.functional.geometry_shading.negative.type_"):
        env["MTK_GLES_GEOMETRY_PROBE"] = "1"
    if name in INDIRECT_NEGATIVE:
        env["MTK_GLES_INDIRECT_PROBE"] = "1"
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.shader\.(create_shader|shader_source|compile_shader|delete_shader|shader_binary"
                    r"|attach_shader|detach_shader|link_program|use_program|delete_program|validate_program"
                    r"|bind_attrib_location|uniform_block_binding"
                    r"|get_program_binary|program_binary|program_parameteri|gen_samplers|bind_sampler|delete_samplers"
                    r"|get_sampler_parameter(iv|fv|Iiv|Iuiv)|(sampler_parameter|srgb_decode_samplerparameter)"
                    r"(i|iv|f|fv|Iiv|Iuiv))", name):
        env["MTK_GLES_SHADER_PROBE"] = "1"
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.shader\.get_(attrib|uniform)_location", name):
        env["MTK_GLES_SHADER_PROBE"] = env["MTK_GLES_LOCATION_PROBE"] = "1"
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.shader\.uniform(?:(?:f|i|ui|fv|iv|uiv|_matrixfv)_"
                    r"(?:invalid_program|incompatible_type|invalid_location)|(?:fv|iv|uiv|_matrixfv)_invalid_count)",
                    name):
        env["MTK_GLES_UNIFORM_PROBE"] = "1"
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.shader\.((gen|delete)_transform_feedbacks|(begin|end|bind|pause|resume)_transform_feedback"
                    r"|get_transform_feedback_varying|transform_feedback_varyings)", name):
        env["MTK_GLES_SHADER_PROBE"] = env["MTK_GLES_FEEDBACK_PROBE"] = "1"
    if name.startswith("dEQP-GLES31.functional.debug.negative_coverage.") and ".texture." in name:
        # Keep the native ES 3.2 cube-array target. Dropping to 3.1 rejects
        # the target before the driver can validate the ETC2 image size.
        if name.endswith(".texture.compressedteximage3d_invalid_width_height"):
            env.pop("MESA_EXTENSION_OVERRIDE", None)
        api = name.rsplit(".", 1)[-1].split("_", 1)[0]
        if api in ("compressedtexsubimage2d", "compressedteximage3d", "compressedtexsubimage3d",
                   "teximage3d", "texsubimage3d", "copyteximage2d", "copytexsubimage2d",
                   "copytexsubimage3d", "texstorage2d", "texstorage3d"):
            env["MTK_GLES_TEXTURE_PROBE"] = api
    if re.fullmatch(r"dEQP-GLES31\.functional\.debug\.negative_coverage\.(callbacks|log|get_error)"
                    r"\.texture\.(srgb_decode_)?texparameter(i|f|iv|fv|Iiv|Iuiv)", name):
        env["MTK_GLES_TEXPARAM_PROBE"] = "1"
    return env


def flush_control(path):
    # Compare the actual dEQP calls and messages, without timestamps or map addresses.
    text = (path / "result.qpa").read_text(errors="replace")
    return [line.strip() for line in text.splitlines() if "<Text>glFlushMappedBufferRange(" in line
            or "<Text>Driver says:" in line]


def cross(args, name):
    # An absent readback, a capability query, or a successful exit by itself
    # cannot demonstrate a matching image.
    row = {
        "name": name,
        "cross": "NotVerified",
        "pvr_to_mtk": "NotRun",
        "mtk_to_pvr": "NotRun",
    }
    with TemporaryDirectory(dir=args.work) as d:
        path = Path(d)
        setup_job(args.suite, path)
        env = cross_environment(name)
        display = case_display(name)
        if display != DISPLAY:
            row["display"] = display
        cmd = command(args.suite, name, display=display)
        tool = ROOT / "MTKCarbon"
        pvr = args.pvr
        feedback = name.startswith("dEQP-GLES3.functional.transform_feedback.")
        buffer_read = buffer_read_map(name)
        state_maps = name.startswith((
            "dEQP-GLES3.functional.state_query.buffer_object.buffer_access_flags_",
            "dEQP-GLES3.functional.state_query.buffer_object.buffer_mapped_",
            "dEQP-GLES3.functional.state_query.buffer_object.buffer_map_offset_length_",
        ))
        if state_maps:
            env["MTK_GLES_STATE_MAPS"] = "1"
        format_probe = (name.startswith("dEQP-GLES31.functional.debug.negative_coverage.") and
                        name.endswith(".buffer.read_pixels_format_mismatch"))
        if format_probe:
            env["MTK_GLES_FORMAT_PROBE"] = "1"
        direct_read = format_probe or name.startswith((
            "dEQP-GLES3.functional.multisample.",
            "dEQP-GLES3.functional.read_pixels.",
        ))

        # glBufferData(NULL) followed by a read map sets up an illegal update.
        # Compare this control separately from any rendered or computed result.
        debug_map = (name.startswith("dEQP-GLES31.functional.debug.negative_coverage.") and
                     name.endswith((".buffer.buffer_sub_data", ".buffer.copy_buffer_sub_data")))
        map_stages = ("observed", "mtk_play", "mtk_record")

        def run(stage, command, variables):
            if debug_map and stage in map_stages:
                variables = dict(variables, MTK_GLES_DEBUG_MAP=str(path / (stage + ".map")))
            if feedback and stage in ("observed", "mtk_play", "mtk_record", "pvr_play"):
                variables = dict(variables, MTK_GLES_TF=str(path / (stage + ".tf")))
            return invoke(path, command, variables, args.timeout, stage + ".log", case=name)

        def program(stage, command, variables):
            (path / "result.qpa").unlink(missing_ok=True)
            rc = run(stage, command, variables)
            status, reason = result(path, name, rc)
            row[stage] = status
            if status != "Pass":
                row[stage + "_reason"] = reason + " " + tail(path / (stage + ".log"))
            return status

        def data(label):
            raw = path / (label + ".raw")
            if not raw.is_file() or not raw.stat().st_size:
                return None
            row[label + "_sha256"] = digest(raw)
            return raw

        def compare(file):
            if not ref or not file:
                return "NoOutput"
            if not verified_size or file.stat().st_size != ref.stat().st_size:
                return "WrongLength"
            expected_rects = row.get("typed_rectangles", row.get("rectangles"))
            if expected_rects and file.stem in ("mtk_play", "mtk_live"):
                layout = file.with_suffix(".rects")
                actual = (
                    [
                        tuple(map(int, line.split()))
                        for line in layout.read_text().splitlines()
                    ]
                    if layout.exists()
                    else []
                )
                row[file.stem + "_rectangles"] = actual
                if actual != expected_rects:
                    return "WrongRegion"
            raw = file.read_bytes()
            if spans and file.stem != "pvr_play_pbo":
                # The full swap and a cropped native rectangle have different
                # hashes. Compare only the verified native region here.
                stage = "pvr_play" if file.stem == "pvr_play_regions" else file.stem
                hashes = row["image_sha256"]
                hashes[stage] = image_hashes(raw, spans)
                if hashes[stage] != hashes["reference"]:
                    return "Mismatch"
            return "Match" if raw == ref.read_bytes() else "Mismatch"

        formats = path / "reference.formats"
        observer = observed(path, env, "reference")
        observer["MTK_GLES_FORMATS"] = str(formats)
        status = program("observed", cmd, observer)
        ref = data("reference") if status == "Pass" else None
        total = ref.stat().st_size if ref else 0
        # A typed read can also contain a multiple of 57,600 bytes. Require
        # image metadata before classifying an output as normalized RGBA8.
        frame_count = 0
        regions = []
        rects = path / "reference.rects"
        if rects.is_file():
            shapes = [
                tuple(map(int, line.split())) for line in rects.read_text().splitlines()
            ]
            regions = shapes
            if sum(w * h * 4 for x, y, w, h in shapes) == total and total:
                frame_count = len(shapes)
                if direct_read or any(r != (0, 0, 160, 90) for r in shapes):
                    row["rectangles"] = shapes
            else:
                frame_count = 0
        if frame_count and formats.is_file():
            layouts = formats.read_text().splitlines()
            if any(v.endswith(" texture2d") for v in layouts):
                row["texture_2d"] = True
                layouts = [v.removesuffix(" texture2d") for v in layouts]
            if format_probe and layouts == ["1908", "80e1"] and regions == [(0, 0, 1, 1)] * 2:
                row["read_format"] = "RGBA8+BGRA8"
            elif layouts == ["80e1"] * frame_count:
                row["read_format"] = "BGRA8"
            elif layouts != ["1908"] * frame_count:
                row.update(cross="UnsupportedReadFormat", pvr_record="NotRun", mtk_record="NotRun")
                return row
        row["images"] = frame_count
        playback = None
        count = frame_count
        typed_pbo = not frame_count and name.startswith("dEQP-GLES3.functional.pbo.renderbuffer.")
        if total and not frame_count:
            # Determine typed output boundaries with an independent observer.
            # The application's QPA and the entire byte sequence must also agree.
            playback = vendor_ssbo(path, env)
            if state_maps:
                playback["WATCH_STATE_MAPS"] = "1"
            if buffer_read:
                playback["WATCH_BUFFER_READ"] = "1"
            if formats.is_file():
                playback["WATCH_RGBA8"] = "1"
            extra = dict(playback, WATCH_SSBO=str(path / "typed.raw"))
            if typed_pbo:
                extra["WATCH_PACK"] = str(path / "native_pbo.raw")
                playback["WATCH_PACK"] = str(path / "pvr_play_pbo.raw")
            status = program("typed_observer", cmd, extra)
            log = (path / "typed_observer.log").read_text(errors="replace")
            shapes, typed_regions = typed_layout(log)
            texture_reads = [(tag, n) for tag, n in shapes if tag == "8c2a"]
            if state_maps or buffer_read or texture_reads:
                map_pattern = r"mapped ([0-9a-f]+) (\d+) (\d+) ([0-9a-f]+)"
                access = re.findall(map_pattern, log)
                row["native_maps"] = access
                if texture_reads and [(tag, int(n), flag) for tag, _, n, flag in access] != [
                    (tag, n, "1") for tag, n in texture_reads
                ]:
                    shapes = []
            if buffer_read:
                if access != buffer_map_sequence(name) or shapes != buffer_map_reads(name):
                    shapes = []
            if state_maps:
                # glBufferData(NULL) has undefined initial contents. Require
                # the full sequence of actual GL access flags as well as bytes.
                expected_maps = [(tag, 16) for tag in ("8892", "8f36", "8c8e", "8a11")]
                if (shapes != expected_maps or len(access) != 68
                        or [(t, int(n)) for t, x, n, a in access if a == "1"] != expected_maps):
                    shapes = []
            typed = data("typed")
            mapped = data("native_pbo") if typed_pbo else None
            if (
                status == "Pass"
                and typed
                and typed.read_bytes() == ref.read_bytes()
                and (not typed_pbo or (mapped and mapped.read_bytes() == ref.read_bytes()))
                and sum(n for _, n in shapes) == total
                and typed_regions == regions
            ):
                count = len(shapes)
                row["reads"] = shapes
                if typed_regions:
                    row["typed_rectangles"] = typed_regions
                for tag, label in (
                    ("90d2", "ssbo"),
                    ("92c0", "atomic"),
                    ("8c2a", "texture_buffer"),
                    ("8d99", "rgba32ui"),
                    ("1406", "rgba32f"),
                    ("1404", "rgba32i"),
                    ("1403", "rgba16"),
                    ("1908", "rgba8"),
                ):
                    row[label + "_bytes"] = sum(n for kind, n in shapes if kind == tag)
                if row["rgba8_bytes"]:
                    # Only vendor playback needs this. The independent native
                    # control above must use the application's own EGL config.
                    playback = vendor_ssbo(path, playback, rgba8_egl=args.egl)
        verified_size = count > 0 and (not buffer_read or bool(row.get("reads")))
        spans = image_spans(regions, row.get("reads")) if verified_size else []
        if spans is None:
            verified_size = False
        elif spans:
            row["image_sha256"] = {"reference": image_hashes(ref.read_bytes(), spans)}
        flush_probe = not ref and row["observed"] == "Pass" and name in {
            f"dEQP-GLES31.functional.debug.negative_coverage.{mode}.buffer.flush_mapped_buffer_range"
            for mode in ("callbacks", "log", "get_error")
        }
        official = path / "pvr.pvrcbn"
        # Preserve the host's SSBO alignment. The recorder's portable default
        # can change the application's buffer layout and readback length.
        row["pvr_align_recommended"] = False
        settings = dict(
            env,
            PVRCARBON_filename=str(official),
            PVRCARBON_align_recommended="false",
            PVRCARBON_compress_bundle="none",
            PVRCARBON_frame_grab_enable="false",
            PVRCARBON_host_library_egl=args.egl,
            PVRCARBON_host_library_glesv2=args.gles,
            LD_LIBRARY_PATH=str(pvr / "Recorder/GLES/Linux_x86_64")
            + ":"
            + env.get("LD_LIBRARY_PATH", ""),
        )
        if name.startswith((
            "dEQP-GLES3.functional.shader_api.program_binary.",
            "dEQP-GLES3.functional.state_query.integers.num_extensions_",
            "dEQP-GLES3.functional.state_query.integers.program_binary_formats_",
            "dEQP-GLES3.functional.state_query.string.extensions",
        )):
            # PVR's default removes GL_OES_get_program_binary as well as
            # Mesa's binary format. Keep both queries consistent with native.
            settings["PVRCARBON_disable_binary_shaders"] = "false"
            row["pvr_disable_binary_shaders"] = False
        null_probe = None
        if name.startswith("dEQP-GLES31.functional.debug.negative_coverage.") and ".buffer." in name:
            null_probe = {
                "draw_buffers": ("glDrawBuffers", 1),
                "invalidate_framebuffer": ("glInvalidateFramebuffer", 1),
                "invalidate_sub_framebuffer": ("glInvalidateSubFramebuffer", 4),
            }.get(name.rsplit(".", 1)[-1])
        feedback_probe = env.get("MTK_GLES_FEEDBACK_PROBE") == "1"
        query_probe = env.get("MTK_GLES_FRAGMENT_PROBE") == "1" and name.endswith(".fragment.delete_queries")
        if query_probe:
            null_probe = ("glDeleteQueries", 1)
        if feedback_probe:
            null_probe = {
                "delete_transform_feedbacks": ("glDeleteTransformFeedbacks", 1),
                "transform_feedback_varyings": ("glTransformFeedbackVaryings", 2),
            }.get(name.rsplit(".", 1)[-1])
        index_probe = env.get("MTK_GLES_VERTEX_PROBE") == "2" and name.endswith((
            ".vertex_array.draw_elements_instanced", ".vertex_array.draw_elements_instanced_invalid_program",
            ".vertex_array.draw_elements_instanced_incomplete_primitive",
            ".vertex_array.draw_elements_instanced_base_vertex",
        ))
        if null_probe or index_probe:
            # Only PVRCarbon sees the substitute arrays. It reads unused
            # indices even when instanceCount is negative, and cannot record
            # non-null arrays for an invalid size in the other probes.
            if index_probe:
                source = "gles_unused_indices.c"
            else:
                source = "gles_feedback_arrays.c" if feedback_probe or query_probe else "gles_draw_buffers.c"
            proxy = path / "draw_buffers"
            proxy.mkdir()
            lib = proxy / "libEGL.so"
            subprocess.run([
                os.getenv("CC", "cc"), "-O2", "-shared", "-fPIC", "-Wl,-Bsymbolic",
                Path(__file__).with_name(source), "-o", lib,
                "-ldl", "-Wl,--no-as-needed", "-l:libGLESv2.so.2", "-l:libEGL.so.1",
            ], check=True)
            (proxy / "libGLESv2.so").symlink_to(lib)
            settings.update(LD_PRELOAD=str(lib), LD_LIBRARY_PATH=f"{proxy}:" + settings["LD_LIBRARY_PATH"])
            if index_probe:
                row["pvr_zero_unused_indices"] = True
            elif query_probe:
                row["pvr_null_unused_query_array"] = True
            elif feedback_probe:
                row["pvr_null_unused_feedback_arrays"] = null_probe[1]
            elif null_probe[0] == "glDrawBuffers":
                row["pvr_null_unused_draw_buffer_array"] = True
            else:
                row["pvr_null_unused_attachment_array"] = True
        if flush_probe:
            # The signed -1 argument produces an invalid vendor data sidecar.
            # Replay only the unbundled calls under the strict no-output probe.
            native_flush = flush_control(path)
            settings["PVRCARBON_bundle_parts"] = "false"
        status = program("pvr_record", cmd, settings)
        if status == "Pass" and index_probe:
            log = (path / "pvr_record.log").read_text(errors="replace")
            api = "glDrawElementsInstanced" + ("BaseVertexOES" if name.endswith("_base_vertex") else "")
            mode = 4 if name.endswith("_incomplete_primitive") else 0
            marker = "GLES debug probe: zeroed unused indices"
            if log.count(marker) != 1 or f"{marker} {api} mode={mode}" not in log.splitlines():
                status = row["pvr_record"] = "UnverifiedBufferProbe"
        if status == "Pass" and null_probe:
            api, expected_count = null_probe
            log = (path / "pvr_record.log").read_text(errors="replace")
            if api == "glTransformFeedbackVaryings":
                counts = re.findall(r"glTransformFeedbackVaryings\((-?\d+)\) unused array set to NULL", log)
                verified = len(counts) == 2 and counts[0] == "-1" and int(counts[1]) >= 5
            else:
                verified = log.count(f"{api}(-1) unused array set to NULL") == expected_count
            if not verified or log.count("unused array set to NULL") != expected_count:
                status = row["pvr_record"] = "UnverifiedBufferProbe"
        if flush_probe and status == "Pass":
            calls = path / "pvr.0000.parts" / "0.calls.pvrcbn.part"
            if (not calls.is_file() or list(path.glob("pvr.*.parts/*.calls.pvrcbn.part")) != [calls]
                    or flush_control(path) != native_flush
                    or sum("<Text>glFlushMappedBufferRange(" in v for v in native_flush) != 9):
                row["pvr_to_mtk"] = "FlushControlMismatch"
            else:
                row["pvr_calls_bytes"] = calls.stat().st_size
                row["pvr_calls_only"] = True
                probe = [sys.executable, ROOT / "tests/gles_flush_probe.py", calls]
                if ".log.buffer." in name:
                    probe.append("--log")
                rc = run("mtk_play", probe, env)
                if rc == "0":
                    row["pvr_to_mtk"] = "MissingReplayReadback"
                    row["verified_failed_flushes"] = 9
                else:
                    row["pvr_to_mtk"] = "ReplayError" if rc != "Timeout" else rc
                    row["mtk_play_reason"] = tail(path / "mtk_play.log")
        elif status == "Pass" and official.is_file() and official.stat().st_size:
            row["pvr_bytes"] = official.stat().st_size
            command_line = [
                tool,
                "play",
                official,
                "--profile",
                "gles",
                "--frames",
                str(count or 1),
                "-o",
                path / "mtk_play.raw",
            ]
            rc = run(
                "mtk_play",
                command_line,
                dict(env, MTK_GLES_RECTS=str(path / "mtk_play.rects")),
            )
            if rc == "0":
                row["pvr_to_mtk"] = compare(data("mtk_play"))
            else:
                row["pvr_to_mtk"] = "ReplayError" if rc != "Timeout" else rc
                row["mtk_play_reason"] = tail(path / "mtk_play.log")
        else:
            row["pvr_to_mtk"] = "CaptureError"
        # Free vendor staging files before producing another capture.
        official.unlink(missing_ok=True)
        for directory in path.glob("pvr.*.parts"):
            if directory.is_dir():
                shutil.rmtree(directory)
        mtk = path / "mtk.pvrcbn"
        status = program(
            "mtk_record",
            [
                tool,
                "record",
                "--profile",
                "gles",
                "--frames",
                str(count or 1),
                "--rgba",
                path / "mtk_live.raw",
                "-o",
                mtk,
                "--",
                *cmd,
            ],
            dict(env, MTK_GLES_RECTS=str(path / "mtk_live.rects")),
        )
        if status == "Pass" and mtk.is_file() and mtk.stat().st_size:
            row["mtk_bytes"] = mtk.stat().st_size
            live = compare(data("mtk_live"))
            row["live"] = live
            rc = run(
                "pvr_play",
                [pvr / "Player/Linux_x86_64/PVRCarbonPlayer", "--offscreen", mtk],
                playback
                or dict(
                    observed(
                        path, env, "pvr_play",
                        direct_read or feedback or row.get("texture_2d", False),
                    ),
                    MTK_GLES_RGBA8="1",
                    MTK_GLES_D24S8="1",
                    **(
                        {"MTK_GLES_SWAP_BGRA": "1"}
                        if row.get("read_format") == "BGRA8"
                        else {}
                    ),
                ),
            )
            log = (path / "pvr_play.log").read_text(errors="replace")
            if (
                rc == "0"
                and "File loading has finished (0 errors" in log
                and "PVRCarbon|Finished" in log
                and "PVRCarbon|ERROR:" not in log
            ):
                output = data("pvr_play")
                if output and "rectangles" in row:
                    actual = read_layout(path / "pvr_play.rects")
                    row["pvr_play_rectangles"] = actual
                    if direct_read:
                        # Check the actual client read, including the source extent.
                        sources = read_layout(path / "reference.surfaces")
                        targets = read_layout(path / "pvr_play.surfaces")
                        row["reference_surfaces"] = sources
                        row["pvr_play_surfaces"] = targets
                        if not direct_regions_match(row["rectangles"], actual, sources, targets):
                            output = None
                    elif actual != row["rectangles"]:
                        # PVR can omit glReadPixels. Verify the source of each
                        # swap frame before extracting the native rectangle.
                        sources = read_layout(path / "reference.surfaces")
                        targets = read_layout(path / "pvr_play.surfaces")
                        row["reference_surfaces"] = sources
                        row["pvr_play_surfaces"] = targets
                        regions = replay_regions(
                            output.read_bytes(), row["rectangles"], actual, sources, targets
                        )
                        if regions is None:
                            output = None
                        else:
                            row["pvr_play_full_sha256"] = row.pop("pvr_play_sha256")
                            output = path / "pvr_play_regions.raw"
                            output.write_bytes(regions)
                            row["pvr_play_sha256"] = digest(output)
                replay = compare(output)
                row["mtk_to_pvr"] = replay if live == "Match" else live
                if "reads" in row:
                    shapes, regions = typed_layout(log)
                    row["pvr_play_reads"] = shapes
                    if state_maps or buffer_read or texture_reads:
                        row["pvr_play_maps"] = re.findall(map_pattern, log)
                        if row["pvr_play_maps"] != row["native_maps"]:
                            row["mtk_to_pvr"] = "WrongMapState"
                    if typed_pbo:
                        packed = compare(data("pvr_play_pbo"))
                        if packed != "Match":
                            row["mtk_to_pvr"] = "PBO" + packed
                    if regions:
                        row["pvr_play_rectangles"] = regions
                    if shapes != row["reads"] or regions != row.get(
                        "typed_rectangles", []
                    ):
                        row.get("image_sha256", {}).pop("pvr_play", None)
                        row["mtk_to_pvr"] = "WrongReadLayout"
            else:
                row["mtk_to_pvr"] = "ReplayError" if rc != "Timeout" else rc
                row["pvr_play_reason"] = tail(path / "pvr_play.log")
        else:
            row["mtk_to_pvr"] = "CaptureError"
        if flush_probe and (status not in ("Pass", "ProcessError") or flush_control(path) != native_flush):
            row["mtk_to_pvr"] = "FlushControlMismatch"
        if debug_map:
            controls = [path / (stage + ".map") for stage in map_stages]
            expected_size = 8 if name.endswith(".buffer.copy_buffer_sub_data") else 5
            if (all(p.is_file() and p.stat().st_size == expected_size for p in controls)
                    and len({p.read_bytes() for p in controls}) == 1):
                row["debug_map_control_sha256"] = digest(controls[0])
            else:
                row["pvr_to_mtk"] = "DebugMapControlMismatch"
        if feedback:
            check_feedback(path, row)
        if buffer_read and not row.get("reads"):
            row["cross"] = "NotVerified"
        elif not ref:
            row["cross"] = "NoReference"
        elif row["pvr_to_mtk"] == row["mtk_to_pvr"] == "Match":
            row["cross"] = "Both"
        elif "Match" in (row["pvr_to_mtk"], row["mtk_to_pvr"]):
            row["cross"] = "OneDirection"
        return row


def additional(groups):
    # Exhaustively screen these small subtrees on stock Mesa. Their dispatch or
    # information queries rarely produce a complete default-buffer RGBA image.
    return [
        n
        for key, cases in groups.items()
        if key.endswith((".info", ".functional.compute")) or ".capability." in key
        for n in cases
    ]


def native_batch(args, names):
    """Screen a subtree in one dEQP process, retry individually on incomplete QPA."""
    with TemporaryDirectory(dir=args.work) as d:
        path = Path(d)
        setup_job(args.suite, path)
        cmd = command(args.suite, names[0])
        cmd[1] = "--deqp-caselist-file=cases.txt"
        (path / "cases.txt").write_text("".join(n + "\n" for n in names))
        rc = invoke(path, cmd, environment(), max(240, args.timeout), "native.log")
        qpa = path / "result.qpa"
        if rc != "0" or not qpa.is_file():
            return []
        parts = re.findall(
            r"^#beginTestCaseResult (\S+)\n(.*?)^#endTestCaseResult",
            qpa.read_text(errors="replace"),
            re.MULTILINE | re.DOTALL,
        )
        if sorted(n for n, _ in parts) != sorted(names):
            return []
        rows = []
        for n, part in parts:
            matched = re.findall(
                r'<Result StatusCode="([^"]+)">(.*?)</Result>', part, re.DOTALL
            )
            if len(matched) != 1:
                return []
            status, reason = matched[0]
            rows.append(
                {
                    "name": n,
                    "native": status,
                    "native_reason": " ".join(reason.split())[:240],
                }
            )
        return rows


def extend_native(args, groups):
    saved = load(args.work, "native")
    pending = set(additional(groups)) - saved.keys()
    with (args.work / "native.jsonl").open("a") as stream:
        for names in groups.values():
            batch = [n for n in names if n in pending]
            if not batch:
                continue
            rows = native_batch(args, batch)
            print("native batch", len(rows), "of", len(batch), batch[0], flush=True)
            for row in rows:
                stream.write(json.dumps(row, ensure_ascii=False) + "\n")
            stream.flush()
    entries = execute(args, "native", additional(groups), native)
    retry = [n for n, r in entries.items() if r["native"] in ("Fail", "NotSupported")]
    execute(args, "native256", retry, widened)


def classify(row, direction):
    status = row[direction]
    if status not in ("CaptureError", "ReplayError"):
        return status
    capture = status == "CaptureError"
    source, target = direction.split("_to_")
    stage = source + "_record" if capture else target + "_play"
    reason = row.get(stage + "_reason", "")
    if row.get(stage) == "Timeout":
        return "Timeout"
    if row.get(stage) == "NotSupported":
        return "NotSupportedDuringCapture"
    if "observed 0" in reason:
        return "MissingCaptureReadback" if capture else "MissingReplayReadback"
    if capture and (
        "unsupported GLES" in reason or "unsupported by the recorder" in reason
    ):
        return "UnsupportedCapture"
    if "GLES offset" in reason:
        if "replayed GLES call returned error" in reason:
            return "GLReplayError"
        if "expected tag" in reason:
            return "DecodeError"
        return "RejectedReplayCall"
    return status


def summarize(group, total, rows):
    native_results = Counter(r["native"] for r in rows)
    warnings = sum(n for k, n in native_results.items() if k.endswith("Warning"))
    pending = sum(native_results[k] for k in ("Timeout", "Incomplete", "ProcessError"))
    return {
        "group": group,
        "catalog": total,
        "attempted": len(rows),
        "untested": total - len(rows),
        "passed": native_results["Pass"],
        "skipped": native_results["NotSupported"],
        "warnings": warnings,
        "failed": native_results["Fail"],
        "internal_error": native_results["InternalError"],
        "timeout": native_results["Timeout"],
        "incomplete": pending - native_results["Timeout"],
        "native256": sum("native256" in r for r in rows),
        "passed256": sum(r.get("native256") == "Pass" for r in rows),
        "cross_attempts": sum("cross" in r for r in rows),
        "no_reference": sum(r.get("cross") == "NoReference" for r in rows),
        "no_readback": sum(
            r.get("observed") == "Pass" and not r.get("reference_sha256") for r in rows
        ),
        "observer_nonpass": sum(
            "observed" in r and r["observed"] != "Pass" for r in rows
        ),
        "byte_mismatch": sum(
            "Mismatch" in (r.get("pvr_to_mtk"), r.get("mtk_to_pvr")) for r in rows
        ),
        "matched_ssbo_bytes": sum(
            r.get("ssbo_bytes", 0) for r in rows if r.get("cross") == "Both"
        ),
        "matched_atomic_bytes": sum(
            r.get("atomic_bytes", 0) for r in rows if r.get("cross") == "Both"
        ),
        **{
            f"matched_{kind}_bytes": sum(
                r.get(f"{kind}_bytes", 0) for r in rows if r.get("cross") == "Both"
            )
            for kind in ("texture_buffer", "rgba32ui", "rgba32i", "rgba32f", "rgba16", "rgba8")
        },
        "pvr_record": sum("pvr_bytes" in r for r in rows),
        "mtk_record": sum("mtk_bytes" in r for r in rows),
        "pvr_to_mtk": sum(r.get("pvr_to_mtk") == "Match" for r in rows),
        "mtk_to_pvr": sum(r.get("mtk_to_pvr") == "Match" for r in rows),
        "both": sum(r.get("cross") == "Both" for r in rows),
        "matched_images": sum(r["images"] for r in rows if r.get("cross") == "Both"),
        "native_results": dict(native_results),
    }


def describe(summary, totals, stages):
    lines = [
        "# dEQP GLES 分組實測",
        "",
        (
            "以三份原始 dEQP 清單為母數。每個大類按下一層分組，直接掛在大類下的案例歸在大類本身。"
            "例如 `functional.compute` 算一組，`info` 的查詢也算一組。分組數不是測例數。"
        ),
        "",
        "## 原生結果",
        "",
        "| 模組 | 組數 | 清單案例 | 已嘗試 | 未測 | Pass | NotSupported | Fail | 警告 | 內部錯誤 | 超時 | 未完成 |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for s in [*summary, totals]:
        lines.append(
            "| {group} | {group_count} | {catalog} | {attempted} | {untested} | {passed} | {skipped} | {failed} | {warnings} | {internal_error} | {timeout} | {incomplete} |".format(
                **s
            )
        )
    lines.extend(
        [
            "",
            (
                "原生測試以 Mesa llvmpipe、surfaceless EGL、160×90 pbuffer、RGBA8888 D24 S8 執行。"
                "只把 QPA 的 Pass 且程序正常退出算作通過。NotSupported 另計，尺寸不足、缺少擴充或測項預設停用都可能造成此結果。"
                "超時與程序異常不算略過。"
            ),
            "",
            "另以 256×256 重試 {native256} 例，其中 {passed256} 例通過。multisample 組重試時指定 4× MSAA。"
            "這些重試保留原先結果，沒有併入上表的 Pass。".format(**totals),
            "",
            "## 交叉錄放",
            "",
            "| 模組 | 嘗試 | 無可比對輸出 | PVR 錄製 | MTK 錄製 | PVR → MTK 相同 | MTK → PVR 相同 | 雙向相同 | 雙向相同影像數 |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ]
    )
    for s in [*summary, totals]:
        lines.append(
            "| {group} | {cross_attempts} | {no_reference} | {pvr_record} | {mtk_record} | {pvr_to_mtk} | {mtk_to_pvr} | {both} | {matched_images} |".format(
                **s
            )
        )
    lines.extend(
        [
            "",
            (
                "只針對 160×90 原生通過的選定案例嘗試交叉錄放。錄製欄要求產生非空檔案且應用程式測試通過，沒有用錄製成功推定可回放。"
                "使用獨立執行的原生程式讀回作為比對基準。PVR → MTK 使用 PVRCarbon 原始錄製與 MTKCarbon 播放。"
                "MTK → PVR 要求 MTK 錄製當下與原廠播放器實際執行的輸出都一致。逐位元組比較完整 RGBA8 讀回序列，"
                "其他輸出由獨立觀測器判定 SSBO、原子計數器與 RGBA16、RGBA32UI、RGBA32I、RGBA32F 的讀回大小及順序，再比對完整資料。沒有對應輸出的查詢與其他測例均不算相同。"
            ),
            "",
            (
                "交叉測試會停用 Mesa 的 OES/EXT draw_buffers_indexed 及 primitive_bounding_box 擴充，以避開原廠播放器不支援的狀態重設。"
                "primitive_bounding_box、draw_buffers_indexed、GLES3 的索引混色與色彩遮罩查詢，以及 GLES31 的 shaders、tessellation、image_load_store、synchronization、geometry_shading、tessellation_geometry_interaction、sample_shading、separate_shader.validation.es32、texture.format、texture.texture_buffer、blend_equation_advanced 保留原設定。compute 組另指定 GLES 3.1。"
                "GLES31 的 `debug.negative_coverage` 在三種模式下測試 `shader.link_compute_shader`、"
                "`fragment.blend_funci`、`fragment.blend_func_separatei` 和 `vertex_array.draw_*` 時均保留原生擴充。"
                "同一案例的原生讀回與兩次錄製使用相同覆寫。原廠圖像播放透過 `MTK_GLES_RGBA8=1`、`MTK_GLES_D24S8=1` 選用相同格式，避免預設選中 RGB10_A2 或無深度緩衝的設定。"
                "跨組探測與 [專項測試](gles-suite.md) 有重疊，兩者不能相加。"
            ),
            "",
            (
                "缺少比對基準的 {no_reference} 例中，{no_readback} 例通過觀測執行但沒有讀回，{observer_nonpass} 例在觀測環境中未通過或未完成。"
                "雙向一致的 SSBO 共 {matched_ssbo_bytes} 位元組，原子計數器 {matched_atomic_bytes} 位元組，紋理緩衝區 {matched_texture_buffer_bytes} 位元組，RGBA32UI {matched_rgba32ui_bytes} 位元組，RGBA32I {matched_rgba32i_bytes} 位元組，RGBA32F {matched_rgba32f_bytes} 位元組，RGBA16 {matched_rgba16_bytes} 位元組，混合格式中的 RGBA8 {matched_rgba8_bytes} 位元組。影像數欄只計純 RGBA8 或 BGRA8。任一方向有相同長度但內容不一致的測例共 {byte_mismatch} 例。"
            ).format(**totals),
            "",
            "### 兩個方向的結果分類",
            "",
            "| 結果 | PVR → MTK | MTK → PVR |",
            "| --- | ---: | ---: |",
        ]
    )
    for k in sorted(
        set(stages["pvr_to_mtk_result"]) | set(stages["mtk_to_pvr_result"])
    ):
        lines.append(
            f"| {k} | {stages['pvr_to_mtk_result'][k]} | {stages['mtk_to_pvr_result'][k]} |"
        )
    lines.extend(
        [
            "",
            (
                "UnsupportedCapture 表示錄製器明確拒絕操作，RejectedReplayCall 表示播放器拒絕指令或參數，DecodeError 表示解析欄位失敗。MissingCaptureReadback 和 MissingReplayReadback 表示缺少指定的讀回。"
                "CaptureError 與 ReplayError 為其他錄製或播放失敗。只有 Match 算入相同。"
            ),
            "",
            (
                "[分組 CSV](gles-coverage.csv) 列出各組案例總數與狀態。"
                "[明細 JSON](gles-coverage.json) 含實際測例、未通過原因、各階段結果與讀回雜湊。"
            ),
            "",
            "## 重現",
            "",
            (
                "在專案目錄完成編譯後，使用 `tests/get_gles_suite.py` 解出三個原始模組，並安裝 EGL 與 GLESv2 開發套件。非 RGBA8 的原廠播放器觀測器會以 `cc` 編譯 `tests/ssbo.c`，若未安裝於系統路徑，請設定 `CPATH`、`LIBRARY_PATH` 與 `LD_LIBRARY_PATH`。"
                "以下各參數依序為 dEQP 模組目錄、原廠工具根目錄與新的工作目錄。"
            ),
            "",
            "```sh",
            'python3 tests/gles_coverage.py "$SUITE" "$PVR" "$WORK" --extended --jobs 2',
            "```",
            "",
            (
                "預設每組選清單第一例，compute 選單次 SSBO 複製，primitive_bounding_box 選完整清除。"
                "`--extended` 另做 info、capability、compute 的全組原生檢查，並對 NotSupported 與 Fail 重試。"
                "單例原生預設 12 秒，原廠錄製程序可保留 4 GiB 虛擬位址空間供稀疏檔案映射，常駐記憶體超過 768 MiB 時中止。延伸原生以各子樹為單位批次執行，時限至少 240 秒。批次不完整則改以單例重試。交叉測試每個程序 10 秒。可用 `--timeout` 與 `--cross-timeout` 調整。"
                "在同一工作目錄重跑會沿用已完成紀錄，改變環境或預算時應換新目錄。"
            ),
            "",
            (
                "使用 `--all` 選全部葉節點，搭配 `--prefix dEQP-GLES31.functional.compute` 可限縮到單一子樹。"
                "`--shard 0/8` 到 `--shard 7/8` 可分八個工作目錄執行。"
                "`--stage native` 只做原生，`--stage cross` 只針對既有原生通過項目交叉測試。"
                "報告統計該工作目錄全部已存測例，包含未完成的分批作業。"
            ),
            "",
        ]
    )
    return "\n".join(lines)


def report(args, groups):
    results = {
        stage: load(args.work, stage) for stage in ("native", "native256", "cross")
    }
    by_group = []
    cases = []
    for key, names in groups.items():
        rows = []
        for n in names:
            if n not in results["native"]:
                continue
            row = dict(results["native"][n], **results["native256"].get(n, {}))
            row.update(results["cross"].get(n, {}))
            if "cross" in row:
                for direction in ("pvr_to_mtk", "mtk_to_pvr"):
                    row[direction + "_result"] = classify(row, direction)
            for k, v in list(row.items()):
                if k.endswith("_reason"):
                    row[k] = re.sub(
                        r"/[^' ]*/tmp[a-z0-9_]{8}/",
                        "<job>/",
                        v.replace(str(args.suite), "<suite>"),
                    )
            rows.append(row)
        cases.extend(rows)
        by_group.append(summarize(key, len(names), rows))
    summaries = []
    for v in VERSIONS:
        api = "dEQP-GLES" + v
        members = [g for g in by_group if g["group"].startswith(api + ".")]
        totals = summarize(
            api,
            sum(g["catalog"] for g in members),
            [r for r in cases if r["name"].startswith(api + ".")],
        )
        summaries.append(dict(totals, group_count=len(members)))
    totals = dict(
        summarize("合計", sum(map(len, groups.values())), cases),
        group_count=len(groups),
    )
    stages = {
        k: Counter(r[k] for r in cases if k in r)
        for k in (
            "observed",
            "pvr_record",
            "mtk_record",
            "pvr_to_mtk",
            "mtk_to_pvr",
            "pvr_to_mtk_result",
            "mtk_to_pvr_result",
            "cross",
        )
    }
    binaries = {v: digest(args.suite / f"gles{v}" / f"deqp-gles{v}") for v in VERSIONS}
    report = {
        "totals": totals,
        "modules": summaries,
        "stages": stages,
        "binary_sha256": binaries,
        "groups": by_group,
        "cases": cases,
    }
    prefix = args.work / "gles-coverage"
    prefix.with_suffix(".json").write_text(
        json.dumps(report, indent=2, ensure_ascii=False) + "\n"
    )
    prefix.with_suffix(".md").write_text(describe(summaries, totals, stages))
    with prefix.with_suffix(".csv").open("w", newline="") as out:
        columns = [c for c in by_group[0] if c != "native_results"]
        writer = csv.DictWriter(
            out, fieldnames=columns, extrasaction="ignore", lineterminator="\n"
        )
        writer.writeheader()
        writer.writerows(by_group)
    print(totals, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("suite", "pvr", "work"):
        parser.add_argument(name, type=lambda value: Path(value).resolve())
    parser.add_argument(
        "--stage", choices=("native", "cross", "report", "both"), default="both"
    )
    parser.add_argument("--jobs", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=12)
    parser.add_argument("--cross-timeout", type=float, default=10)
    parser.add_argument("--prefix", default="")
    parser.add_argument("--shard", default="0/1")
    parser.add_argument(
        "--all", action="store_true", help="select every leaf, including stress tests"
    )
    parser.add_argument(
        "--extended",
        action="store_true",
        help="additional native info, capability and compute checks",
    )
    args = parser.parse_args()
    if min(args.jobs, args.timeout, args.cross_timeout) <= 0:
        parser.error("jobs and timeouts must be positive")
    if not re.fullmatch("[0-9]+/[0-9]+", args.shard):
        parser.error("use --shard 0/8 through 7/8 for eight shards")
    index, count = map(int, args.shard.split("/"))
    if index >= count:
        parser.error("invalid shard index")
    if args.extended and (args.prefix or count != 1 or args.all):
        parser.error("extended is for the default group probes")
    args.work.mkdir(parents=True, exist_ok=True)
    groups = roster(args.suite)
    selected = []
    for key, names in groups.items():
        candidates = [
            n
            for n in names
            if not args.prefix or n == args.prefix or n.startswith(args.prefix + ".")
        ]
        if candidates:
            selected.extend(candidates if args.all else [first(key, candidates)])
    if not selected:
        parser.error("no matching cases")
    names = selected[index::count]
    if args.stage in ("native", "both"):
        names.sort(
            key=lambda x: (
                ".functional." not in x,
                ".stress." in x,
                ".performance." in x,
            )
        )
        execute(args, "native", names, native)
        if args.extended:
            extend_native(args, groups)
    if args.stage in ("cross", "both"):
        db = load(args.work, "native")
        if any(n not in db for n in names):
            parser.error("run native first for this selection")
        args.timeout = args.cross_timeout
        args.egl = library("libEGL.so.1", "eglGetDisplay")
        args.gles = library("libGLESv2.so.2", "glReadPixels")
        targets = [n for n in names if db[n]["native"] == "Pass"]
        targets.sort(
            key=lambda n: (
                not any(
                    g in n
                    for g in (".color_clear.", ".primitive_bounding_box.", ".compute.")
                ),
                ".stress." in n or ".performance." in n,
            )
        )
        execute(args, "cross", targets, cross)
    report(args, groups)


if __name__ == "__main__":
    main()
