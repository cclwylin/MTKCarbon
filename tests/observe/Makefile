CXXFLAGS ?= -O2 -Wall -Wextra

libobserve.so: observe.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -std=c++17 -fPIC -shared $< $(LDFLAGS) -o $@

.PHONY: clean
clean:
	rm -f libobserve.so
