"""Workload-specific command replay and differential recording with a built sample.

The companion executable owns pipelines, resources, command buffer construction
and synchronization. The layer handles eight draw, dispatch and trace argument forms.
"""
from pathlib import Path
import json
import os
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parent


def run(args):
    import sascha_data
    command = args.command
    if command[:1] == ['--']:
        command = command[1:]
    if not command:
        raise ValueError('specify a trusted matching executable after --')
    target = args.output.absolute()
    if target.exists():
        raise ValueError(f'output already exists: {target}')
    if args.shot and Path(str(target)+'.ppm').exists():
        raise ValueError(f'output already exists: {target}.ppm')
    base = args.input.resolve()
    record = args.mode == 'record'
    expected = sascha_data.extract(base)
    if not expected:
        raise ValueError('no supported draw/dispatch records')
    with tempfile.TemporaryDirectory(dir=target.parent) as tmp:
        temp = Path(tmp)
        plan, done = temp/'commands', temp/'done'
        env = dict(os.environ, VK_LAYER_PATH=str(ROOT/'native'),
                   VK_INSTANCE_LAYERS='VK_LAYER_MTK_sascha',
                   SASCHA_PLAN=str(plan), SASCHA_DONE=str(done),
                   SASCHA_MODE='record' if record else 'replay')
        if args.shot:
            shot = args.shot.resolve()/'usr'
            env['VK_LAYER_PATH'] += ':'+str(shot/'share/vulkan/explicit_layer.d')
            env['VK_INSTANCE_LAYERS'] += ':VK_LAYER_LUNARG_screenshot'
            env['LD_LIBRARY_PATH'] = str(shot/'lib/x86_64-linux-gnu')+(
                ':'+env['LD_LIBRARY_PATH'] if env.get('LD_LIBRARY_PATH') else '')
            env.update(VK_SCREENSHOT_FRAMES='0', VK_SCREENSHOT_DIR=str(temp),
                       VK_SCREENSHOT_FORMAT='USE_SWAPCHAIN_COLORSPACE')
        if record and args.drop_draw:
            env['SASCHA_DROP_DRAW'] = '1'
        if not record:
            if args.drop_draw:
                if len(expected) != 1 or expected[0][0] not in ('Draw','DrawIndexed'):
                    raise ValueError('--drop-draw needs a single direct draw')
                row = expected[0]
                expected = [(*row[:2], 0, *row[3:])]
            plan.write_text(''.join(' '.join(map(str, row))+'\n' for row in expected))
        subprocess.run(command, check=True, env=env)
        if not done.is_file():
            raise ValueError('layer did not confirm complete execution')
        summary = json.loads(done.read_text())
        if summary['commands'] != len(expected) or not summary['submits']:
            raise ValueError('command count or queue submission mismatch')
        if args.shot:
            frame = temp/'0.ppm'
            if not frame.exists():
                raise ValueError('missing first frame')
        if record:
            actual = []
            for line in plan.read_text().splitlines():
                op, *values = line.split()
                actual.append((op, *map(int, values)))
            out = temp/'result.pvrcbn'
            sascha_data.replace(base, out, actual)
            if list(sascha_data.extract(out)) != actual:
                raise ValueError('differential writer failed command readback')
            summary['changed_commands'] = sum(x != y for x,y in zip(expected, actual, strict=True))
            os.link(out, target)
        else:
            with target.open('x') as f:
                json.dump(summary, f)
        if args.shot:
            os.link(frame, Path(str(target)+'.ppm'))
        print("\n"+json.dumps(summary))


def register(subs):
    p = subs.add_parser('sascha', help='base- and source-assisted command regression')
    p.add_argument('mode', choices=['record','play'])
    p.add_argument('input', type=Path, help='matching base .pvrcbn')
    p.add_argument('-o', '--output', required=True, type=Path, help='new trace (record) or execution JSON (play)')
    p.add_argument('--shot', type=Path, help='LunarG install root for saving first frame as OUTPUT.ppm')
    p.add_argument('--drop-draw', action='store_true', help='single draw diagnostic')

    p.set_defaults(command=[])
    p.set_defaults(func=run)
