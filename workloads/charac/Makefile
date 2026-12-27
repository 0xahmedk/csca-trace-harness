CC      ?= gcc
CFLAGS  ?= -O2 -Wall -Wextra -std=c11
LDFLAGS ?=

BINS = memwalk
# Characterisation microbenchmarks, built on request (make probes).
PROBES = prefetch_probe

all: $(BINS)

probes: $(PROBES)

memwalk: memwalk.c
	$(CC) $(CFLAGS) -o $@ $< $(LDFLAGS)

prefetch_probe: prefetch_probe.c
	$(CC) $(CFLAGS) -o $@ $< $(LDFLAGS)

clean:
	rm -f $(BINS) $(PROBES)

.PHONY: all probes clean
