"""Exact RGBA8 checks for benchmark source, trim and compiled frame readbacks."""

from hashlib import sha256
from io import BytesIO


def compare_png(reference: bytes, repeats: list[bytes], width: int, height: int) -> str:
    """Require matching raw bytes, independently encoded PNGs and decoded RGBA."""
    from PIL import Image

    if not repeats or len(reference) != width * height * 4:
        raise ValueError("missing replay or invalid reference size")

    def encode(raw):
        buf = BytesIO()
        Image.frombytes("RGBA", (width, height), raw).save(buf, format="PNG", compress_level=1)
        with Image.open(buf) as image:
            if image.mode != "RGBA" or image.size != (width, height) or image.tobytes() != reference:
                raise ValueError("decoded PNG differs from reference")
        return buf.getvalue()

    expected = encode(reference)
    for iteration, raw in enumerate(repeats, 1):
        if raw != reference or encode(raw) != expected:
            raise ValueError(f"raw or PNG mismatch at iteration {iteration}")
    return sha256(expected).hexdigest()
