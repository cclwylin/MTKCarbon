"""Verify a Helios V4 RT trim against the two original floating-point planes."""

from contextlib import nullcontext
from hashlib import sha256

import benchmark_stream
import full_stream
import ray_stream
import trim_regions


_SIZE = benchmark_stream.HELIOS_HD_BYTES


def _replay(prepared, raw, work, timeout, *, frame=0, total=1):
    from trim import ROOT, command, env_for

    # With a stride of total there is only one selected wait in the source.
    env = benchmark_stream.observe(env_for(None), raw, _SIZE, skip_waits=frame, wait_stride=total)
    return command([ROOT / "native/mtk-full", *prepared, "--offscreen"], work, env, timeout)


def readback(actual, reference=None):
    """Hash both complete planes and optionally require byte equality with an original."""
    for path in (actual, reference):
        if path is not None and (not path.is_file() or path.stat().st_size != _SIZE):
            raise ValueError(f"expected two complete RGBA32F planes in {path}")
    digest = sha256()
    planes = []
    with actual.open("rb") as src, (reference.open("rb") if reference is not None else nullcontext()) as dst:
        for binding, name in ((1, "Output.pixels"), (5, "Indirect.indirectPixels")):
            data = src.read(_SIZE // 2)
            if len(data) != _SIZE // 2 or (dst is not None and data != dst.read(_SIZE // 2)):
                raise ValueError(f"RGBA32F mismatch in {name}")
            planes.append(dict(binding=binding, name=name, offset=len(planes) * len(data),
                               bytes=len(data), sha256=sha256(data).hexdigest()))
            digest.update(data)
    return dict(format="RGBA32F", width=1920, height=1080, bytes=_SIZE,
                sha256=digest.hexdigest(), planes=planes)


def _verify(reference, actual):
    return readback(actual, reference)


def trim(args, prepared, work, output):
    frame = args.span[0]
    stream = ray_stream.Stream(args.input)
    total, names, start, (first, last) = stream.write(frame, output)
    reference = args.reference_raw
    if reference is None:
        reference = work / "source.raw"
        prefix = stream.reference(frame, prepared, work)
        _replay(prefix, reference, work, args.timeout, frame=frame, total=total)
    elif not reference.is_file() or reference.stat().st_size != _SIZE:
        raise ValueError("expected one original frame with two complete RGBA32F planes")

    actual = work / "trim.raw"
    log = _replay(full_stream.prepare(output, work), actual, work, args.timeout)
    basis = "after initial shader binding table setup" if frame else "first ray command buffer reset"
    regions = trim_regions.vulkan_index(names, start, basis, log, offscreen_rt=True)
    regions["source_roi"] = dict(first_uid=first, last_uid=last)
    readback = _verify(reference, actual)
    digest = [readback["sha256"]]
    return dict(backend="MTKCarbon Vulkan offscreen RT", source_frames=total, width=1920, height=1080,
                reference="supplied raw" if args.reference_raw else "source replay",
                source_frame_sha256=digest, frame_sha256=digest, readback=readback, regions=regions)
