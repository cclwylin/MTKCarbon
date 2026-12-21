// Sascha Willems GLSL triangle. stdin is <II4fIII, vertices, indices, three uniform matrices,
// followed by the checked vertex and fragment SPIR-V. stdout is raw RGBA8.
#include "indexed_worker.hpp"

int main() {
    return indexed::replay<false>();
}
