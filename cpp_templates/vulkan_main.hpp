// Read a single frame or offscreen buffer through the local Vulkan layer.
// Keep stdout exclusively for the raw readback.
#pragma once
#include <cstdio>
#include <cstdlib>
#include <iostream>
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
    if constexpr (!linearReadback && !stagingBytes) {
        std::ifstream shape(extent);
        if (!(shape >> width >> height) || !width || !height || width > 4096 || height > 4096)
            throw std::runtime_error("missing or invalid extent. Check the local Vulkan readback layer");
    }
    std::ifstream pixels(image, std::ios::binary | std::ios::ate);
    const std::streamsize size = stagingBytes ? stagingBytes : width * height * 4;
    if (!pixels || pixels.tellg() != size)
        throw std::runtime_error("incomplete frame readback");
    pixels.seekg(0);
    std::vector<char> bytes(size);
    if (!pixels.read(bytes.data(), size))
        throw std::runtime_error("cannot read frame");
    if (!std::cout.write(bytes.data(), bytes.size()).flush())
        throw std::runtime_error("cannot write frame to stdout");
}
// A transient upload can reuse tokens later assigned to persistent buffers.
// Replaying it must not discard the live bindings needed by draws or teardown.
struct Bindings {
    decltype(Stream::live) live;
    decltype(Stream::sizes) sizes;
    decltype(Stream::mapped) mapped;
};

struct State {
    std::unique_ptr<Bindings> saved;
    Scratch scratch;
    std::string image = scratch.path + "/frame.raw";
    std::string extent = scratch.path + "/extent";
    std::unique_ptr<Stream> stream;
    std::streampos uploads{}, checkpoint{};
    unsigned iteration = 0;
};

static std::unique_ptr<State> state;

static void waitForGPU(Stream& s) {
    for (const auto& entry : s.physicalDevices)
        s.require(vkDeviceWaitIdle(entry.first) == VK_SUCCESS, "device wait failed");
}
} // namespace frame_output

Stream& createState() {
    using namespace frame_output;
    if (state) throw std::runtime_error("already initialized");
    state = std::make_unique<State>();
    const auto& image = state->image;
    const auto& extent = state->extent;
    // Resolve both assets and the layer relative to this Linux executable.
    std::filesystem::current_path(std::filesystem::canonical("/proc/self/exe").parent_path());
    frame_output::configure("VK_LAYER_PATH", ".");
    if constexpr (stagingBytes) {
        frame_output::configure("VK_INSTANCE_LAYERS", "VK_LAYER_MTKCarbon_check");
        frame_output::configure("MTK_CHECK_SIZE", std::to_string(stagingBytes));
        frame_output::configure("MTK_CHECK_ORDINAL", std::to_string(stagingOrdinal));
        frame_output::configure("MTK_CHECK_FRAMES", "1");
        frame_output::configure("MTK_CHECK_SKIP", "0");
        frame_output::configure("MTK_CHECK_STRIDE", "1");
        frame_output::configure("MTK_CHECK_RAW", image);
    } else if constexpr (linearReadback) {
        frame_output::configure("VK_INSTANCE_LAYERS", "VK_LAYER_MTK_render_check");
        frame_output::configure("MTK_RENDER_RAW", image);
    } else {
        frame_output::configure("VK_INSTANCE_LAYERS", "VK_LAYER_MTK_rgba");
        frame_output::configure("MTK_RGBA_FRAMES", "1");
        frame_output::configure("MTK_RGBA_LAST_ONLY", "0");
        frame_output::configure("MTK_RGBA", image);
        frame_output::configure("MTK_RGBA_EXTENT", extent);
    }
    state->stream = std::make_unique<Stream>("parameters.bin", "uploads.bin");
    state->stream->init();
    return *state->stream;
}

bool repeating() {
    return frame_output::state->iteration != 0;
}

// Reuse the initial compute result. Consume the previous graphics signal
// and make that same result available to the next graphics submission.
void restoreHandoff(Stream& s, VkQueue queue, VkSemaphore done, VkSemaphore ready) {
    const VkPipelineStageFlags stage = VK_PIPELINE_STAGE_ALL_COMMANDS_BIT;
    VkSubmitInfo submit{};
    submit.sType = VK_STRUCTURE_TYPE_SUBMIT_INFO;
    submit.waitSemaphoreCount = 1;
    submit.pWaitSemaphores = &done;
    submit.pWaitDstStageMask = &stage;
    submit.signalSemaphoreCount = 1;
    submit.pSignalSemaphores = &ready;
    s.require(vkQueueSubmit(queue, 1, &submit, VK_NULL_HANDLE) == VK_SUCCESS, "ROI semaphore reset failed");
}

// Called after device idle. A capture can wait on a fence from a previous
// frame even when this particular frame never submits work on that fence.
void restoreFence(Stream& s, VkQueue queue, VkFence fence, bool signalled) {
    s.require(s.physicalDevices.size() == 1, "expected one device for ROI fences");
    const auto device = s.physicalDevices.begin()->first;
    const auto status = vkGetFenceStatus(device, fence);
    s.require(status == VK_SUCCESS || status == VK_NOT_READY, "fence status failed");
    if (signalled && status == VK_NOT_READY)
        s.require(vkQueueSubmit(queue, 0, nullptr, fence) == VK_SUCCESS, "fence signal failed");
    if (!signalled && status == VK_SUCCESS)
        s.require(vkResetFences(device, 1, &fence) == VK_SUCCESS, "fence reset failed");
}

void markCheckpoint(Stream& s) {
    frame_output::state->checkpoint = s.data.tellg();
}

void seekCheckpoint(Stream& s) {
    auto& saved = frame_output::state->saved;
    saved = std::make_unique<frame_output::Bindings>();
    saved->live = s.live;
    saved->sizes = s.sizes;
    saved->mapped = s.mapped;
    s.data.clear();
    s.data.seekg(frame_output::state->checkpoint);
    s.require(bool(s.data), "cannot rewind GPU checkpoint");
}

void seekFrame(Stream& s) {
    if (auto saved = std::move(frame_output::state->saved)) {
        s.live.swap(saved->live);
        s.sizes.swap(saved->sizes);
        s.mapped.swap(saved->mapped);
    }
    s.data.clear();
    s.data.seekg(frame_output::state->uploads);
    s.require(bool(s.data), "cannot rewind ROI uploads");
}

Stream& beginFrame() {
    using namespace frame_output;
    Stream& s = *state->stream;
    if (!repeating()) {
        state->uploads = s.data.tellg();
    } else {
        waitForGPU(s);
        seekFrame(s);
    }
    // Missing readbacks must never reuse a previous iteration's file.
    fs::remove(state->image);
    fs::remove(state->extent);
    s.presents = 0;
    return s;
}

void readFrame() {
    using namespace frame_output;
    Stream& s = *state->stream;
    s.require(s.presents == (linearReadback || stagingBytes ? 0u : 1u), "incorrect presentation count");
    writePixels(state->extent, state->image);
    ++state->iteration;
}

Stream& finishFrames() {
    using namespace frame_output;
    waitForGPU(*state->stream);
    return *state->stream;
}

void destroyState() {
    using namespace frame_output;
    Stream& s = *state->stream;
    s.require(s.instanceOf.empty() && s.owners.empty(), "incomplete Vulkan teardown");
    s.require(s.data.peek() == EOF && s.data.eof() && !s.data.bad(), "incomplete upload stream");
    state.reset();
}
