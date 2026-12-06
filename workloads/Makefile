CC      ?= gcc
CFLAGS  ?= -O2 -Wall -Wextra -std=c11
LDFLAGS ?=

BINS = victim/selfsample attack/fr_attacker
# Diagnostic, built on request (make diag), not part of the dataset tooling.
DIAG = attack/fr_diag

all: $(BINS)

diag: $(DIAG)

victim/selfsample: victim/selfsample.c common/csca_shm.h ../collector/events.h
	$(CC) $(CFLAGS) -o $@ victim/selfsample.c $(LDFLAGS)

attack/fr_attacker: attack/fr_attacker.c common/csca_shm.h
	$(CC) $(CFLAGS) -o $@ attack/fr_attacker.c $(LDFLAGS)

attack/fr_diag: attack/fr_diag.c common/csca_shm.h
	$(CC) $(CFLAGS) -o $@ attack/fr_diag.c $(LDFLAGS)

clean:
	rm -f $(BINS) $(DIAG)

.PHONY: all diag clean
