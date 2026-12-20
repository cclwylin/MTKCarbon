"""Time individual native Mesa draw_vbo calls, never an entire CTS invocation.

Mesa 25's trace_context_draw_vbo flushes the arguments immediately before
pipe->draw_vbo and writes the time and closing tag upon return. Read that
stream in memory. No draw attribution from a queue wait or from TestDuration.
"""
import json
import os
import re
import select
import subprocess
import time


DRAW_LIMIT_NS = 5_000_000_000
_START = re.compile(rb"<call no='([0-9]+)' class='pipe_context' method='draw_vbo'>")
_DIRECT = b"<arg name='indirect'><null/></arg>"
_SINGLE = b"<arg name='num_draws'><uint>1</uint></arg>"
_OPEN = re.compile(rb"^#beginTestCaseResult ([^\s]+)\r?$", re.M)


class MesaDraw:
    """Only arm on the last incomplete, direct, single-draw Gallium record."""

    def __init__(self):
        self.tail = b""
        self.call = None
        self.start = None

    def feed(self, data, now):
        # A complete record or new call ends the previous interval. Retain
        # bounded carry for truncated tags, never textures or full XML dumps.
        chunk = self.tail + data
        end = chunk.rfind(b"</call>")
        if end >= 0:
            chunk = chunk[end + 7:]
        idx = chunk.rfind(b"<call ")
        if idx >= 0:
            chunk = chunk[idx:]
        self.tail = chunk[-8192:]
        match = _START.search(self.tail)
        if (not match or _DIRECT not in self.tail or _SINGLE not in self.tail
                or b"<time>" in self.tail):
            self.call = self.start = None
        elif self.call != match[1]:
            self.call = match[1]
            self.start = now

    def elapsed(self, now):
        return 0 if self.start is None else now - self.start


def open_case(qpa, names):
    """Identify an unclosed case in the flushed QPA, with no timing inference."""
    if not qpa.is_file():
        return None
    raw = qpa.read_bytes()
    item = raw[raw.rfind(b"#beginTestCaseResult "):]
    m = _OPEN.match(item)
    if not m or b"#endTestCaseResult" in item or b'<Result StatusCode=' in item:
        return None
    name = m[1].decode("ascii", "replace")
    return name if name in names else None


def apply_case_limit(found, qpa, expired_name):
    if expired_name is None:
        return
    # A result racing with termination must not be silently overwritten.
    if not found or next(reversed(found)) != expired_name or found[expired_name][0] != "Interrupted":
        raise ValueError("Mesa draw timeout does not match the interrupted QPA case")
    detail = "Mesa direct draw_vbo exceeded 5 seconds"
    evidence = qpa.with_name("draw-timeout.json")
    if not evidence.is_file():
        raise ValueError("missing Mesa draw timing evidence")
    data = json.loads(evidence.read_text())
    if (data["case"] != expired_name or not isinstance(data["call"], int)
            or not isinstance(data["elapsed_ns"], int) or data["elapsed_ns"] <= DRAW_LIMIT_NS):
        raise ValueError("invalid Mesa draw timing evidence")
    detail += f" (call {data['call']}, {data['elapsed_ns']} ns)"
    found[expired_name] = ["SlowTimeout", detail]


class QpaBounds:
    """Conservative elapsed windows for serial CTS cases with log flushing.

    Only for cases where Gallium tracing itself is unsafe. A window starts
    before the last poll that had not seen the previous case's end and ends
    after this case's end is visible. It can rule out a long draw, never
    establish one. Include startup in the first window.
    """
    marker = b"\n#endTestCaseResult\n"

    def __init__(self):
        self.lower = self.previous = time.monotonic_ns()
        self.offset = 0
        self.tail = b""
        self.windows = []

    def poll(self, path):
        before = time.monotonic_ns()
        if path.is_file():
            with path.open("rb") as stream:
                stream.seek(self.offset)
                data = self.tail + stream.read()
                self.offset = stream.tell()
            after = time.monotonic_ns()
            for _ in range(data.count(self.marker)):
                self.windows.append(after - self.lower)
                self.lower = self.previous
            self.tail = data[-(len(self.marker) - 1):]
        self.previous = before


def run_timed(cmd, work, env, timeout, names, *, qpa_name="run.qpa", qpa_limit=None,
              qpa_bounds=None):
    """Return a process cause and the name of a confirmed timed-out draw, if any."""
    qpa = work / qpa_name
    monitor = MesaDraw()
    deadline = time.monotonic() + timeout
    # The native workers strip MTK_* from the child environment.
    watch = qpa_bounds is None and os.environ.get("MTK_MESA_DRAW_WATCH", "1") == "1"
    if qpa_bounds is not None:
        env = {k: v for k, v in env.items() if not k.startswith("GALLIUM_TRACE")}
    rd, wr = os.pipe()
    try:
        if watch:
            env = dict(env, GALLIUM_TRACE=f"/proc/self/fd/{wr}", GALLIUM_TRACE_NIR="0")
        proc = subprocess.Popen(cmd, cwd=work, env=env, pass_fds=(wr,) if watch else (),
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
    except BaseException:
        os.close(rd)
        raise
    finally:
        os.close(wr)
    try:
        while proc.poll() is None:
            if qpa_limit and qpa.is_file() and qpa.stat().st_size > qpa_limit:
                return "QPA log exceeded size limit", None
            left = deadline - time.monotonic()
            if left <= 0:
                return "timeout", None
            if not watch:
                if qpa_bounds is not None:
                    qpa_bounds.poll(qpa)
                try:
                    proc.wait(timeout=min(left, 0.05 if qpa_bounds is not None else 0.25))
                except subprocess.TimeoutExpired:
                    pass
                continue
            # Always drain pending end markers before enforcing a deadline.
            wait = min(left, 0.05)
            if monitor.start is not None:
                remaining = DRAW_LIMIT_NS - monitor.elapsed(time.monotonic_ns())
                if remaining > 0:
                    wait = min(wait, remaining / 1e9)
            if select.select([rd], [], [], wait)[0]:
                data = os.read(rd, 1 << 16)
                if not data:
                    watch = False
                else:
                    monitor.feed(data, time.monotonic_ns())
                continue
            elapsed = monitor.elapsed(time.monotonic_ns())
            if elapsed <= DRAW_LIMIT_NS:
                continue
            name = open_case(qpa, names)
            if name is None or proc.poll() is not None or select.select([rd], [], [], 0)[0]:
                continue
            proc.kill()
            proc.wait()
            # EOF confirms that no late return tag raced with termination.
            # A surviving writer must not block this worker indefinitely.
            if (proc.returncode != -9 or open_case(qpa, names) != name
                    or not select.select([rd], [], [], 0)[0] or os.read(rd, 1)):
                return "draw timeout race", None
            evidence = {"case": name, "call": int(monitor.call), "elapsed_ns": elapsed}
            (work / "draw-timeout.json").write_text(json.dumps(evidence))
            return "draw timeout", name
        if qpa_bounds is not None:
            qpa_bounds.poll(qpa)
        return (f"exit {proc.returncode}" if proc.returncode else ""), None
    finally:
        os.close(rd)
        if proc.poll() is None:
            proc.kill()
            proc.wait()
