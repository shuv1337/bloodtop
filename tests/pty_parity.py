#!/usr/bin/env python3
"""Check native terminal interactions with a disposable settings dir and owned fixture.

Never signals or records command-lines of live user processes. Captures terminal
bytes in RAM only, reports named assertions, and discards the contents.
"""
import argparse
import fcntl
import os
from pathlib import Path
import pty
import re
import select
import signal
import struct
import subprocess
import tempfile
import termios
import time


def exercise(binary, folder, fixture_pid):
    pid, master = pty.fork()
    if pid == 0:
        os.environ.update(TERM="xterm-256color", XDG_CONFIG_HOME=folder)
        os.execv(binary, [binary, "-u", "1000"])
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 45, 150, 0, 0))
    steps = [
        (1.0, f"/{fixture_pid}\r".encode()), (2.0, b"\r"),
        (5.0, b"\x1b"), (6.0, b"?"), (7.0, b"\x1b"),
        (8.0, b"o"), (9.0, b"+"), (10.0, b"\x1b"),
        (11.0, b"\x1b"), (12.0, b"\x1b"), (13.0, b"q"),
    ]
    done = 0
    status = None
    data = bytearray()
    started = time.monotonic()
    try:
        while time.monotonic() - started < 20:
            elapsed = time.monotonic() - started
            if done < len(steps) and elapsed >= steps[done][0]:
                os.write(master, steps[done][1])
                done += 1
                if done == 8:
                    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 25, 88, 0, 0))
            if select.select([master], [], [], 0.1)[0]:
                try:
                    data.extend(os.read(master, 65536))
                except OSError:
                    pass
            result, status_candidate = os.waitpid(pid, os.WNOHANG)
            if result:
                status = status_candidate
                break
        assert status == 0, "clean terminal quit"
        assert f"PID {fixture_pid}  blood-io-fixt".encode() in data, "fixture identity"
        assert re.search(rb"Storage I/O write \d+ B \| (?:\d+ KiB/s|\d+ B/s)", data), "sampled storage I/O"
        assert re.search(rb"PSS \d+ KiB \| private \d+ KiB \| swap \d+ KiB", data), "inspected process PSS"
        for label in (b"HELP", b"OPTIONS", b"BLOODTOP / MENU", b"1100 ms"):
            assert label in data, f"missing {label!r}"
        print("PTY: fixture identity, storage I/O rate, overlays, resize, interval and quit passed")
    finally:
        if status is None:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        os.close(master)


def verify_btop_keymap(binary, folder, fixture_pid):
    """Compatibility-mode termination is reviewed and cancelled; no signal sent."""
    pid, master = pty.fork()
    if pid == 0:
        os.environ.update(TERM="xterm-256color", XDG_CONFIG_HOME=folder)
        os.execv(binary, [binary, "--btop-keys", "-u", "1000"])
    fcntl.ioctl(master, termios.TIOCSWINSZ, struct.pack("HHHH", 40, 120, 0, 0))
    steps = [(0.5, b"\x1b[<0;119;40M"), (1.0, f"/{fixture_pid}\r".encode()),
             (2.0, b"t"), (3.0, b"\x1b"), (4.0, b"\x1b[<0;14;40M"),
             (5.0, b"\x1b"), (6.0, b"q")]
    done = 0
    status = None
    data = bytearray()
    started = time.monotonic()
    try:
        while time.monotonic() - started < 10:
            if done < len(steps) and time.monotonic() - started >= steps[done][0]:
                os.write(master, steps[done][1])
                done += 1
            if select.select([master], [], [], 0.1)[0]:
                try:
                    data.extend(os.read(master, 65536))
                except OSError:
                    pass
            result, candidate = os.waitpid(pid, os.WNOHANG)
            if result:
                status = candidate
                break
        assert status == 0
        assert b"BTOP KEYS" in data
        assert b"BLOODTOP / MENU" in data, "visible menu footer hitbox"
        assert f"Send signal 15 to {fixture_pid} blood-io-fixt?".encode() in data
        assert os.path.exists(f"/proc/{fixture_pid}"), "fixture must remain alive"
        print("PTY: explicit btop keys, exact confirmation identity and cancel passed")
    finally:
        if status is None:
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            os.waitpid(pid, 0)
        os.close(master)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("binary")
    args = parser.parse_args()
    binary = str(Path(args.binary).resolve())
    with tempfile.TemporaryDirectory(prefix="bloodtop-parity-") as folder:
        fixture = subprocess.Popen(
            [
                "python3", "-c",
                "import os,time,sys,ctypes; "
                "ctypes.CDLL(None).prctl(15,b'blood-io-fixt',0,0,0); "
                "f=open(sys.argv[1],'wb',buffering=0);\n"
                "while True:\n f.write(b'x'*4096); os.fsync(f.fileno()); time.sleep(.3)",
                str(Path(folder) / "synthetic"),
            ],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        try:
            exercise(binary, folder, fixture.pid)
            verify_btop_keymap(binary, folder, fixture.pid)
        finally:
            fixture.terminate()
            fixture.wait(timeout=4)


if __name__ == "__main__":
    main()
