"""Validate the MTKCarbon transfer profile before encoding or executing it."""
from pathlib import Path
import subprocess

import reader

NATIVE = Path(__file__).resolve().parent / 'native'


def validate(sizes, batches):
    if (not sizes or len(sizes) > 4096 or any(k <= 0 or n <= 0 for k, n in sizes.items())
            or sum(sizes.values()) > 64 * 1024**2):
        raise ValueError('need 1..4096 nonempty buffers, 64 MiB total maximum')
    if not batches or any(not batch for batch in batches):
        raise ValueError('empty transfer submission')
    if sum(map(len, batches)) > 100000:
        raise ValueError('too many operations')
    def check(h, offset, n):
        if h not in sizes or offset < 0 or n <= 0 or offset+n > sizes[h]:
            raise ValueError('transfer outside buffer')
    total = 0
    for batch in batches:
        for op, *args in batch:
            if op == 'copy':
                src, dst, a, b, n = args
                check(src, a, n)
                check(dst, b, n)
                if src == dst and abs(a-b) < n:
                    raise ValueError('overlapping copy')
            elif op in ('host', 'fill', 'update'):
                dst, offset, n, value = args
                check(dst, offset, n)
                if op != 'host' and (offset | n) & 3:
                    raise ValueError('unaligned fill or update')
                if op == 'fill':
                    if not 0 <= value <= 0xffffffff:
                        raise ValueError('invalid fill value')
                elif len(value) != n or n > 65536:
                    raise ValueError('invalid update size')
                else:
                    total += n
            else:
                raise ValueError(f'unsupported command {op}')
            if total > 128 * 1024**2:
                raise ValueError('too many update bytes')


def parse(rows):
    sizes, batches, batch = {}, [], []
    for op, *args in rows:
        if op == 'buffer':
            key, size = map(int, args)
            if key in sizes:
                raise ValueError('duplicate buffer')
            sizes[key] = size
        elif op == 'submit':
            batches.append(batch)
            batch = []
        elif op in ('update', 'host'):
            if len(args) != 4:
                raise ValueError('invalid update')
            batch.append((op, *map(int, args[:-1]), bytes.fromhex(args[-1])))
        elif op in ('copy', 'fill'):
            batch.append((op, *map(int, args)))
        else:
            raise ValueError(f'unsupported command {op}')
    if batch:
        raise ValueError('missing submit')
    validate(sizes, batches)
    return sizes, batches


def run(part):
    sizes, batches = reader.transfers(part)
    validate(sizes, batches)
    lines = [f'buffer {h} {size}' for h, size in sizes.items()]
    for batch in batches:
        for command in batch:
            lines.append(' '.join(x.hex() if isinstance(x, bytes) else str(x) for x in command))
    result = subprocess.run([NATIVE/'mtk-replay'], input=('\n'.join(lines)+'\n').encode(),
                            capture_output=True, check=False, timeout=90)
    if result.returncode:
        raise ValueError(f'Vulkan replay failed: {result.stderr.decode(errors="replace")}')
    buffers = {}
    for line in result.stdout.splitlines():
        key, data = line.split()
        buffers[int(key)] = bytes.fromhex(data.decode('ascii'))
    if {k: len(v) for k, v in buffers.items()} != sizes:
        raise ValueError('readback length mismatch')
    return list(buffers.values())
