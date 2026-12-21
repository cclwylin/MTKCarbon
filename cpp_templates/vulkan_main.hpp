// Read a single presented or linear image through the local Vulkan layer.
// Keep stdout exclusively for the tightly packed RGBA8 pixels.
#pragma once
#include <cstdio>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <stdexcept>
#include <string>
#include <vector>

namespace frame_output {
namespace fs = std::filesystem;

struct Scratch {
    std::string path = (fs::absolute(fs::temp_directory_path()) / "vk-frame-XXXXXX").string();

    Scratch() {
        if (!mkdtemp(path.data()))
            throw std::runtime_error("cannot create private readback directory");
    }
    Scratch(const Scratch&) = delete;
    Scratch& operator=(const Scratch&) = delete;
    ~Scratch() {
        std::error_code ignored;
        fs::remove_all(path, ignored);
    }
};

inline void configure(const char* key, const std::string& value) {
    if (setenv(key, value.c_str(), 1))
        throw std::runtime_error(std::string("cannot set ") + key);
}

inline void writePixels(const std::string& extent, const std::string& image) {
    unsigned width = 1024, height = 1024;
    if constexpr (!linearReadback) {
        std::ifstream shape(extent);
        if (!(shape >> width >> height) || !width || !height || width > 4096 || height > 4096)
            throw std::runtime_error("missing or invalid extent. Check the local Vulkan readback layer");
    }
    std::ifstream pixels(image, std::ios::binary | std::ios::ate);
    const std::streamsize size = width * height * 4;
    if (!pixels || pixels.tellg() != size)
        throw std::runtime_error("incomplete RGBA8 frame");
    pixels.seekg(0);
    std::vector<char> bytes(size);
    if (!pixels.read(bytes.data(), size))
        throw std::runtime_error("cannot read RGBA8 frame");
    if (std::fwrite(bytes.data(), 1, bytes.size(), stdout) != bytes.size() || std::fflush(stdout))
        throw std::runtime_error("cannot write RGBA8 frame to stdout");
}
} // namespace frame_output

int main() {
    try {
        frame_output::Scratch scratch;
        const auto image = scratch.path + "/frame.rgba";
        const auto extent = scratch.path + "/extent";
        // Resolve both assets and the layer relative to this Linux executable.
        std::filesystem::current_path(std::filesystem::canonical("/proc/self/exe").parent_path());
        frame_output::configure("VK_LAYER_PATH", ".");
        if constexpr (linearReadback) {
            frame_output::configure("VK_INSTANCE_LAYERS", "VK_LAYER_MTK_render_check");
            frame_output::configure("MTK_RENDER_RAW", image);
        } else {
            frame_output::configure("VK_INSTANCE_LAYERS", "VK_LAYER_MTK_rgba");
            frame_output::configure("MTK_RGBA_FRAMES", "1");
            frame_output::configure("MTK_RGBA_LAST_ONLY", "0");
            frame_output::configure("MTK_RGBA", image);
            frame_output::configure("MTK_RGBA_EXTENT", extent);
        }
        {
            Stream s("parameters.bin", "uploads.bin");
            s.init();
            render(s);
            s.require(s.presents == (linearReadback ? 0u : 1u) && s.instanceOf.empty() && s.owners.empty(),
                      "incorrect presentation count or incomplete Vulkan teardown");
            s.require(s.data.peek() == EOF && s.data.eof() && !s.data.bad(), "incomplete upload stream");
        }
        frame_output::writePixels(extent, image);
    } catch (const std::exception& e) {
        std::fprintf(stderr, "Frame replay failed: %s\n", e.what());
        return 1;
    }
    return 0;
}
