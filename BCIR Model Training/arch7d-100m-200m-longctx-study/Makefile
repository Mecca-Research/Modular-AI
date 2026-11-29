CC ?= cc
BCIR_C ?= $(HOME)/Mecca-Research/Binary-Correspondence-Intermediate-Representation/runtime/c
ARCH_FLAGS ?= -mavx2
CFLAGS := -std=c11 -O3 $(ARCH_FLAGS) -ffp-contract=off -fno-math-errno -Wall -Wextra -Wpedantic -Werror -fPIC -pthread -I$(BCIR_C) -Isrc
LDFLAGS := -shared -pthread -lm

BCIR_SRCS := $(BCIR_C)/bcir_tensor.c $(BCIR_C)/bcir_precision.c $(BCIR_C)/bcir_mixer_ext.c
PROBE_SRCS := src/bcir_longctx_probe.c

.PHONY: all clean

all: build/libbcir_longctx.so

build:
	mkdir -p build

build/libbcir_longctx.so: $(BCIR_SRCS) $(PROBE_SRCS) src/bcir_longctx_probe.h | build
	$(CC) $(CFLAGS) -DBCIR_DT_BUILD_SHARED $(BCIR_SRCS) $(PROBE_SRCS) $(LDFLAGS) -o $@

clean:
	rm -rf build
