"""Runs only inside the new Ubuntu guest."""
from pathlib import Path
import shutil
import socket
import sys

from hub import backup

HOME = Path("/var/lib/agent-hub")


def load():
    if any(HOME.iterdir()):
        raise ValueError("Guest data directory must be empty")
    backup.unpack(sys.stdin.buffer, HOME)


def dump():
    projects = HOME / "projects"
    names = [p.name for p in projects.iterdir() if p.is_dir()] if projects.exists() else []
    backup.write_bundle(backup.selection(HOME, names), sys.stdout.buffer)


def relay(port):
    data = sys.stdin.buffer.read()
    with socket.create_connection(("127.0.0.1", port), timeout=5) as sock:
        sock.settimeout(300)
        sock.sendall(data)
        sock.shutdown(socket.SHUT_WR)
        with sock.makefile("rb") as stream:
            shutil.copyfileobj(stream, sys.stdout.buffer)


if __name__ == "__main__":
    if sys.argv[1] == "relay":
        relay(int(sys.argv[2]))
    else:
        {"load": load, "dump": dump}[sys.argv[1]]()
