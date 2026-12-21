"""C++ export of one verified Helios HD dispatch and its two RGBA32F planes."""

import hashlib
import json
import struct

import benchmark_stream
import cpp_full
import ray_stream
from reader import u32


def dispatch(payload):
    """Expose the launch extent while retaining device address relocation."""
    if len(payload) != 148:
        return None
    command, = struct.unpack_from("<Q", payload)
    rows = []
    for ptr, address, stride, size in struct.iter_unpack("<4Q", payload[8:136]):
        if not ptr:
            return None
        rows.append(f"{{{address:#x}ULL, {stride}ULL, {size}ULL}}")
    width, height, depth = struct.unpack_from("<3I", payload, 136)
    regions = ",\n      ".join(rows)
    return ("{ // vkCmdTraceRaysKHR shader tables in raygen, miss, hit and callable order.\n"
            f"  VkStridedDeviceAddressRegionKHR tables[4] = {{\n      {regions}\n  }};\n"
            f"  traceRays(s, handle<VkCommandBuffer>(s, {command:#x}ULL), tables, "
            f"{width}, {height}, {depth}); }}")


def _validated_rows(stream):
    """Offsets in full_stream's prepared input, after its 20-byte header."""
    first = stream.offsets[stream.device]
    return [(20 + start - first, u32(stream.code, start))
            for start in stream.offsets[stream.device:-1]]


def _digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def _checked_trim(trace, reference):
    # The batch caller explicitly provides the original frame used by trim.
    # The CLI never infers trust from a neighbouring file.
    sidecar = json.loads(trace.with_suffix(".json").read_text())
    output = sidecar["output"]
    if (output["name"] != trace.name or output["sha256"] != _digest(trace)
            or output["readback"]["format"] != "RGBA32F"
            or output["readback"]["bytes"] != benchmark_stream.HELIOS_HD_BYTES
            or reference.stat().st_size != benchmark_stream.HELIOS_HD_BYTES
            or output["readback"]["sha256"] != _digest(reference)):
        raise ValueError("trim and original Helios frame disagree with the verified trim metadata")


def export(trace, out, timeout, *, reference=None):
    """A regular export obtains its own native readback. A batch can reuse trim's."""
    stream = ray_stream.Stream(trace, allow_single=True)
    if len(stream.bounds) != 2:
        raise cpp_full.NeedsTrim("select one Helios launch with --frame or trim")
    checked = None
    if reference is not None:
        _checked_trim(trace, reference)
        checked = _validated_rows(stream), reference
    info = cpp_full.export(trace, out, timeout, buffer_size=benchmark_stream.HELIOS_HD_BYTES,
                           prevalidated=checked)
    return dict(info, trace_rays=1)
