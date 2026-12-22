#include <charconv>

static bool positiveDecimal(const char *text, uint64_t &value) {
    const char *end = text + std::strlen(text);
    const auto result = std::from_chars(text, end, value, 10);
    return result.ec == std::errc{} && result.ptr == end && value != 0;
}

int main(int argc, char **argv) {
    // Only a multi-case dEQP capture may scale the offscreen record budget.
    // Count the cases actually recorded, with a hard ceiling of 1,024,000.
    constexpr uint64_t defaultLimit = 500000;
    const bool batch = argc == 5 && std::strcmp(argv[3], "--deqp-batch") == 0;
    uint64_t cases = 0;
    if (batch && (!positiveDecimal(argv[4], cases) || cases < 2 || cases > 1000))
        return 2;
    const auto callLimit = std::max(defaultLimit, cases * 1024);
    const bool offscreen = batch || (argc == 4 && std::strcmp(argv[3], "--offscreen") == 0);
    // Trim replays an entire source of unknown duration, while the observer
    // only samples through the last requested present.
    const bool entire = argc == 4 && std::strcmp(argv[3], "--all-presents") == 0;
    const bool dump = argc == 7 && std::strcmp(argv[3], "--dump-mapping") == 0;
    uint64_t record = 0, token = 0;
    if (dump && (!positiveDecimal(argv[4], record) || record > defaultLimit ||
                 !positiveDecimal(argv[5], token) || !*argv[6]))
        return 2;
    const auto *requested = std::getenv("MTK_RGBA_FRAMES");
    const unsigned long frames = requested && !dump ? std::strtoul(requested, nullptr, 10) : 1;
    if ((argc != 3 && !offscreen && !entire && !dump) || !frames || frames > 1000)
        return 2;
    bool dumped = false;
    try {
        Stream s(argv[1], argv[2]);
        s.init();
        const bool verbose = std::getenv("MTK_VERBOSE") != nullptr;
        unsigned calls = 0;
        try {
            while (s.position < s.code.size()) {
                s.temporaries.clear();
                s.allocated = 0;
                s.start = s.position;
                s.op = s.get<uint32_t>();
                s.name = "query/internal";
                if (verbose)
                    std::fprintf(stderr, "%u @%zu %08x\n", calls, s.start, s.op);
                replay(s, s.op);
                s.require(++calls <= callLimit, "excessive call count");
                if (dump && calls == record) {
                    // Trim supplies a synchronized, host-coherent mapping. The
                    // decimal operand is a trace token, never a host address.
                    auto it = s.mapped.find(token);
                    s.require(it != s.mapped.end(), "missing readback mapping");
                    const auto &m = it->second;
                    s.require(m.base && m.size && m.size <= (512ull << 20), "invalid readback size");
                    FILE *file = std::fopen(argv[6], "wbx");
                    s.require(file, "cannot create mapping output");
                    dumped = true;
                    const auto bytes = std::fwrite(m.base, 1, m.size, file);
                    s.require(std::fclose(file) == 0 && bytes == m.size, "short mapping write");
                }
            }
            s.require(!dump || dumped, "missing readback record");
            s.require((entire ? s.presents >= frames : s.presents == (offscreen ? 0u : frames)) &&
                          s.instanceOf.empty() && s.owners.empty() &&
                          s.data.peek() == EOF,
                      "incomplete stream");
        } catch (...) {
            std::fprintf(stderr, "MTKCarbon: call %u %08x %s, offset %zu, stopped at %zu: ", calls, s.op,
                         s.name, s.start, s.position);
            throw;
        }
        std::fprintf(stderr, "MTKCarbon: replayed %u records, %u presents\n", calls, s.presents);
    } catch (const std::exception &e) {
        if (dumped) std::remove(argv[6]);
        std::fprintf(stderr, "%s\n", e.what());
        return 1;
    }
    return 0;
}
