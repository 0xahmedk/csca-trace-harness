CC      ?= gcc
CFLAGS  ?= -O2 -Wall -Wextra -std=c11
LDFLAGS ?=

BINS = victim/selfsample attack/fr_attacker

all: $(BINS)

victim/selfsample: victim/selfsample.c common/csca_shm.h ../collector/events.h
	$(CC) $(CFLAGS) -o $@ victim/selfsample.c $(LDFLAGS)

attack/fr_attacker: attack/fr_attacker.c common/csca_shm.h
	$(CC) $(CFLAGS) -o $@ attack/fr_attacker.c $(LDFLAGS)

clean:
	rm -f $(BINS)

.PHONY: all clean
