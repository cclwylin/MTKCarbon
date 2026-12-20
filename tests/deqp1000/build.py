#!/usr/bin/env python3
"""Build a stand-alone 1000-frame adapter for the VK-GL-CTS SimpleDraw case."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
from urllib.request import urlopen


REVISION = 'c9056165c920332b4a208142a567b50b7fe3ed51'
BASE = f'https://raw.githubusercontent.com/KhronosGroup/VK-GL-CTS/{REVISION}/external/vulkancts/'
INPUTS = {
    'modules/vulkan/draw/vktDrawSimpleTest.cpp':
        '425273f9b9ff37e9d8301b8bd2eed53a4b49e66c0ca04ac1817f7705ea2c9bb6',
    'data/vulkan/draw/VertexFetch.vert':
        'c1d9c988847b4f09449719c5668a81cab8b90419eaca6376e8ca674647a7453e',
    'data/vulkan/draw/VertexFetch.frag':
        'ac6b83fdef00efd718249742e60b916ae68fb9fb890258db1b8104b765248a39',
}


def sources(folder, checkout):
    for name, digest in INPUTS.items():
        dest = folder / Path(name).name
        if checkout:
            raw = (checkout / 'external/vulkancts' / name).read_bytes()
        elif dest.exists():
            raw = dest.read_bytes()
        else:
            with urlopen(BASE + name, timeout=30) as response:
                raw = response.read()
        if hashlib.sha256(raw).hexdigest() != digest:
            raise ValueError(f'expected {name} from VK-GL-CTS {REVISION}')
        if not dest.exists() or dest.read_bytes() != raw:
            dest.write_bytes(raw)


def adapt(text):
    """Compile the CTS vertex builder, render-pass bind sequence and draw switch.

    Drop the test registration, framework setup, dynamic path and validation.
    Replace the framework's Vulkan dispatch methods with their C equivalents.
    """
    license_header = text[:text.index('#include')]
    vertices = text[text.index('    m_data.push_back'):text.index('    initialize();')]
    start = text.index('        m_vk.cmdBindVertexBuffers(*m_cmdBuffer', text.index('        beginLegacyRender'))
    bindings = text[start:text.index('        endLegacyRender', start)]
    start = text.index('void SimpleDraw::draw(')
    draw = text[start:text.index('SimpleDrawInstanced::SimpleDrawInstanced', start)]
    code = '''
struct SimpleDraw {
    static constexpr auto m_topology = VK_PRIMITIVE_TOPOLOGY_TRIANGLE_LIST;
    std::vector<VertexElementData> m_data;
    SimpleDraw() {
''' + vertices + '''
    }
    void draw(VkCommandBuffer, uint32_t instanceCount = 1u, uint32_t firstInstance = 0u);
    void record(VkCommandBuffer cmd, VkPipeline pipeline, VkBuffer vertexBuffer) {
        const VkDeviceSize vertexBufferOffset = 0;
''' + bindings + '''
    }
};
''' + draw
    for old, new in [
        ('vk::', ''), ('tcu::Vec4', 'Vec4'), ('tcu::RGBA::blue().toVec()', 'Vec4(0, 0, 1, 1)'),
        ('VK_PRIMITIVE_TOPOLOGY_LAST', 'VK_PRIMITIVE_TOPOLOGY_MAX_ENUM'),
        ('DE_FATAL(', 'throw std::runtime_error('), ('m_vk.cmd', 'vkCmd'),
        ('*m_cmdBuffer', 'cmd'), ('*m_pipeline', 'pipeline'),
    ]:
        code = code.replace(old, new)
    return license_header + '// Modified for the stand-alone MTKCarbon test harness.\n' + code


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument('build_dir', type=Path)
    ap.add_argument('--cts', type=Path, help='local checkout of pinned VK-GL-CTS instead of downloading')
    args = ap.parse_args()
    out = args.build_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    sources(out, args.cts)
    (out / 'SimpleDraw.inc').write_text(adapt((out / 'vktDrawSimpleTest.cpp').read_text()))
    for stage in ('vert', 'frag'):
        subprocess.run(['glslangValidator', '-V', '--vn', stage, f'VertexFetch.{stage}',
                        '-o', f'{stage}.inc'], cwd=out, check=True)
    subprocess.run([os.environ.get('CXX', 'c++'), '-std=c++17', '-O2', '-I', str(out),
                    str(Path(__file__).resolve().with_name('batch.cpp')), '-lvulkan',
                    '-o', str(out / 'deqp1000')], check=True)


if __name__ == '__main__':
    main()
