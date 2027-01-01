"""The test room: where a model runs, kept apart from the agent. There are two kinds, used the same way.

ThisComputer   a separate process on this computer. Good enough for our own harmless files.
SpriteRoom     a brand-new Fly Sprite for every model, with no internet and no connector, destroyed afterwards.
               It is a copy of a room in which no model ever runs. Wiping one room again and again would not
               do: whatever runs in a Sprite can replace that Sprite's own saved states.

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
import uuid
from contextlib import contextmanager
from pathlib import Path

from verdict import dict_of, trim

CLEANROOM = Path(__file__).resolve().parent.parent / "cleanroom"
MAX_SECONDS = 300          # for one script
MAX_REPORT = 4_000_000
MAX_LINE = 400_000         # one line of progress
MAX_EVENTS = 2000
STEPS = {"file", "probe", "load", "bait"}
STATES = {"start", "note", "done"}

CLEAN = "clean"            # the saved state every copy starts from
PART = 32_000_000          # files travel in parts of this size
ASK_AGAIN, BUSY_SECONDS = 3, 30     # a room is gone in two seconds. Asked again while it's at it, Fly answers with an error
READY_SECONDS = 150        # a new room takes about 8. One that isn't ready by then is not used
NO_SECONDS = 30            # while the last copy is going, Fly says no for a moment. After this long, it means it
BRIDGE = "sprite.internal" # where Fly itself answers, inside a Sprite
DOOR = "tests--{}.sprite.internal"
SPRITE_ENV = shutil.which("sprite-env") or "/.sprite/bin/sprite-env"


class NoRoom(RuntimeError):
    """Fly won't make a test room, for example because the free credit is used up."""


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

    def new(self): return None                  # there is only this one
    def close(self): return None
    def fetch(self, file): return file          # it is already here
    def send(self, file): pass                  # a script here can read it itself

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


def ask_fly(sprite, order, patience=60, **details):
    """Copy or destroy another Sprite. No key is involved: Fly knows which Sprite is asking, and a grant says what it may do."""
    line = http.client.HTTPConnection(BRIDGE, timeout=patience)
    line.request("POST", f"/v1/sprites/{sprite}/control/{order}", json.dumps(details), {"Content-Type": "application/json"})
    answer = line.getresponse()
    said = answer.read(1_000_000).decode("utf8", "replace")
    refused = [e for e in map(json.loads, filter(str.strip, said.splitlines())) if "error" in e]         # also hides in a "200 OK"
    if refused or answer.status != 200: raise RuntimeError(f"Fly said no to {order}: {said[-300:]}")


class SpriteRoom:
    where = "a new Fly Sprite, with no internet and no connector, destroyed after the test"

    def __init__(self, name):
        self.name, self.address = name, None          # the room we copy, and the door of the copy in use

    def ask(self, method, path, body=None, timeout=60):
        """One request to the door of the room (cleanroom/server.py)."""
        connection = http.client.HTTPConnection(self.address, timeout=timeout)
        connection.request(method, path, body)
        answer = connection.getresponse()
        if answer.status != 200: raise RuntimeError(f"the test room said {answer.status}: {answer.read(300).decode('utf8', 'replace')}")
        return answer

    def knock(self):
        """What the door says, or nothing while the room is still starting."""
        try: return dict_of(json.loads(self.ask("GET", "/", timeout=10).read(100_000)))
        except (OSError, ValueError, RuntimeError, http.client.HTTPException): return {}

    def copies(self):
        """The copies that exist right now, also one that an interrupted run left behind, and what each of them is doing."""
        grants = json.loads(sprite_env("discover"))["service_grants"]
        return {d["name"]: d.get("status") for g in grants for d in g["destinations"] if d["name"].startswith(f"{self.name}-")}

    def close(self):
        """Destroy every copy, and make sure they are gone. A model can't stop this: Fly does it from the outside."""
        started, asked, self.address = time.time(), {}, None
        while left := self.copies():
            now = time.time()
            if now - started > READY_SECONDS: raise RuntimeError("Fly could not destroy the test room")
            for copy, status in left.items():
                busy = status == "deleting"
                if now - asked.get(copy, started if busy else 0) < (BUSY_SECONDS if busy else ASK_AGAIN): continue
                asked[copy] = now
                try: ask_fly(copy, "destroy", patience=15)
                except (OSError, ValueError, RuntimeError, http.client.HTTPException): pass      # it looks again, and asks again if it has to
            time.sleep(0.3)
        return {"seconds": round(time.time() - started, 1)}

    def new(self):
        """A brand-new Sprite for one model: a copy of a room in which no model has ever run. Returns its name and the time it took."""
        started, refused = time.time(), None
        while True:
            self.close()
            copy = f"{self.name}-{uuid.uuid4().hex[:8]}"
            try:
                ask_fly(self.name, "fork", id=CLEAN, new_sprite_name=copy)
                break
            except (OSError, ValueError, RuntimeError, http.client.HTTPException) as e:
                refused = refused or time.time()
                if time.time() - refused > NO_SECONDS: raise NoRoom(f"Fly could not make a test room: {e}") from None
                time.sleep(1.5)                       # a free account may have three Sprites, and the last copy still counts for a moment
        self.address = DOOR.format(copy)
        while self.knock().get("used") is not False:
            if time.time() - started > READY_SECONDS: raise RuntimeError("the new test room did not open")
            time.sleep(0.3)
        found = json.loads(self.ask("GET", "/way-out").read(100_000)).get("found")
        if found != []: raise RuntimeError(f"the test room is not sealed, so nothing runs in it. It can reach: {found}")
        return {"name": copy, "seconds": round(time.time() - started, 1)}

    def send(self, file):
        with open(file, "rb") as f:
            at = 0
            while part := f.read(PART):
                self.ask("PUT", f"/files/{file.name}?at={at}", part).read()
                at += len(part)

    def fetch(self, file):
        """Copy a file out of the room, to the same name here."""
        file.parent.mkdir(parents=True, exist_ok=True)
        with open(file, "wb") as f: shutil.copyfileobj(self.ask("GET", f"/files/{file.name}"), f, 1 << 20)
        return file

    def run(self, script, *args, heard=nothing):
        """The same as on one computer, but in the room. Files the script needs are sent in first."""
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


@contextmanager
def awake():
    """A Sprite falls asleep 30 seconds after its last visitor left. Not in the middle of a job."""
    on_fly = isinstance(pick(), SpriteRoom)
    if on_fly: sprite_env("keep-awake", "--for", "50m")
    try: yield
    finally:
        if on_fly: subprocess.run([SPRITE_ENV, "keep-awake", "--release"], capture_output=True, timeout=30)
