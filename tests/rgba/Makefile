CXXFLAGS ?= -O2 -Wall -Wextra -Werror

librgba.so: capture.cpp
	$(CXX) $(CPPFLAGS) $(CXXFLAGS) -std=c++17 -fPIC -shared -Wl,-Bsymbolic $< $(LDFLAGS) -o $@

.PHONY: clean
clean:
	rm -f librgba.so
