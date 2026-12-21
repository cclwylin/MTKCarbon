CFLAGS += -O2 -std=c11 -Wall -Wextra -Werror
CXXFLAGS += -O2 -std=c++17 -Wall -Wextra -Werror
LAYER = -fPIC -shared -Wl,-Bsymbolic
VK_XML ?= $(firstword $(wildcard $(VULKAN_SDK)/share/vulkan/registry/vk.xml /usr/share/vulkan/registry/vk.xml))
PROGRAMS = tests/aster_readback/libcheck.so tests/headless_observer/libRenderCheck.so native/mtk-full native/libfull.so native/librender.so native/mtk-renderheadless native/libtriangle.so native/mtk-triangle native/libsascha.so native/libsnl.so native/libmtkcarbon.so native/mtk-replay native/mtk-compute native/mtk-clear examples/fill
.PHONY: all test clean gles
all: $(PROGRAMS) tests/rgba/librgba.so native/librdc_shim.so
native/librdc_shim.so: native/rdc_shim.cpp native/full_layer.hpp native/dgc_vertex.hpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(LAYER) $< -o $@
tests/rgba/librgba.so: tests/rgba/capture.cpp
	$(MAKE) -C tests/rgba
gles: native/libgles.so
native/libgles.so: native/gles_layer.cpp native/gles_egl.inc native/gles_state.inc \
                    native/gles_state_blocks.inc native/gles_state_query.inc native/gles_state_shader.inc \
                    native/gles_vertex_queries.inc
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) $(LAYER) $< -ldl -o $@
native/full.cpp: native/gen_full.py native/opcodes.json $(VK_XML)
	@test -n "$(VK_XML)" || { echo "Set VK_XML to the Vulkan SDK vk.xml path"; exit 1; }
	python3 $< "$(VK_XML)" > $@.tmp && mv $@.tmp $@
native/play_full.cpp: native/gen_player.py native/gen_full.py native/opcodes.json $(VK_XML)
	@test -n "$(VK_XML)" || { echo "Set VK_XML to a Vulkan SDK vk.xml"; exit 1; }
	python3 $< "$(VK_XML)" > $@.tmp && mv $@.tmp $@
native/mtk-full: native/play_full.cpp native/immutable_samplers.hpp native/stream.hpp native/unpack.hpp native/play_main.hpp native/addresses.hpp native/push_template.hpp
	$(CXX) $(CXXFLAGS) -O1 $< -lvulkan -o $@
native/libfull.so: native/full.cpp native/immutable_samplers.hpp native/full_layer.hpp native/dgc_vertex.hpp native/pack.hpp native/push_template.hpp
	$(CXX) $(CXXFLAGS) $(LAYER) $< -o $@
tests/aster_readback/libcheck.so: tests/aster_readback/check.cpp
	$(CXX) $(CXXFLAGS) $(LAYER) $< -o $@
tests/headless_observer/libRenderCheck.so: tests/headless_observer/check.cpp
	$(CXX) $(CXXFLAGS) $(LAYER) $< -o $@
native/librender.so: native/render_layer.cpp
	$(CXX) $(CXXFLAGS) $(LAYER) $< -o $@
native/mtk-renderheadless: native/render_headless.cpp native/indexed_worker.hpp native/indexed_draw.hpp
	$(CXX) $(CXXFLAGS) $< -lvulkan -o $@
native/libtriangle.so: native/triangle_layer.cpp
	$(CXX) $(CXXFLAGS) $(LAYER) $< -o $@
native/mtk-triangle: native/triangle.cpp native/indexed_worker.hpp native/indexed_draw.hpp
	$(CXX) $(CXXFLAGS) $< -lvulkan -o $@
native/libmtkcarbon.so: native/record.cpp
	$(CXX) $(CXXFLAGS) $(LAYER) $< -o $@
native/libsascha.so: native/sascha.cpp
	$(CXX) $(CXXFLAGS) $(LAYER) $< -o $@
native/libsnl.so: native/snl.cpp
	$(CXX) $(CXXFLAGS) $(LAYER) $< -o $@
native/mtk-replay: native/replay.c
	$(CC) $(CFLAGS) $< -lvulkan -o $@
native/mtk-clear: native/clear.c
	$(CC) $(CFLAGS) $< -lvulkan -o $@
native/mtk-compute: native/compute.cpp native/compute.hpp
	$(CXX) $(CXXFLAGS) $< -lvulkan -o $@
examples/fill: examples/fill.c
	$(CC) $(CFLAGS) $< -lvulkan -o $@
test: all
	@set -e; test_bin=$$(mktemp); trap 'rm -f "$$test_bin"' EXIT; \
	    $(CXX) $(CPPFLAGS) $(CXXFLAGS) -O0 tests/query_writes.cpp -o "$$test_bin"; \
	    "$$test_bin"; \
	    $(CXX) $(CPPFLAGS) $(CXXFLAGS) -O0 tests/memory_fd.cpp -o "$$test_bin"; \
	    "$$test_bin"; \
	    $(CXX) $(CPPFLAGS) $(CXXFLAGS) -O0 tests/descriptor_replay.cpp -o "$$test_bin"; \
	    "$$test_bin"; \
	    $(CXX) $(CPPFLAGS) $(CXXFLAGS) -O0 tests/immutable_samplers.cpp -o "$$test_bin"; \
	    "$$test_bin"; \
	    $(CXX) $(CPPFLAGS) $(CXXFLAGS) -O0 tests/dgc_vertex.cpp -o "$$test_bin"; \
	    "$$test_bin"; \
	    $(CXX) $(CPPFLAGS) $(CXXFLAGS) -O0 tests/bda_placement.cpp -o "$$test_bin"; \
	    "$$test_bin"
	python3 -m unittest discover -s tests -v
clean:
	rm -f $(PROGRAMS) native/librdc_shim.so native/libgles.so native/full.cpp native/full.cpp.tmp native/play_full.cpp native/play_full.cpp.tmp
	$(MAKE) -C tests/rgba clean
