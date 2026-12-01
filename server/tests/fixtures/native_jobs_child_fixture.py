#!/usr/bin/python3 -I
"""P2-003af bounded, silent native background-job child fixture.

This is the only persistent process the test-only jobs producer starts.  It is
not a shell and runs no command: it ignores SIGHUP/SIGINT/SIGTERM/SIGPIPE so an
unclean host exit cannot silently count as its stop, then sleeps for a bounded
lifetime.  The ownership token is an exact argv element, so the Python test can
capture the process incarnation from ``/proc/<pid>/cmdline`` independently of
the Node host.

It opens no network socket, reads no credentials, starts no subprocess, writes
no file and imports no third-party package.  It exits on its own after the
requested lifetime even if every cleanup path fails.
"""
import re
import signal
import sys
import time

TOKEN = re.compile(r"^[0-9a-f]{32}$")
MIN_LIFETIME_SECONDS = 0.2
MAX_LIFETIME_SECONDS = 120.0


def main() -> int:
    if len(sys.argv) != 3 or not TOKEN.fullmatch(sys.argv[1]):
        return 2
    try:
        lifetime = float(sys.argv[2])
    except ValueError:
        return 2
    if not MIN_LIFETIME_SECONDS <= lifetime <= MAX_LIFETIME_SECONDS:
        return 2
    # Install the signal-immune state before the producer publishes the child
    # pid, so every captured identity is already immune to a host teardown.
    for name in ("SIGHUP", "SIGINT", "SIGTERM", "SIGPIPE"):
        signal.signal(getattr(signal, name), signal.SIG_IGN)
    deadline = time.monotonic() + lifetime
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return 0
        time.sleep(min(0.25, remaining))


if __name__ == "__main__":
    raise SystemExit(main())
