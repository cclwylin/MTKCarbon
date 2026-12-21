// Vulkan 1.0 worker for compute.py. The front end validates the shader and
// complete call stream. Input: 6 little-endian u32s, SPIR-V, staging bytes.
// Only invoke on trusted input. Output: staging bytes after the dispatch.
#include "compute.hpp"

namespace compute {
void readBytes(void* ptr, size_t bytes) {
    if (!std::cin.read(static_cast<char*>(ptr), bytes))
        throw std::runtime_error("incomplete compute input");
}

Work readWork() {
    std::array<uint32_t, 6> header{};
    readBytes(header.data(), sizeof(header));
    const auto [codeSize, size, limit, x, y, z] = header;
    checkDimensions(codeSize, size, limit, x, y, z);
    Work w{size, limit, x, y, z, std::vector<uint32_t>(codeSize / 4),
           std::vector<uint32_t>(size / 4)};
    readBytes(w.code.data(), codeSize);
    readBytes(w.input.data(), size);
    if (std::cin.peek() != EOF) throw std::runtime_error("trailing compute input");
    return w;
}
} // namespace compute

int main() {
    try {
        compute::run(compute::readWork());
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
