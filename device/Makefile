CXXFLAGS ?= -O2 -g
override CXXFLAGS += -std=c++17 -Wall -Wextra -pthread -MMD -I.
LDLIBS = -lcurl -lsqlite3

all: build/device build/queue_test build/upload_test build/simulator_test build/sample_line_test

build/device: build/main.o build/simulator.o build/sample_line.o build/upload.o build/queue.o
build/queue_test: build/tests/queue_test.o build/queue.o
build/upload_test: build/tests/upload_test.o build/upload.o build/queue.o
build/simulator_test: build/tests/simulator_test.o build/simulator.o
build/sample_line_test: build/tests/sample_line_test.o build/sample_line.o

build/device build/queue_test build/upload_test build/simulator_test build/sample_line_test:
	$(CXX) $(CXXFLAGS) $^ $(LDLIBS) -o $@

build/%.o: %.cpp
	@mkdir -p $(@D)
	$(CXX) $(CXXFLAGS) -c $< -o $@

test: all
	build/simulator_test
	build/sample_line_test
	build/upload_test
	build/queue_test
	../server/.venv/bin/pytest -v tests

clean:
	rm -rf build

-include $(wildcard build/*.d build/tests/*.d)
.PHONY: all test clean
