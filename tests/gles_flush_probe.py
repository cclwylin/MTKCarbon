"""Replay the unbundled calls part of the GLES31 negative flush probe only.

PVRCarbon 2026 R2 also tries to save an external write of length UINT_MAX
for the rejected length -1. No flush in this test commits bytes. Never open
that sidecar or allow it to supply any other array. The normal bundle reader
continues to reject truncated data.
"""
import ctypes as C
import struct
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from gles_play import I, U, Player, require

ARRAY = 0x8892
RANGES = ((-1, 1), (0, -1), (12, 8), (24, 4), (0, 24))
FLUSHES = (
    (0xFFFFFFFF, 0, 16, 0x500),
    *((ARRAY, start, length, 0x501) for start, length in RANGES),
    *((ARRAY, 0, 8, 0x502),) * 3,
)
# Include both unmaps and the final deletion. Other GL calls (including
# debug log queries) are still processed by the regular GLES player.
BUFFER_OPS = (0x31, 3, 12, 0xCF, *(0xAB,) * 6, 3, 0xAB, 3, 0x311,
              0xAB, 0xCF, 0xAB, 0x311, 0x1C)


class FlushProbe(Player):
    def __init__(self, path):
        with Path(path).open("rb") as f:
            require(f.read(8) == b"PVRT.SLE" and f.seek(0, 2) <= 4 << 20, "expected raw calls part")
        super().__init__(path)
        self.operations = []
        self.index = 0
        self.log_reads = 0

    def gl(self, op):
        s, c = self.s, self.ctx
        if op == 0xCF:
            target, start, size, flags, errors, token, n = struct.unpack_from("<IqqIQQQ", s.data, s.pos)
            require((target, start, size, flags) == (ARRAY, 0, 16, 2 if self.index else 0x12)
                    and not errors and token and not n, "invalid probe mapping")
        if op in (0x20001, 0xAB):
            require(self.index < len(FLUSHES), "extra flush")
            target, start, length, error = FLUSHES[self.index]
            if error == 0x501:
                require(op == 0x20001 and c.mapped == (ARRAY, 0, 16, 0x12),
                        "missing failed write or explicit mapping")
                key, offset, size = s.get("Iqq")
                require(key and key == c.bindings.get(ARRAY) and (offset, size) == (start, length),
                        "wrong failed write range")
                # Only the four small inline markers have bytes here. The
                # -1 marker is not a usable upload or a request for a blob.
                if size > 0:
                    s.take((size + 3) & ~3)
                s.tag(0x020000AB)
                op = 0xAB
            expected = struct.pack("<IqqQIIQI", target, start, length, 1, error,
                                   0x0200003C, 0, error)
            require(op == 0xAB and s.data[s.pos:s.pos + len(expected)] == expected,
                    "unexpected flush or glGetError")
            # Mesa's debug output confirms the recorder queries the buffer
            # before flushing. The log variant sees both messages for a bad
            # target or an unbound buffer, and discards the first one.
            after = s.pos + len(expected)
            if (self.index in (0, 6) and
                    s.data[after:after + 8] == struct.pack("<II", 0x0200003F, 0x9145)):
                c.check()
                c.fn("glGetBufferParameteriv", "uup")(target, 0x88BC, C.byref(I()))
                require(c.fn("glGetError", "", U)() == error, "buffer query error mismatch")
            self.index += 1
        if op == 63 and s.data[s.pos:s.pos + 4] in (struct.pack("<I", 0x9145), struct.pack("<I", 0x8243)):
            pname, token, errors, length, expected = struct.unpack_from("<IQQQI", s.data, s.pos)
            value = I()
            c.fn("glGetIntegerv", "up")(pname, C.byref(value))
            require(token and not errors and length == 1 and value.value == expected,
                    "debug queue differs")
        if op == 0x240 and s.data[s.pos:s.pos + 4] == struct.pack("<I", 1):
            self.log_reads += 1
        # After glDeleteBuffers dEQP resets the bindings to zero.
        if op == 3 and len(self.operations) == len(BUFFER_OPS):
            require(s.data[s.pos + 4:s.pos + 16] == bytes(12), "unexpected buffer rebind")
        elif op in BUFFER_OPS:
            self.operations.append(op)
            require(tuple(self.operations) == BUFFER_OPS[:len(self.operations)],
                    "unexpected buffer operation")
        super().gl(op)  # Includes failed_flush's live map and driver error check.

    def verify(self, log=False):
        outputs = self.run()
        require(tuple(self.operations) == BUFFER_OPS and self.index == len(FLUSHES),
                "incomplete flush probe")
        require(self.log_reads == (11 if log else 0), "unexpected debug log count")
        require(not outputs, "unexpected flush readback")


if __name__ == "__main__":
    FlushProbe(sys.argv[1]).verify(log="--log" in sys.argv[2:])
    print("Validated 9 rejected flushes and 0 readbacks")
