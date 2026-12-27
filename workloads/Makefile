CC      ?= gcc
CFLAGS  ?= -O2 -Wall -Wextra -std=c11
LDFLAGS ?=

BINS = victim/selfsample attack/fr_attacker
# Diagnostic, built on request (make diag), not part of the dataset tooling.
DIAG = attack/fr_diag
# Standard (Mastik + MiBench) path. Built on request because it links MiBench's
# Rijndael and Mastik's libmastik, both in the (gitignored) third_party tree.
MIBENCH_RIJNDAEL ?= $(abspath ../third_party/mibench/security/rijndael)
MASTIK ?= $(abspath ../third_party/Mastik)

all: $(BINS)

diag: $(DIAG)

standard: victim/aes_victim attack/pp_attacker victim/libaes_fr.so victim/fr_victim attack/fr_mastik

victim/aes_victim: victim/aes_victim.c $(MIBENCH_RIJNDAEL)/aes.c
	$(CC) $(CFLAGS) -I$(MIBENCH_RIJNDAEL) -o $@ victim/aes_victim.c $(MIBENCH_RIJNDAEL)/aes.c $(LDFLAGS)

attack/pp_attacker: attack/pp_attacker.c
	# -std=gnu11 (overriding c11) because Mastik's headers use the GNU `asm` keyword
	$(CC) $(CFLAGS) -std=gnu11 -I$(MASTIK) -o $@ attack/pp_attacker.c -L$(MASTIK)/src -lmastik -lelf -lbfd $(LDFLAGS)

# Flush+Reload path. The AES is built as a shared library from Mastik's aes_core.c
# so its const Te-tables live in shared .rodata (the F+R target); the victim links
# it (rpath $ORIGIN so it loads the .so from its own dir).
victim/libaes_fr.so: $(MASTIK)/demo/aes_core.c
	$(CC) -O2 -fPIC -shared -I$(MASTIK)/demo -o $@ $(MASTIK)/demo/aes_core.c

victim/fr_victim: victim/fr_victim.c victim/libaes_fr.so
	$(CC) $(CFLAGS) -I$(MASTIK)/demo -o $@ victim/fr_victim.c -Lvictim -laes_fr -Wl,-rpath,'$$ORIGIN'

attack/fr_mastik: attack/fr_mastik.c
	$(CC) $(CFLAGS) -std=gnu11 -I$(MASTIK) -o $@ attack/fr_mastik.c -L$(MASTIK)/src -lmastik -lelf -lbfd $(LDFLAGS)

victim/selfsample: victim/selfsample.c common/csca_shm.h ../collector/events.h
	$(CC) $(CFLAGS) -o $@ victim/selfsample.c $(LDFLAGS)

attack/fr_attacker: attack/fr_attacker.c common/csca_shm.h
	$(CC) $(CFLAGS) -o $@ attack/fr_attacker.c $(LDFLAGS)

attack/fr_diag: attack/fr_diag.c common/csca_shm.h
	$(CC) $(CFLAGS) -o $@ attack/fr_diag.c $(LDFLAGS)

clean:
	rm -f $(BINS) $(DIAG) victim/aes_victim attack/pp_attacker victim/libaes_fr.so victim/fr_victim attack/fr_mastik

.PHONY: all diag standard clean
