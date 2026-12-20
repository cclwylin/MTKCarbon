"""Source-assisted SNL v3.1 mode. The base supplies immutable Vulkan state."""
from pathlib import Path
import json
import os
import subprocess
import sys
import tempfile


ROOT = Path(__file__).resolve().parent


def commands(decoded):
    result = []
    for call in decoded:
        kind, a = call['name'][5:], call['args']
        if kind == 'Dispatch':
            values = [a['groupCountX'], a['groupCountY'], a['groupCountZ']]
        elif kind == 'DrawIndirect':
            values = [a['offset'], a['drawCount'], a['stride']]
        elif kind in ('Draw', 'DrawIndexed'):
            if any(a.get(k) for k in ('firstIndex', 'firstInstance', 'vertexOffset', 'firstVertex')):
                raise ValueError('unsupported first element in SNL')
            values = [a.get('indexCount', a.get('vertexCount')), a['instanceCount']]
        else:
            raise ValueError('unexpected SNL command')
        result.append([kind, *values])
    if len(result) != 374:
        raise ValueError('requires SNL Aster Basin V3.1, shot 2 at 160x90')
    return result


def execute(args):
    import snl_data
    source = args.source.resolve()
    if not (source/'engine/libbasin.so').is_file():
        raise ValueError('--source must be the trusted built v31vk directory')
    target = args.output.absolute()
    if target.exists():
        raise ValueError('output already exists')
    if not 20 <= args.time < 30:
        raise ValueError('this SNL profile requires shot 2 (20 <= time < 30)')
    replay = args.mode == 'play'
    decoded = []
    updates = snl_data.extract(args.input, decoded)
    draws = commands(decoded)
    if len(updates) != 79 or updates[-1][0] != 77 or updates[-1][3] != 33:
        raise ValueError('unexpected SNL submission layout')
    with tempfile.TemporaryDirectory(dir=target.parent) as directory:
        root = Path(directory)
        plan, raw, done = root/'plan', root/'mapped', root/'done'
        if replay:
            # Do not apply any of the GPU output/readback records.
            updates = [row for row in updates if row[3] < 32]
            with raw.open('wb') as f:
                for _, _, payload, _ in updates:
                    f.write(payload)
        plan.write_text(''.join(f'{m} {off} {len(payload)} {s}\n'
                                for m, off, payload, s in updates))
        (root/'commands').write_text(json.dumps(draws))
        env = dict(os.environ, VK_INSTANCE_LAYERS='VK_LAYER_MTK_snl',
                   VK_LAYER_PATH=str(ROOT/'native'), SNL_PLAN=str(plan), SNL_DATA=str(raw),
                   SNL_DONE=str(done), SNL_MODE='replay' if replay else 'record',
                   OPENBLAS_NUM_THREADS='1', OMP_NUM_THREADS='1', BACKEND='system')
        subprocess.run([args.python, ROOT/'snl_runner.py', root/'commands', str(args.time), root],
                       cwd=source, env=env, check=True)
        if not done.exists() or done.read_text().strip() != 'ok':
            raise ValueError('incomplete SNL memory capture or restore')
        if replay:
            os.link(root/'frame_000.png', target)
        else:
            replacement = []
            with raw.open('rb') as f:
                for m, off, previous, s in updates:
                    data = f.read(len(previous))
                    if len(data) != len(previous):
                        raise ValueError('short SNL mapped data')
                    # Deliberately omit the frame pixels. The player must render them.
                    if m == 77:
                        data = bytes(len(data))
                    replacement.append((m, off, data, s))
            snl_data.replace(args.input, root/'delta.pvrcbn', replacement)
            os.link(root/'delta.pvrcbn', target)
    print(json.dumps(dict(profile='SNL-source-assisted', calls=len(draws),
                          mapped_updates=len(updates), output=str(target))))


def register(subs):
    p = subs.add_parser('snl', help='source-assisted Aster Basin v3.1 regression only')
    p.add_argument('mode', choices=['record', 'play'])
    p.add_argument('input', type=Path, help='reference .pvrcbn with matching Vulkan state')
    p.add_argument('--source', type=Path, required=True, help='trusted v31vk directory')
    p.add_argument('--python', default=sys.executable, help='Python with scene dependencies')
    p.add_argument('--time', type=float, default=29.25, help='scene setup time in seconds')
    p.add_argument('-o', '--output', type=Path, required=True, help='new .pvrcbn (record) or .png (play)')
    p.set_defaults(func=execute)
