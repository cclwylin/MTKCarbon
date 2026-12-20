"""Run inside the trusted, built SNL v31vk source tree. Match the workload ABI."""
from pathlib import Path
import json
import runpy
import sys


def main():
    plan, stamp, out = sys.argv[1:]
    commands = json.loads(Path(plan).read_text())
    engine = Path.cwd() / 'engine'
    sys.path.insert(0, str(engine))
    import vkcore
    native_draw = vkcore.lib.draw
    native_dispatch = vkcore.lib.dispatch
    cursor = 0

    def expect(kind, values):
        nonlocal cursor
        if cursor >= len(commands) or commands[cursor] != [kind, *values]:
            raise ValueError(f'different SNL scene layout at draw/dispatch {cursor}')
        cursor += 1
        return commands[cursor - 1][1:]

    def draw(*args):
        if args[7]:
            expect('DrawIndirect', [0, 1, 16])
            return native_draw(*args)
        kind = 'DrawIndexed' if args[6] else 'Draw'
        counts = expect(kind, args[-2:])
        return native_draw(*args[:-2], *counts)

    def dispatch(*args):
        return native_dispatch(*args[:-3], *expect('Dispatch', args[-3:]))

    vkcore.lib.draw = draw
    vkcore.lib.dispatch = dispatch
    sys.argv = ['bench.py', '--times', stamp, '--width', '160', '--save', '--out', out]
    runpy.run_path(str(engine / 'bench.py'), run_name='__main__')
    if cursor != len(commands):
        raise ValueError('incomplete SNL draw sequence')


if __name__ == '__main__':
    main()
