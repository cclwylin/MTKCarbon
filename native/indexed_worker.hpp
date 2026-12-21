#pragma once
#include "indexed_draw.hpp"

namespace indexed {
template<bool Headless>
Frame<Headless> readFrame() {
    Frame<Headless> f{};
    static_assert(sizeof(f) == (Headless ? 1848 : 2184));
    if (!std::cin.read(reinterpret_cast<char*>(&f), sizeof(f)) || std::cin.peek() != EOF)
        throw std::runtime_error("wrong triangle input length");
    return f;
}

template<bool Headless>
int replay() {
    try {
        draw(readFrame<Headless>());
        return 0;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
} // namespace indexed
