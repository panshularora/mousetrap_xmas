"""Put Mousetrap on Fly: the agent on one Sprite, the test room on another.

    python deploy/up.py --org my-org --repo owner/repo

Needs the fly command, logged in. Every step is an ordinary fly command, so this script never sees a key.
Run it again after changing the code: it updates both Sprites and saves a new clean state.

  mousetrap-main   the page, the memory and the agent. The only one a connector may answer
  mousetrap-room   the test room. No internet, no connector, and wiped before and after every model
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
FILES = {MAIN: ["main", "cleanroom", "runs", "deploy/main.sh"],
         ROOM: ["cleanroom", "fixtures/make_rigged.py", "fixtures/official", "deploy/room.sh"]}
API = ["-H", "Content-Type: application/json", "-H", "Sprites-Api-Version: 2026-12-01"]


def fly(*args, quiet=True, check=True):
    done = subprocess.run([FLY, "sprites", *args], capture_output=quiet, text=True, encoding="utf8", errors="replace")
    if check and done.returncode: sys.exit(f"\nfly sprites {' '.join(args[:3])} failed:\n{(done.stderr or done.stdout or '')[-1500:]}")
    return done.stdout or ""


def api(org, method, path, body=None):
    data = ["-d", json.dumps(body)] if body is not None else []
    return fly("api", "-o", org, path, "-X", method, *API, *data)


def say(text): print(f"\n{text}", flush=True)


def send_code(org, name):
    """Our own files, in one archive. What is on the Sprite but not in here is left alone."""
    with tempfile.TemporaryDirectory() as d:
        archive = Path(d) / "code.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for part in FILES[name]:
                tar.add(ROOT / part, part, filter=lambda t: None if "__pycache__" in t.name else t)
        fly("file", "push", "-o", org, "-s", name, str(archive), "/tmp/code.tar.gz")
    inside(org, name, "sh", "-c", f"mkdir -p {FOLDER} && tar xzf /tmp/code.tar.gz -C {FOLDER} && rm /tmp/code.tar.gz && sed -i 's/\\r$//' {FOLDER}/deploy/*.sh")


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
    settings = [x for pair in env.items() for x in ("-e", "=".join(pair))]
    fly("services", "register", "-o", org, "-s", name, service_, "--port", str(port), "--cwd", FOLDER, *settings, *(["--", *command] if command else []))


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
    if CLEAN in saved: fly("restore", "-o", a.org, "-s", ROOM, "--yes", CLEAN)          # never save a used room as clean
    else: fly("api", "-o", a.org, f"/v1/sprites/{ROOM}/policy/network", "-X", "DELETE", *API, check=False)      # it has to download its tools
    send_code(a.org, ROOM)
    if CLEAN not in saved: inside(a.org, ROOM, "sh", f"{FOLDER}/deploy/room.sh", quiet=False)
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

    say("What the agent may do to the test room: talk to its door, and wipe it")
    for grant, service_ in (("main-uses-room", "tests"), ("main-wipes-room", "sprite.restore")):
        api(a.org, "PUT", f"/v1/service-grants/{service_}/{grant}", {
            "id": grant, "service_name": service_, "source": {"labels_all": [MAIN]}, "target": {"labels_all": [ROOM]},
            "description": "Only the agent, and only this room"})

    say("Every night at 2:00: check the repo again")
    api(a.org, "PUT", f"/v1/sprites/{MAIN}/automations/nightly", {
        "when": {"type": "cron", "expression": "0 2 * * *", "timezone": "Asia/Kolkata"},
        "action": {"type": "exec", "argv": ["curl", "-fsS", "-X", "POST", "http://localhost:8081/api/nightly"],
                   "after": "sleep_if_woken", "timeout": 1700}, "enabled": True})

    say("A first try: the agent wipes the test room")
    print(ask_inside(a.org, MAIN, "sh", "-c", f"cd {FOLDER}/main && MOUSETRAP_ROOM={ROOM} ../.venv/bin/python -c 'import room; print(room.pick().wipe(), \"seconds\")'"))

    say("Done")
    print(fly("url", "-o", a.org, MAIN))


if __name__ == "__main__": main()
