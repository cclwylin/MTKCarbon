// Exercise fd resolution and lifetime without submitting Vulkan calls.
#include "../native/stream.hpp"
#include <cassert>
#include <cerrno>

template <class F> static void rejects(F f) {
    try {
        f();
        assert(false);
    } catch (const std::runtime_error &) {
    }
}

static bool closed(int fd) {
    return fcntl(fd, F_GETFD) == -1 && errno == EBADF;
}

int main() {
    // The constructor expects a nonempty stream. No calls are executed here.
    Stream stream(__FILE__, "/dev/null");
    auto device = reinterpret_cast<VkDevice>(1);
    auto other = reinterpret_cast<VkDevice>(2);
    auto a = reinterpret_cast<VkDeviceMemory>(3);
    auto b = reinterpret_cast<VkDeviceMemory>(4);
    auto type = VK_EXTERNAL_MEMORY_HANDLE_TYPE_OPAQUE_FD_BIT;
    VkMemoryGetFdInfoKHR get{VK_STRUCTURE_TYPE_MEMORY_GET_FD_INFO_KHR, nullptr, a, type};
    VkImportMemoryFdInfoKHR in{VK_STRUCTURE_TYPE_IMPORT_MEMORY_FD_INFO_KHR, nullptr, type, 0};
    VkMemoryDedicatedAllocateInfo dedicated{VK_STRUCTURE_TYPE_MEMORY_DEDICATED_ALLOCATE_INFO, &in,
                                            VK_NULL_HANDLE, VK_NULL_HANDLE};
    VkMemoryAllocateInfo info{VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO, &dedicated, 4096, 0};
    auto load = [&](VkDevice context, int token) {
        in.fd = token;
        Stream::Descriptor duplicate;
        stream.importFd(context, &info, duplicate);
        int flags = fcntl(in.fd, F_GETFD);
        assert(in.fd == duplicate.fd && flags >= 0 && (flags & FD_CLOEXEC));
    };
    rejects([&] { load(device, 0); });
    rejects([&] { stream.exportFd(device, &get, -1); });
    int pipeFds[2];
    assert(pipe(pipeFds) == 0);
    const int original = pipeFds[0];
    *stream.exportFd(device, &get, 80) = original;
    {
        Stream::Descriptor duplicate;
        in.fd = 80;
        stream.importFd(device, &info, duplicate);
        assert(duplicate.fd != original && duplicate.fd == in.fd);
        char c;
        assert(write(pipeFds[1], "a", 1) == 1);
        assert(read(duplicate.fd, &c, 1) == 1 && c == 'a');
    }
    assert(closed(in.fd) && !closed(original));
    load(device, 81); // dup/SCM_RIGHTS of one unambiguous allocation
    assert(closed(in.fd));
    int first = dup(original);
    int second = dup(original);
    assert(first >= 0 && second >= 0);
    *stream.exportFd(device, &get, 82) = first;
    *stream.exportFd(device, &get, 82) = second; // token reused
    assert(closed(first) && !closed(second));
    load(device, 83); // both exports are from the same allocation
    rejects([&] { load(device, -1); });
    rejects([&] { load(other, 80); });
    in.handleType = VK_EXTERNAL_MEMORY_HANDLE_TYPE_DMA_BUF_BIT_EXT;
    rejects([&] { load(device, 80); });
    in.handleType = type;
    get.memory = b;
    *stream.exportFd(device, &get, 84) = pipeFds[1];
    rejects([&] { load(device, 81); }); // ambiguous
    load(device, 80); // exact match is still possible
    stream.forgetExports(device, a);
    assert(closed(original) && closed(second) && !closed(pipeFds[1]));
    stream.retire(device);
    assert(closed(pipeFds[1]));
    rejects([&] { load(device, 84); });
}
