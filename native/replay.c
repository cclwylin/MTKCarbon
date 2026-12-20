/* Headless Vulkan 1.0 transfer player. Input fields are decimal, except for
 * update's hex bytes. All captured IDs are labels, never native addresses.
 *   buffer id size
 *   fill id offset size value
 *   update id offset size hex
 *   host id offset size hex (mapped memory write)
 *   copy src_id dst_id src_offset dst_offset size
 * Output is one "id hex" line per buffer, in creation order. */
#include <vulkan/vulkan.h>
#include <errno.h>
#include <inttypes.h>
#include <stdbool.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

enum { MAX_BYTES = 64 * 1024 * 1024, MAX_BUFFERS = 4096, MAX_UPDATE = 65536 };

typedef struct {
    uint64_t id, size;
    VkBuffer handle;
    VkDeviceMemory memory;
    unsigned char *bytes;
} Buffer;

static VkInstance instance;
static VkDevice device;
static VkQueue queue;
static VkCommandPool pool;
static VkCommandBuffer cmd;
static VkPhysicalDeviceMemoryProperties memory;
static uint32_t allocation_limit;
static Buffer buffers[MAX_BUFFERS];
static unsigned count, pending;
static uint64_t total_bytes, line_number;

static void cleanup(void) {
    if (device) {
        vkDeviceWaitIdle(device);
        vkDestroyCommandPool(device, pool, NULL);
        for (unsigned i = 0; i < count; ++i) {
            Buffer *b = &buffers[i];
            if (b->bytes) vkUnmapMemory(device, b->memory);
            vkDestroyBuffer(device, b->handle, NULL);
            vkFreeMemory(device, b->memory, NULL);
        }
        vkDestroyDevice(device, NULL);
    }
    if (instance) vkDestroyInstance(instance, NULL);
}

static void fail(const char *message) {
    fprintf(stderr, "replay (line %" PRIu64 "): %s\n", line_number, message);
    exit(EXIT_FAILURE);
}

#define CHECK(call) do { VkResult status = (call); if (status != VK_SUCCESS) { \
    fprintf(stderr, "%s returned %d\n", #call, status); \
    fail("Vulkan operation failed"); \
} } while (0)

static void initialize(void) {
    VkInstanceCreateInfo ici = {.sType = VK_STRUCTURE_TYPE_INSTANCE_CREATE_INFO};
    CHECK(vkCreateInstance(&ici, NULL, &instance));
    VkPhysicalDevice physical;
    uint32_t n = 1;
    VkResult status = vkEnumeratePhysicalDevices(instance, &n, &physical);
    if ((status != VK_SUCCESS && status != VK_INCOMPLETE) || !n)
        fail("no Vulkan device available");
    VkPhysicalDeviceProperties props;
    vkGetPhysicalDeviceProperties(physical, &props);
    allocation_limit = props.limits.maxMemoryAllocationCount;
    vkGetPhysicalDeviceMemoryProperties(physical, &memory);

    vkGetPhysicalDeviceQueueFamilyProperties(physical, &n, NULL);
    VkQueueFamilyProperties *families = calloc(n, sizeof(*families));
    if (!families) fail("failed to allocate queue list");
    vkGetPhysicalDeviceQueueFamilyProperties(physical, &n, families);
    uint32_t family = 0;
    while (family < n &&
           !(families[family].queueFlags & (VK_QUEUE_GRAPHICS_BIT | VK_QUEUE_COMPUTE_BIT)))
        ++family;
    free(families);
    if (family == n) fail("no suitable queue family");

    float priority = 1.f;
    VkDeviceQueueCreateInfo qi = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_QUEUE_CREATE_INFO,
        .queueFamilyIndex = family, .queueCount = 1, .pQueuePriorities = &priority
    };
    VkDeviceCreateInfo di = {
        .sType = VK_STRUCTURE_TYPE_DEVICE_CREATE_INFO,
        .queueCreateInfoCount = 1, .pQueueCreateInfos = &qi
    };
    CHECK(vkCreateDevice(physical, &di, NULL, &device));
    vkGetDeviceQueue(device, family, 0, &queue);
    VkCommandPoolCreateInfo pi = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_POOL_CREATE_INFO, .queueFamilyIndex = family
    };
    CHECK(vkCreateCommandPool(device, &pi, NULL, &pool));
    VkCommandBufferAllocateInfo ai = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_ALLOCATE_INFO,
        .commandPool = pool, .commandBufferCount = 1
    };
    CHECK(vkAllocateCommandBuffers(device, &ai, &cmd));
}

static Buffer *lookup(uint64_t id) {
    for (unsigned i = 0; i < count; ++i)
        if (buffers[i].id == id) return &buffers[i];
    return NULL;
}

static void create_buffer(uint64_t id, uint64_t size) {
    if (lookup(id)) fail("duplicate buffer id");
    if (count >= MAX_BUFFERS || count >= allocation_limit) fail("too many buffers");
    if (!size || size > MAX_BYTES - total_bytes) fail("invalid size or 64 MiB limit exceeded");
    total_bytes += size;
    Buffer *b = &buffers[count++];
    b->id = id;
    b->size = size;
    VkBufferCreateInfo bi = {
        .sType = VK_STRUCTURE_TYPE_BUFFER_CREATE_INFO, .size = size,
        .usage = VK_BUFFER_USAGE_TRANSFER_SRC_BIT | VK_BUFFER_USAGE_TRANSFER_DST_BIT
    };
    CHECK(vkCreateBuffer(device, &bi, NULL, &b->handle));
    VkMemoryRequirements req;
    vkGetBufferMemoryRequirements(device, b->handle, &req);
    VkMemoryPropertyFlags flags = VK_MEMORY_PROPERTY_HOST_VISIBLE_BIT |
                                  VK_MEMORY_PROPERTY_HOST_COHERENT_BIT;
    unsigned i;
    for (i = 0; i < memory.memoryTypeCount; ++i)
        if ((req.memoryTypeBits & (1u << i)) &&
            (memory.memoryTypes[i].propertyFlags & flags) == flags) break;
    if (i == memory.memoryTypeCount) fail("host-visible coherent memory required");
    VkMemoryAllocateInfo ai = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_ALLOCATE_INFO,
        .allocationSize = req.size, .memoryTypeIndex = i
    };
    CHECK(vkAllocateMemory(device, &ai, NULL, &b->memory));
    CHECK(vkBindBufferMemory(device, b->handle, b->memory, 0));
    void *ptr;
    CHECK(vkMapMemory(device, b->memory, 0, size, 0, &ptr));
    b->bytes = ptr;
    memset(ptr, 0, size);
}

/* Limit driver-side storage for inline update data to 128 commands per batch. */
static void submit(void) {
    if (!pending) return;
    CHECK(vkEndCommandBuffer(cmd));
    VkSubmitInfo si = {
        .sType = VK_STRUCTURE_TYPE_SUBMIT_INFO, .commandBufferCount = 1, .pCommandBuffers = &cmd
    };
    CHECK(vkQueueSubmit(queue, 1, &si, VK_NULL_HANDLE));
    CHECK(vkQueueWaitIdle(queue));
    CHECK(vkResetCommandPool(device, pool, 0));
    pending = 0;
}

static void begin_transfer(void) {
    if (pending) return;
    VkCommandBufferBeginInfo bi = {
        .sType = VK_STRUCTURE_TYPE_COMMAND_BUFFER_BEGIN_INFO,
        .flags = VK_COMMAND_BUFFER_USAGE_ONE_TIME_SUBMIT_BIT
    };
    CHECK(vkBeginCommandBuffer(cmd, &bi));
}

static void end_transfer(void) {
    /* Preserve program order including read-after-write and write-after-read,
     * and make writes readable from the coherent mapping after queue idle. */
    VkMemoryBarrier barrier = {
        .sType = VK_STRUCTURE_TYPE_MEMORY_BARRIER,
        .srcAccessMask = VK_ACCESS_TRANSFER_WRITE_BIT,
        .dstAccessMask = VK_ACCESS_TRANSFER_READ_BIT | VK_ACCESS_TRANSFER_WRITE_BIT |
                         VK_ACCESS_HOST_READ_BIT
    };
    vkCmdPipelineBarrier(cmd, VK_PIPELINE_STAGE_TRANSFER_BIT,
                         VK_PIPELINE_STAGE_TRANSFER_BIT | VK_PIPELINE_STAGE_HOST_BIT,
                         0, 1, &barrier, 0, NULL, 0, NULL);
    if (++pending == 128) submit();
}

static Buffer *range(uint64_t id, uint64_t offset, uint64_t size) {
    Buffer *b = lookup(id);
    if (!b) fail("unknown buffer id");
    if (!size || offset > b->size || size > b->size - offset)
        fail("empty or out-of-bounds buffer range");
    return b;
}

static uint64_t number(const char *s) {
    if (*s < '0' || *s > '9') fail("expected unsigned decimal integer");
    char *end;
    errno = 0;
    uintmax_t value = strtoumax(s, &end, 10);
    if (errno || *end || value > UINT64_MAX) fail("invalid integer");
    return (uint64_t)value;
}

static unsigned digit(char c) {
    if (c >= '0' && c <= '9') return c - '0';
    if (c >= 'a' && c <= 'f') return c - 'a' + 10;
    if (c >= 'A' && c <= 'F') return c - 'A' + 10;
    fail("invalid hex digit");
    return 0;
}

static void command(char *line) {
    const char *fields[6];
    unsigned n = 0;
    for (char *s = strtok(line, " \t\r"); s; s = strtok(NULL, " \t\r")) {
        if (n == 6) fail("too many fields");
        fields[n++] = s;
    }
    if (!n) return;
    if (n == 3 && !strcmp(fields[0], "buffer")) {
        create_buffer(number(fields[1]), number(fields[2]));
        return;
    }
    if (n == 6 && !strcmp(fields[0], "copy")) {
        uint64_t so = number(fields[3]), dst_off = number(fields[4]), size = number(fields[5]);
        Buffer *src = range(number(fields[1]), so, size);
        Buffer *dst = range(number(fields[2]), dst_off, size);
        if (src == dst && so < dst_off + size && dst_off < so + size)
            fail("overlapping copy");
        VkBufferCopy region = { .srcOffset = so, .dstOffset = dst_off, .size = size };
        begin_transfer();
        vkCmdCopyBuffer(cmd, src->handle, dst->handle, 1, &region);
    } else if (n == 5 && (!strcmp(fields[0], "fill") || !strcmp(fields[0], "update") || !strcmp(fields[0], "host"))) {
        uint64_t offset = number(fields[2]), size = number(fields[3]);
        Buffer *b = range(number(fields[1]), offset, size);
        if (strcmp(fields[0], "host") && ((offset | size) & 3)) fail("fill/update requires four-byte alignment");
        if (!strcmp(fields[0], "fill")) {
            uint64_t value = number(fields[4]);
            if (value > UINT32_MAX) fail("fill value exceeds 32 bits");
            begin_transfer();
            vkCmdFillBuffer(cmd, b->handle, offset, size, (uint32_t)value);
        } else {
            const char *hex = fields[4];
            if (size > MAX_UPDATE || strlen(hex) != 2 * size) fail("invalid update length");
            unsigned char bytes[MAX_UPDATE];
            for (size_t i = 0; i < size; ++i)
                bytes[i] = (unsigned char)(digit(hex[i*2]) * 16 + digit(hex[i*2+1]));
            if (!strcmp(fields[0], "host")) {
                submit();
                memcpy(b->bytes + offset, bytes, size);
                return;
            }
            begin_transfer();
            vkCmdUpdateBuffer(cmd, b->handle, offset, size, bytes);
        }
    } else {
        fail("unexpected command or field count");
    }
    end_transfer();
}

static void readback(const Buffer *b) {
    const char hex[] = "0123456789abcdef";
    char chunk[8192];
    printf("%" PRIu64 " ", b->id);
    size_t used = 0;
    for (size_t i = 0; i < b->size; ++i) {
        chunk[used++] = hex[b->bytes[i] >> 4];
        chunk[used++] = hex[b->bytes[i] & 15];
        if (used == sizeof(chunk) || i + 1 == b->size) {
            if (fwrite(chunk, 1, used, stdout) != used) fail("write failed");
            used = 0;
        }
    }
    putchar('\n');
}

int main(void) {
    if (atexit(cleanup)) fail("could not register cleanup");
    initialize();
    static char line[2 * MAX_UPDATE + 128];
    for (;;) {
        ++line_number;
        size_t len = 0;
        int ch;
        while ((ch = getchar()) != EOF && ch != '\n') {
            if (!ch || len == sizeof(line) - 1) fail("NUL or excessive line length");
            line[len++] = (char)ch;
        }
        if (ferror(stdin)) fail("read failed");
        line[len] = '\0';
        command(line);
        if (ch == EOF) break;
    }
    if (!count) fail("no buffers");
    submit();
    for (unsigned i = 0; i < count; ++i) readback(&buffers[i]);
    if (fflush(stdout) || ferror(stdout)) fail("write failed");
    return 0;
}
