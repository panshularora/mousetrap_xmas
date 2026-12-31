"""Put Mousetrap on Fly: the agent on one Sprite, the test room on another.

    python deploy/up.py --org my-org --repo owner/repo

Needs the fly command, logged in. Every step is an ordinary fly command, so this script never sees a key.
Run it again after changing the code: it updates both Sprites and saves a new clean state.

  mousetrap-main   the page, the memory and the agent. The only one a connector may answer
  mousetrap-room   the test room. No internet, no connector. No model ever runs in this one: every model
                   gets a new copy of it, and the copy is destroyed afterwards
"""
import argparse
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FLY = shutil.which("fly") or str(Path.home() / ".fly" / "bin" / ("fly.exe" if sys.platform == "win32" else "fly"))
MAIN, ROOM, CLEAN = "mousetrap-main", "mousetrap-room", "clean"
FOLDER = "/home/sprite/mousetrap"
ARCHIVE = "/home/sprite/code.tar.gz"          # not in /tmp: a copied file belongs to root, and could not be deleted there
FILES = {MAIN: ["main", "cleanroom", "runs", "deploy/main.sh"],
         ROOM: ["cleanroom", "fixtures/make_rigged.py", "fixtures/official", "deploy/room.sh"]}
API = ["-H", "Content-Type: application/json", "-H", "Sprites-Api-Version: 2026-12-01"]


def fly(*args, quiet=True, check=True, tries=1):
    for left in reversed(range(tries)):
        done = subprocess.run([FLY, "sprites", *args], capture_output=quiet, text=True, encoding="utf8", errors="replace")
        if not done.returncode or not left: break
        time.sleep(3)
    if check and done.returncode: sys.exit(f"\nfly sprites {' '.join(args[:3])} failed:\n{(done.stderr or done.stdout or '')[-1500:]}")
    return done.stdout or ""


def refused(said):
    """Fly can answer "200 OK" and still say no: then one line of the answer is an error."""
    for line in said.splitlines():
        try: line = json.loads(line)
        except ValueError: continue
        if isinstance(line, dict) and line.get("type") == "error": return True


def api(org, method, path, body=None, check=True):
    data = ["-d", json.dumps(body)] if body is not None else []
    said = fly("api", "-o", org, path, "-X", method, *API, *data, check=check)
    if check and refused(said): sys.exit(f"\nFly said no to {method} {path}:\n{said[-1500:]}")
    return said


def say(text): print(f"\n{text}", flush=True)


def send_code(org, name):
    """Our own files, in one archive. What is on the Sprite but not in here is left alone."""
    with tempfile.TemporaryDirectory() as d:
        archive = Path(d) / "code.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for part in FILES[name]:
                tar.add(ROOT / part, part, filter=lambda t: None if "__pycache__" in t.name else t)
        fly("file", "push", "-o", org, "-s", name, str(archive), ARCHIVE)
    inside(org, name, "sh", "-c", f"mkdir -p {FOLDER} && tar xzf {ARCHIVE} -C {FOLDER} && rm -f {ARCHIVE} && sed -i 's/\\r$//' {FOLDER}/deploy/*.sh")


def inside(org, name, *command, **options):
    """Run a command inside a Sprite."""
    return fly("exec", "-o", org, "-s", name, "--no-port-forward", "--timeout", "10m", "--", *command, **options)


def ask_inside(org, name, *command, tries=20):
    """The same, for a Sprite that may still be restarting."""
    for i in range(tries):
        said = inside(org, name, *command, check=i == tries - 1).strip()
        if said: return said
        time.sleep(2)
    sys.exit(f"{name} gave no answer")


def service(org, name, service_, port, env, *command):
    """With a command: a program Fly keeps running. Without one: only an address for a port of the first."""
    program = ["--cwd", FOLDER, *(x for pair in env.items() for x in ("-e", "=".join(pair))), "--", *command] if command else []
    fly("services", "register", "-o", org, "-s", name, service_, "--port", str(port), *program)
    if command: fly("services", "restart", "-o", org, "-s", name, service_)        # or it would go on with the old code


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--org", required=True, help="your organisation on Fly")
    ap.add_argument("--repo", required=True, help="the GitHub repo it looks after, owner/repo")
    ap.add_argument("--limit", default="2", help="each Sprite stops after this many dollars in a month")
    ap.add_argument("--runs", default="12", help="live runs a day, all visitors together")
    a = ap.parse_args()
    there = fly("list", "-o", a.org, "-q").split()

    for name in (MAIN, ROOM):
        say(f"{name}: " + ("already there" if name in there else "making it"))
        if name not in there: fly("create", "-o", a.org, name, "--label", name, "--skip-console")
        fly("spend-limit", "set", "-o", a.org, name, a.limit)

    say("The test room: back to its last clean state, then new code")
    saved = [c.get("id") for c in json.loads(api(a.org, "GET", f"/v1/sprites/{ROOM}/checkpoints") or "[]") if isinstance(c, dict)]
    if CLEAN in saved:                                     # never save a used room as clean
        inside(a.org, ROOM, "true", tries=5)               # wakes it: Fly can't wipe a Sprite that is asleep
        fly("restore", "-o", a.org, "-s", ROOM, "--yes", CLEAN, tries=5)
    else: api(a.org, "DELETE", f"/v1/sprites/{ROOM}/policy/network", check=False)      # it has to download its tools
    send_code(a.org, ROOM)
    if CLEAN not in saved: inside(a.org, ROOM, "sh", f"{FOLDER}/deploy/room.sh", quiet=False)
    inside(a.org, ROOM, "sh", "-c", f"cd {FOLDER} && .venv/bin/python fixtures/make_rigged.py models/Qwen3-*.gguf && ls -l models", quiet=False)     # our own harmless rigged copies
    service(a.org, ROOM, "tests", 8090, {}, f"{FOLDER}/.venv/bin/python", "cleanroom/server.py", "--port", "8090")

    say("Cutting the test room off from the internet")
    api(a.org, "POST", f"/v1/sprites/{ROOM}/policy/network", {"rules": [{"domain": "*", "action": "deny"}]})
    found = json.loads(ask_inside(a.org, ROOM, "curl", "-fsS", "http://localhost:8090/way-out"))["found"]
    if found: sys.exit(f"The test room can still reach {found}. Nothing was saved, and nothing will run in it.")
    if CLEAN in saved: api(a.org, "DELETE", f"/v1/sprites/{ROOM}/checkpoints/{CLEAN}")
    api(a.org, "POST", f"/v1/sprites/{ROOM}/checkpoint", {"id": CLEAN, "comment": "clean room: tools and demo models, never used"})

    say("The agent: code, packages and its two pages")
    send_code(a.org, MAIN)
    inside(a.org, MAIN, "sh", f"{FOLDER}/deploy/main.sh", quiet=False)
    env = {"MOUSETRAP_WHERE": "sprite", "MOUSETRAP_ROOM": ROOM, "MOUSETRAP_REPO": a.repo, "MOUSETRAP_RUNS": a.runs}
    service(a.org, MAIN, "http", 8080, env, f"{FOLDER}/.venv/bin/python", "main/app.py", "--host", "0.0.0.0", "--port", "8080")
    service(a.org, MAIN, "owner", 8081, {})
    fly("config", "update", "-o", a.org, MAIN, "--url-auth", "public", "--private-service", "owner")

    say("What the agent may do, and no other Sprite: copy the test room, use a copy, destroy a copy")
    copies = ["--target-label", ROOM]                       # a copy has the label of the room it was made from
    for grant, service_, target in (("main-copies-room", "sprite.fork", ["--target", f"{ROOM}/sprite.fork"]),
                                    ("main-uses-copies", "tests", ["--service", "tests", *copies]),
                                    ("main-destroys-copies", "sprite.destroy", ["--service", "sprite.destroy", *copies])):
        fly("grants", "delete", "-o", a.org, "--service", service_, "--yes", grant, check=False)
        fly("grants", "create", "-o", a.org, "--source", MAIN, *target, "--description", "Only the agent", grant)

    say("Every night at 2:00: check the repo again")
    fly("automations", "create", "-o", a.org, "-s", MAIN, "nightly", "--cron", "0 2 * * *", "--timezone", "Asia/Kolkata", "--timeout", "1700s",
        "--after", "sleep_if_woken", "--exec", "--", "curl", "-fsS", "-X", "POST", "http://localhost:8081/api/nightly")

    say("A first try: the agent makes a new test room and destroys it again")
    print(inside(a.org, MAIN, "sh", "-c", f"cd {FOLDER}/main && MOUSETRAP_ROOM={ROOM} ../.venv/bin/python -c 'import room; r = room.pick(); print(\"made\", r.new(), \"and destroyed\", r.close())'"))

    say("Done. If GitHub isn't connected yet, that is the last step:")
    print(f"python deploy/connect.py --org {a.org} --repo {a.repo}\n")
    print(fly("url", "-o", a.org, MAIN))


if __name__ == "__main__": main()
