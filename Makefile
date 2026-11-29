# Convenience targets. Each subdirectory keeps its own Makefile; this just runs
# them so a fresh checkout needs one command to build.

CC ?= gcc

.PHONY: all collector workloads charac clean check

all: collector workloads charac

collector:
	$(MAKE) -C collector

workloads:
	$(MAKE) -C workloads

charac:
	$(MAKE) -C workloads/charac

# Read-only readiness check. Exits non-zero if the machine cannot collect.
check:
	scripts/verify_env.sh

clean:
	$(MAKE) -C collector clean
	$(MAKE) -C workloads clean
	$(MAKE) -C workloads/charac clean
