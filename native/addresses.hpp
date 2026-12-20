#pragma once

#include <cstddef>
#include <cstdint>
#include <cstring>
#include <limits>
#include <map>
#include <stdexcept>

// Recorded device addresses are integers, never host pointers. Keep this
// table local to one device and replay, including its most recent queries.
class Addresses {
    struct Range {
        uint64_t live;
        uint64_t last;  // Inclusive recorded address.
    };
    std::map<uint64_t, Range> ranges;

    uint64_t lookup(uint64_t address) const {
        auto it = ranges.upper_bound(address);
        if (it == ranges.begin()) return 0;
        --it;
        if (address > it->second.last) return 0;
        return it->second.live + (address - it->first);
    }

public:
    void remember(uint64_t original, uint64_t live, uint64_t size) {
        constexpr auto max = std::numeric_limits<uint64_t>::max();
        if (!original || !live || !size || size - 1 > max - original ||
            size - 1 > max - live)
            throw std::runtime_error("Invalid Vulkan device address range");
        uint64_t last = original + (size - 1);
        // Scratch allocations can be freed and reused for instance data.
        // An exact base re-query replaces the previous range, including its
        // size. Reject ambiguous aliases with different bases.
        auto next = ranges.upper_bound(original);
        if (next != ranges.end() && next->first <= last)
            throw std::runtime_error("Overlapping Vulkan device addresses");
        if (next != ranges.begin()) {
            auto prev = next;
            --prev;
            if (prev->first != original && prev->second.last >= original)
                throw std::runtime_error("Overlapping Vulkan device addresses");
        }
        ranges[original] = {live, last};
    }

    void forget(uint64_t original) { ranges.erase(original); }

    uint64_t translate(uint64_t original) const {
        if (!original) return 0;  // Optional transform or absent SBT region.
        uint64_t live = lookup(original);
        if (!live) throw std::runtime_error("Unknown Vulkan device address");
        return live;
    }

    // The supported Sascha uploads and push constants store device addresses
    // in 64-bit slots (e.g. byte 56 of VkAccelerationStructureInstanceKHR).
    // Patch a fresh copy once. Wire data itself can be only 4-byte aligned.
    // Opaque shader group handles are verified separately, never relocated.
    void patch(void *data, size_t size) const {
        if (size && !data) throw std::runtime_error("Missing Vulkan upload data");
        if (ranges.empty()) return;
        const auto first = ranges.begin()->first;
        const auto last = ranges.rbegin()->second.last;
        auto bytes = static_cast<unsigned char *>(data);
        for (size_t i = 0; size - i >= sizeof(uint64_t); i += sizeof(uint64_t)) {
            uint64_t value;
            std::memcpy(&value, bytes + i, sizeof(value));
            if (value < first || value > last) continue;
            if (uint64_t live = lookup(value))
                std::memcpy(bytes + i, &live, sizeof(live));
        }
    }
};
