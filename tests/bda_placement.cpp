// Check the observer against a stub device. No mappings or GPU work required.
#include "deqp_cs/observe.cpp"
#include <cassert>
#include <sys/wait.h>

template<class F> static void expectRejected(F call) {
    pid_t pid = fork();
    assert(pid >= 0);
    if (!pid) {
        std::freopen("/dev/null", "w", stderr);
        call();
        _exit(0);
    }
    int status = 0;
    pid_t child = waitpid(pid, &status, 0);
    assert(child == pid && WIFEXITED(status) && WEXITSTATUS(status) == 3);
}

int main() {
    auto memory = reinterpret_cast<VkDeviceMemory>(1);
    auto buffer = reinterpret_cast<VkBuffer>(2);
    auto other = reinterpret_cast<VkBuffer>(3);
    // A non-dereferenced token representing the allocation. Only its first
    // 192 bytes may be used, regardless of the page size on import.
    pages[memory] = {reinterpret_cast<void *>(bdaStart), 4096, 192, 1, false};
    buffers[buffer] = buffers[other] = {64, VK_NULL_HANDLE, 0};
    bufferRequirements = [](VkDevice, VkBuffer, VkMemoryRequirements *req) {
        *req = {128, 64, 2}; // Required extent exceeds the buffer's 64 bytes.
    };
    nextBindBufferMemory = [](VkDevice, VkBuffer, VkDeviceMemory, VkDeviceSize) {
        return VK_SUCCESS;
    };
    expectRejected([&] { BindBufferMemory(nullptr, buffer, memory, 32); });
    expectRejected([&] { BindBufferMemory(nullptr, buffer, memory, 128); });
    expectRejected([&] {
        pages.at(memory).memoryType = 0;
        BindBufferMemory(nullptr, buffer, memory, 64);
    });
    VkResult result = BindBufferMemory(nullptr, buffer, memory, 64);
    assert(result == VK_SUCCESS && pages.at(memory).bound);
    assert(buffers.at(buffer).memory == memory && buffers.at(buffer).offset == 64);
    expectRejected([&] { BindBufferMemory(nullptr, other, memory, 0); });

    VkBufferDeviceAddressInfo query{VK_STRUCTURE_TYPE_BUFFER_DEVICE_ADDRESS_INFO, nullptr, buffer};
    nextGetBufferDeviceAddress = [](VkDevice, const VkBufferDeviceAddressInfo *) -> VkDeviceAddress {
        return bdaStart;
    };
    expectRejected([&] { GetBufferDeviceAddress(nullptr, &query); });
    nextGetBufferDeviceAddress = [](VkDevice, const VkBufferDeviceAddressInfo *) -> VkDeviceAddress {
        return bdaStart + 64;
    };
    VkDeviceAddress actual = GetBufferDeviceAddress(nullptr, &query);
    assert(actual == bdaStart + 64 && addressQueries == 1);
}
