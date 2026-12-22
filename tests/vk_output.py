"""SHA-256 over the original bytes read back by lavapipe, without PNG conversion."""
from hashlib import sha256
import re
import struct

RANDOM_PREFIX = "dEQP-VK.binding_model.descriptorset_random."
CROSS = ("native", "pvr", "mtkplay", "mtk", "pvrplay")
SELF = ("native", "mtk", "mtkself")


def ranges(raw):
    """Split a single case's length-prefixed stream without copying its data."""
    data = memoryview(raw)
    pos = 0
    while pos < len(data):
        if pos + 8 > len(data):
            raise ValueError("truncated readback length")
        size, = struct.unpack_from("<Q", data, pos)
        pos += 8
        if not 0 < size <= len(data) - pos:
            raise ValueError("invalid readback length")
        yield data[pos:pos + size]
        pos += size


def storage_counts(path, count):
    """CTS copies the 8x8 result, followed by tightly packed 1x1 storage images."""
    counts = []
    for line in path.read_text().splitlines():
        width, height, offset = map(int, line.split())
        if (width, height, offset) == (8, 8, 0):
            counts.append(0)
        elif counts and (width, height, offset) == (1, 1, 4 * counts[-1]):
            counts[-1] += 1
        else:
            raise ValueError("unexpected descriptor image copy")
    if len(counts) != count or not all(counts):
        raise ValueError("incomplete descriptor image copies")
    return counts


def note_outputs(rows, names, data, work, tag, descriptor):
    """Hash each readback, and each independently identifiable image within it."""
    counts = storage_counts(work / (tag + ".copies"), len(names)) if descriptor else [None] * len(names)
    for name, raw, count in zip(names, data, counts, strict=True):
        if not raw:
            continue
        row = rows[name]
        parts = list(ranges(raw))
        row.setdefault("range_sha256", {})[tag] = [sha256(p).hexdigest() for p in parts]
        if count is None:
            continue
        # The NV ray tracing path can invalidate the SBT before the final
        # three ranges. Only the first and last of those three contain images.
        if len(parts) < 3 or len(parts[-3]) != 256 or len(parts[-1]) < 4 * count:
            raise ValueError("invalid descriptor image readback")
        images = [sha256(parts[-3]).hexdigest()]
        images.extend(sha256(parts[-1][i:i + 4]).hexdigest() for i in range(0, count * 4, 4))
        row.setdefault("image_sha256", {})[tag] = images


def matching(row, tag):
    for key in ("range_sha256", "image_sha256"):
        streams = row.get(key)
        if streams is not None and streams.get(tag) != streams.get("native"):
            return False
    return True


def valid_streams(streams, stages, count):
    if not isinstance(streams, dict) or set(streams) != set(stages):
        return False
    ref = streams[stages[0]]
    return (isinstance(ref, list) and len(ref) == count and count > 0
            and all(isinstance(h, str) and re.fullmatch("[0-9a-f]{64}", h) for h in ref)
            and all(streams[s] == ref for s in stages[1:]))


def verified_outputs(row):
    # Pre-transition checkpoints have only the complete case hashes.
    if "range_sha256" not in row and "image_sha256" not in row:
        return True
    stages = SELF if row["status"] == "mtk_only" else CROSS
    parts = row.get("range_sha256")
    if not valid_streams(parts, stages, row.get("readbacks")):
        return False
    if not row["case"].startswith(RANDOM_PREFIX):
        return "image_sha256" not in row
    images = row.get("image_sha256")
    if not isinstance(images, dict) or not isinstance(images.get("native"), list):
        return False
    count = len(images["native"])
    return (count >= 2 and len(parts["native"]) >= 3 and valid_streams(images, stages, count)
            and parts["native"][-3] == images["native"][0])
