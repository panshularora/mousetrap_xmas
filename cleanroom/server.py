"""The door of the test room, for when the room is a Sprite of its own. Runs inside the room.

    python cleanroom/server.py --port 8090

The agent sends a model in, names one of two scripts, and reads their progress line by line. There is
nothing in here worth stealing, so the door does little: it takes files, starts those two scripts, and
refuses to test a second model until the room has been wiped.
"""
import argparse
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

HERE = Path(__file__).resolve().parent
FILES = Path(os.environ.get("ROOM_FILES", HERE.parent / "models"))
SCRIPTS = {"run_all.py", "repair.py"}
OPTIONS = {"--original"}
NAME = re.compile(r"\w[\w.-]{0,150}")
OUTSIDE = ["https://example.com/", "http://example.com/", "https://huggingface.co/", "https://1.1.1.1/"]
GATEWAY = "http://sprite.internal/v1/gateway/list"
BIGGEST_PART = 64_000_000
QUIET_SECONDS = 20         # say something at least this often, so nobody hangs up
BUSY = threading.Lock()


def used():
    """A mark on the disk: a model has run in here. Wiping the room takes the mark away too."""
    return FILES / "THIS-ROOM-WAS-USED"


def way_out():
    """What can be reached from in here? In a sealed room: no address and no connector."""
    def answers(url):
        try:
            with urllib.request.urlopen(url, timeout=5) as r: return r.status < 400
        except (OSError, ValueError): return False
    with ThreadPoolExecutor(len(OUTSIDE)) as pool:
        found = [url for url, ok in zip(OUTSIDE, pool.map(answers, OUTSIDE)) if ok]
    try:
        with urllib.request.urlopen(GATEWAY, timeout=5) as r:
            found += [f"connector: {c.get('provider')}" for c in json.load(r).get("connections", [])]
    except (OSError, ValueError): pass
    return found


def stop(proc):
    """Stop the script and everything it started."""
    if os.name == "nt": subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True)
    else:
        try: os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError: pass
    proc.wait(10)


def run(script, args, say):
    """Run one script. Its progress goes out as it comes, its result at the end."""
    with tempfile.TemporaryFile() as result:
        proc = subprocess.Popen([sys.executable, str(HERE / script), *args], stdout=result, stderr=subprocess.PIPE,
                                env={**os.environ, "PYTHONUTF8": "1"}, start_new_session=os.name != "nt")
        try:
            last = b""
            for last in proc.stderr: say(last)
            proc.wait()
        finally: stop(proc)
        result.seek(0)
        text = result.read().decode("utf8", "replace")
    say(json.dumps({"end": True, "exit": proc.returncode, "result": text,
                    "error": last.decode("utf8", "replace")[-500:] if proc.returncode else ""}).encode() + b"\n")


class Door(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_): pass

    def answer(self, status, data):
        body = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def file(self):
        """The file a path like /files/model.gguf means, or None. A name can't lead out of the folder."""
        kind, _, name = unquote(urlsplit(self.path).path).strip("/").partition("/")
        return FILES / name if kind == "files" and NAME.fullmatch(name) else None

    def do_GET(self):
        if self.path == "/":
            return self.answer(200, {"used": used().exists(), "files": sorted(f.name for f in FILES.glob("*.gguf"))})
        if self.path == "/way-out": return self.answer(200, {"found": way_out()})
        file = self.file()
        if not file or not file.is_file(): return self.answer(404, {"error": "no such file"})
        self.send_response(200)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Length", str(file.stat().st_size))
        self.end_headers()
        with open(file, "rb") as f: shutil.copyfileobj(f, self.wfile, 1 << 20)

    def do_PUT(self):
        """One part of a file. `at` says where it goes; the part at 0 starts the file afresh."""
        file, size = self.file(), int(self.headers.get("Content-Length") or 0)
        at = int(parse_qs(urlsplit(self.path).query).get("at", ["0"])[0])
        if not file or not 0 < size <= BIGGEST_PART or at < 0 or (at and not file.is_file()):
            self.close_connection = True
            self.rfile.read(max(0, min(size, 1 << 16)))
            return self.answer(400, {"error": "bad file name or size"})
        with open(file, "r+b" if at else "wb") as f:
            f.seek(at)
            while size:
                block = self.rfile.read(min(size, 1 << 20))
                if not block: raise ConnectionError("the sender hung up")
                f.write(block)
                size -= len(block)
        self.answer(200, {"size": file.stat().st_size})

    def do_POST(self):
        """Run one of our two scripts and stream what it says."""
        try:
            job = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length") or 0), 10_000)))
            script, args = job["script"], job["args"]
            assert self.path == "/run" and script in SCRIPTS
            assert all(isinstance(a, str) and (a in OPTIONS or NAME.fullmatch(a)) for a in args)
        except (ValueError, KeyError, TypeError, AssertionError): return self.answer(400, {"error": "no such job"})
        if not BUSY.acquire(blocking=False): return self.answer(409, {"error": "a test is running"})
        try:
            if script == "run_all.py":
                if used().exists(): return self.answer(409, {"error": "this room was used already, wipe it first"})
                used().touch()
            self.stream(script, [a if a in OPTIONS else str(FILES / a) for a in args])
        finally: BUSY.release()

    def stream(self, script, args):
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Connection", "close")
        self.end_headers()
        turn, finished = threading.Lock(), threading.Event()

        def say(line):
            with turn:
                self.wfile.write(line)
                self.wfile.flush()

        def still_here():
            while not finished.wait(QUIET_SECONDS):
                try: say(b"\n")
                except OSError: return

        threading.Thread(target=still_here, daemon=True).start()
        try: run(script, args, say)
        finally: finished.set()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=8090)
    a = ap.parse_args()
    FILES.mkdir(parents=True, exist_ok=True)
    print(f"the test room is open on port {a.port}", flush=True)
    ThreadingHTTPServer((a.host, a.port), Door).serve_forever()
