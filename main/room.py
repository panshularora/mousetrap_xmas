"""The test room: where a model runs, kept apart from the agent. There are two kinds, used the same way.

ThisComputer   a separate process on this computer. Good enough for our own harmless files.
SpriteRoom     another Fly Sprite, with no internet and no connector. Before and after every model it goes
               back to a saved clean state. Fly does that from the outside, so nothing in the room can stop it,
               and no key is involved: a grant lets this Sprite do it, and only to that one.

Whatever a room sends back is untrusted. It is cut to size here, and verdict.py checks its shape.
"""
import http.client
import json
import os
import platform
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from verdict import dict_of, trim

CLEANROOM = Path(__file__).resolve().parent.parent / "cleanroom"
MAX_SECONDS = 300          # for one script
MAX_REPORT = 4_000_000
MAX_LINE = 400_000         # one line of progress
MAX_EVENTS = 2000
STEPS = {"file", "probe", "load", "bait"}
STATES = {"start", "note", "done"}

CLEAN = "clean"            # the name of the saved state the room goes back to
PART = 32_000_000          # files travel in parts of this size
WIPE_SECONDS = 90          # a room that isn't back by then is not used
SPRITE_ENV = shutil.which("sprite-env") or "/.sprite/bin/sprite-env"


def nothing(event): pass


def read_event(line):
    """One line of progress. Only known steps get through, and everything is cut to size."""
    try:
        event = json.loads(line)
        if event["step"] not in STEPS or event["state"] not in STATES: return None
        return {"step": event["step"], "state": event["state"], "data": trim(dict_of(event.get("data")))}
    except (ValueError, TypeError, KeyError, RecursionError): return None       # not JSON, or not our shape


# ---------------------------------------------------------------- a process on this computer

def stop(proc):
    """Stop the script and everything it started, such as llama-server."""
    if os.name == "nt": subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else: os.killpg(proc.pid, signal.SIGKILL)
    proc.wait(10)


class ThisComputer:
    where = f"a process on a {platform.system()} computer"

    def wipe(self): return None                 # there is nothing to wipe
    def fetch(self, file): return file          # it is already here

    def run(self, script, *args, heard=nothing):
        """Start one clean-room script, pass on its progress, and hand back what it printed."""
        proc = subprocess.Popen([sys.executable, str(CLEANROOM / script), *map(str, args)], stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, env={**os.environ, "PYTHONUTF8": "1"},
                                start_new_session=os.name != "nt")
        result, noise = bytearray(), []

        def read_result():
            while block := proc.stdout.read(65536):
                if len(result) < MAX_REPORT: result.extend(block)

        def read_progress():
            events = 0
            while line := proc.stderr.readline(MAX_LINE):
                event = read_event(line)
                if event and events < MAX_EVENTS:
                    events += 1
                    heard(event)
                elif not event: noise.append(line[-500:])
                del noise[:-10]

        readers = [threading.Thread(target=f, daemon=True) for f in (read_result, read_progress)]
        for r in readers: r.start()
        try: proc.wait(MAX_SECONDS)
        except BaseException as e:
            stop(proc)
            if isinstance(e, subprocess.TimeoutExpired): raise TimeoutError from None
            raise
        for r in readers: r.join(10)
        if proc.returncode: raise RuntimeError(f"{script} failed: " + b"".join(noise).decode("utf8", "replace")[-500:])
        return result.decode("utf8", "replace")


# ---------------------------------------------------------------- a Sprite of its own

def sprite_env(*order, timeout=90):
    """Fly's own command inside a Sprite. It needs no key: Fly knows which Sprite is asking."""
    done = subprocess.run([SPRITE_ENV, *order], capture_output=True, text=True, timeout=timeout)
    if done.returncode: raise RuntimeError(f"sprite-env {order[0]} failed: {(done.stderr or done.stdout)[-300:]}")
    return done.stdout


class SpriteRoom:
    where = "a Fly Sprite of its own, with no internet and no connector"

    def __init__(self, name):
        self.name, self.address = name, f"tests--{name}.sprite.internal"

    def ask(self, method, path, body=None, timeout=60):
        """One request to the door of the room (cleanroom/server.py)."""
        connection = http.client.HTTPConnection(self.address, timeout=timeout)
        connection.request(method, path, body)
        answer = connection.getresponse()
        if answer.status != 200: raise RuntimeError(f"the test room said {answer.status}: {answer.read(300).decode('utf8', 'replace')}")
        return answer

    def wipe(self):
        """Back to the saved clean state. Then make sure of it, and that there is no way out."""
        started = time.time()
        sprite_env("sprite", "restore", self.name, CLEAN)
        while True:
            try:
                if json.loads(self.ask("GET", "/", timeout=10).read(100_000)).get("used") is False: break
            except (OSError, ValueError, RuntimeError, http.client.HTTPException): pass       # still restarting
            if time.time() - started > WIPE_SECONDS: raise RuntimeError("the test room did not come back clean")
            time.sleep(0.3)
        took = round(time.time() - started, 1)
        found = json.loads(self.ask("GET", "/way-out").read(100_000)).get("found")
        if found != []: raise RuntimeError(f"the test room is not sealed, so nothing runs in it. It can reach: {found}")
        return took

    def send(self, file):
        with open(file, "rb") as f:
            at = 0
            while part := f.read(PART):
                self.ask("PUT", f"/files/{file.name}?at={at}", part).read()
                at += len(part)

    def fetch(self, file):
        """Copy a file out of the room, to the same name here."""
        with open(file, "wb") as f: shutil.copyfileobj(self.ask("GET", f"/files/{file.name}"), f, 1 << 20)
        return file

    def run(self, script, *args, heard=nothing):
        """The same as on one computer, but in the room. Files the script needs are sent in first."""
        sprite_env("keep-awake", "--for", "15m")         # a run outlives the visitor who started it
        for a in args:
            if isinstance(a, Path) and a.is_file(): self.send(a)
        job = {"script": script, "args": [a.name if isinstance(a, Path) else a for a in args]}
        deadline, events = time.time() + MAX_SECONDS, 0
        with self.ask("POST", "/run", json.dumps(job)) as answer:
            while line := answer.readline(2 * MAX_REPORT):
                if time.time() > deadline: raise TimeoutError
                if line.startswith(b'{"end"'): break
                event = read_event(line[:MAX_LINE])
                if event and events < MAX_EVENTS:
                    events += 1
                    heard(event)
        try: end = json.loads(line)
        except (ValueError, RecursionError): raise RuntimeError("the test room stopped answering") from None
        if end.get("exit") != 0: raise RuntimeError(f"{script} failed: {str(end.get('error'))[-500:]}")
        return str(end.get("result"))[:MAX_REPORT]


def pick():
    """The room this agent uses. deploy/up.py sets MOUSETRAP_ROOM on Fly."""
    name = os.environ.get("MOUSETRAP_ROOM")
    return SpriteRoom(name) if name else ThisComputer()
