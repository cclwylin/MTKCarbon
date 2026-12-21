// Sascha Willems GLSL render_headless. stdin is <II4f3I2I, vertices, indices, three pushed MVP matrices,
// followed by the checked vertex and fragment SPIR-V. stdout is raw RGBA8.
#include "indexed_worker.hpp"

int main() {
    return indexed::replay<true>();
}
