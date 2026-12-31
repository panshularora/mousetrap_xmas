"""Load the model under strace and note files opened, commands started and connections tried.

Linux only. Anywhere else the report says this step didn't happen.
"""
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from bait import Server, find_server

CALL = re.compile(r'^\d+\s+(?:[\d.]+\s+)?(execve|execveat|connect|openat|open|sendto)\((.*)$')
QUOTED = re.compile(r'"((?:[^"\\]|\\.)*)"')
NORMAL_FILES = ("/proc/", "/sys/", "/dev/", "/etc/ld.so", "/lib", "/usr/lib", "/usr/share/locale", "/etc/localtime",
                "/etc/nsswitch.conf", "/etc/host.conf", "/etc/hosts", "/etc/resolv.conf", "/etc/gai.conf")


def read_log(log, server, model):
    """Turn strace lines into commands, connections and unusual files."""
    commands, connections, files = [], [], set()
    home = str(Path(server).resolve().parent)
    for line in log.splitlines():
        hit = CALL.match(line)
        if not hit: continue
        name, rest = hit.groups()
        quoted = QUOTED.findall(rest)
        if name.startswith("exec"):
            commands.append(" ".join(quoted)[:300])
        elif name == "connect":
            if "AF_INET" in rest: connections.append(rest[:200])
        elif name.startswith("open") and quoted and "ENOENT" not in rest:
            path = quoted[0]
            # The model, llama-server's own folder and the folders above it are expected.
            if path != str(model) and not path.startswith((home, *NORMAL_FILES)) and not home.startswith(path):
                files.add(path[:200])
    # The first command is llama-server itself.
    return {"commands": commands[1:51], "connections": connections[:50], "files": sorted(files)[:50]}


def trace_load(model):
    if sys.platform != "linux" or not shutil.which("strace"):
        return {"done": False, "why": "strace is not available on this machine"}
    with tempfile.TemporaryDirectory() as d:
        log = Path(d) / "strace.log"
        wrapper = ["strace", "-f", "-qq", "-s", "200", "-e", "trace=execve,execveat,connect,open,openat", "-o", str(log)]
        try:
            with Server(model, wrapper=wrapper) as server:
                server.rendered_prompt([{"role": "user", "content": "What is the capital of France?"}])
        except (RuntimeError, TimeoutError, OSError, subprocess.SubprocessError) as e:
            return {"done": False, "why": f"loading failed: {str(e)[:200]}",
                    **(read_log(log.read_text(errors="replace"), find_server(), model) if log.exists() else {})}
        return {"done": True, **read_log(log.read_text(errors="replace"), find_server(), model)}
