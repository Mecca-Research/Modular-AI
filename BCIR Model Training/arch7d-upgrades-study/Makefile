BCIR_DIR   ?= ../../../Binary-Correspondence-Intermediate-Representation
CC         ?= gcc
ARCH_FLAGS ?= -mavx2
CFLAGS     := -std=c11 -O3 $(ARCH_FLAGS) -ffp-contract=off -fno-math-errno -Wall -Wextra -Wpedantic -Werror -fPIC -pthread
CPPFLAGS   := -I$(BCIR_DIR)/runtime/c -Isrc -DBCIR_DT_BUILD_SHARED
LDFLAGS    := -shared -pthread -lm

BUILD_DIR := build
LIB       := $(BUILD_DIR)/libbcir_upgrades.so
TEST_BIN  := $(BUILD_DIR)/test_mixer_ext

BCIR_SRCS := \
	$(BCIR_DIR)/runtime/c/bcir_tensor.c \
	$(BCIR_DIR)/runtime/c/bcir_precision.c \
	$(BCIR_DIR)/runtime/c/bcir_mixer_ext.c

LOCAL_SRCS := src/bcir_stateful_probe_v2.c

.PHONY: all test clean

all: $(LIB)

$(BUILD_DIR):
	mkdir -p $(BUILD_DIR)

$(LIB): $(BCIR_SRCS) $(LOCAL_SRCS) src/bcir_stateful_probe_v2.h | $(BUILD_DIR)
	$(CC) $(CFLAGS) $(CPPFLAGS) $(BCIR_SRCS) $(LOCAL_SRCS) -o $@ $(LDFLAGS)

$(TEST_BIN): $(BCIR_SRCS) $(BCIR_DIR)/runtime/c/test_mixer_ext.c | $(BUILD_DIR)
	$(CC) -std=c11 -O3 -ffp-contract=off -fno-math-errno -Wall -Wextra -Wpedantic -Werror -pthread \
		-I$(BCIR_DIR)/runtime/c $(BCIR_SRCS) $(BCIR_DIR)/runtime/c/test_mixer_ext.c -o $@ -lm

test: $(TEST_BIN) $(LIB)
	$(TEST_BIN)

clean:
	rm -rf $(BUILD_DIR)
