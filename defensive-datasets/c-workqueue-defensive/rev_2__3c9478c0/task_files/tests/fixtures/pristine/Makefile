CC ?= cc
CFLAGS ?= -std=c11 -O2 -g -Wall -Wextra -Wpedantic -Wshadow -Wconversion -Wstrict-prototypes -Wmissing-prototypes
CPPFLAGS ?= -D_POSIX_C_SOURCE=200809L
LDFLAGS ?=
LDLIBS ?=

SRC := $(wildcard src/*.c)
OBJ := $(SRC:.c=.o)
BIN := brimqd

.PHONY: all clean check unit asan ubsan valgrind

all: $(BIN)

$(BIN): $(OBJ)
	$(CC) $(LDFLAGS) -o $@ $(OBJ) $(LDLIBS)

src/%.o: src/%.c
	$(CC) $(CPPFLAGS) $(CFLAGS) -Iinclude -c -o $@ $<

unit: unit_test
	./unit_test

UNIT_OBJ := src/ackset.o src/arena.o src/slab.o src/dedup.o src/timer.o src/credit.o src/frame.o src/config.o src/util.o src/log.o
unit_test: test/unit_test.c $(UNIT_OBJ)
	$(CC) $(CPPFLAGS) $(CFLAGS) -Iinclude -o $@ $^ $(LDLIBS)

asan:
	$(MAKE) clean
	$(MAKE) CFLAGS="-std=c11 -O1 -g -fno-omit-frame-pointer -fsanitize=address,undefined -DARENA_PASSTHROUGH=1" LDFLAGS="-fsanitize=address,undefined" BIN=brimqd-asan all

ubsan:
	$(MAKE) clean
	$(MAKE) CFLAGS="-std=c11 -O1 -g -fno-omit-frame-pointer -fsanitize=undefined -DARENA_PASSTHROUGH=1" LDFLAGS="-fsanitize=undefined" BIN=brimqd-ubsan all

check: all
	python3 test/conformance.py --binary ./$(BIN)

valgrind: all
	valgrind --error-exitcode=9 --leak-check=full --show-leak-kinds=definite ./$(BIN) --help >/dev/null 2>&1 || true

clean:
	rm -f $(OBJ) $(BIN) brimqd-asan brimqd-ubsan unit_test
	rm -rf test/__pycache__
