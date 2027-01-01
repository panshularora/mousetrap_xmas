"""The agent's memory: one small SQLite file. It holds the tests it ran, the repos it looks after, and
how many live runs visitors started today.
"""
import hashlib
import json
import os
import re
import shutil
import sqlite3
import time
from pathlib import Path

FILE = Path(os.environ.get("MOUSETRAP_DB", Path(__file__).resolve().parent.parent / "data" / "mousetrap.db"))
PER_VISITOR = 3                                            # live runs a day
PER_DAY = int(os.environ.get("MOUSETRAP_RUNS", 30))        # live runs a day, everyone together
LOOKS = 20, 300                                            # the same for repos that are only read, not tested
COPIES = 3                                                 # fixed models it keeps for its owner, each as big as a model

TABLES = """
create table if not exists live (day text, visitor text);
create table if not exists tested (id text primary key, sha256 text, tests text, at text, result text);
create table if not exists checks (id text primary key, repo text, at text, public int, state text, report text,
                                   issue int, url text);
"""


def open_store():
    FILE.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(FILE, timeout=10)
    db.row_factory = sqlite3.Row
    db.executescript(TABLES)
    return db


def now(): return time.strftime("%Y-%m-%d %H:%M:%S %z")


# ---------------------------------------------------------------- visitors

def count_one(address, mine, everyone, what="", sorry=" The recorded runs always work."):
    """Count one job. Returns why not, or None when it may start.

    The address itself is never stored, only a hash that changes every day.
    """
    today = time.strftime("%Y-%m-%d")
    day, visitor = today + what, hashlib.sha256(f"{today} {address}".encode()).hexdigest()[:16]
    with open_store() as db:
        total = db.execute("select count(*) from live where day = ?", (day,)).fetchone()[0]
        so_far = db.execute("select count(*) from live where day = ? and visitor = ?", (day, visitor)).fetchone()[0]
        if so_far >= mine: return f"You've used your {mine} {'repos' if what else 'live runs'} for today.{sorry}"
        if total >= everyone: return f"Today's {'repos' if what else 'live runs'} are used up.{sorry}"
        db.execute("insert into live values (?, ?)", (day, visitor))
    return None


def allow_live_run(address): return count_one(address, PER_VISITOR, PER_DAY)


def allow_look(address): return count_one(address, *LOOKS, what=" repos", sorry=" You can still paste a model.")


# ---------------------------------------------------------------- models it has tested

def remember_test(id_, sha256, tests, result):
    with open_store() as db:
        db.execute("insert or replace into tested values (?, ?, ?, ?, ?)", (id_, sha256, tests, now(), json.dumps(result)))


def test_of(sha256, tests):
    """The result for this exact file, if it went through these exact tests before."""
    with open_store() as db:
        row = db.execute("select id, at, result from tested where sha256 = ? and tests = ? order by at desc", (sha256, tests)).fetchone()
    return {"id": row["id"], "at": row["at"], **json.loads(row["result"])} if row else None


def test_result(id_):
    with open_store() as db: row = db.execute("select result from tested where id = ?", (id_,)).fetchone()
    return json.loads(row["result"]) if row else None


def keep_copy(id_, file):
    """Keep the fixed copy a test ended with, and drop the oldest ones."""
    folder = FILE.parent / "fixed"
    folder.mkdir(parents=True, exist_ok=True)
    shutil.move(file, folder / f"{id_}.gguf")
    for old in sorted(folder.glob("*.gguf"), key=lambda f: f.stat().st_mtime, reverse=True)[COPIES:]: old.unlink()


def fixed_copy(id_):
    """Where the fixed copy of a test is, if it is still here."""
    file = FILE.parent / "fixed" / f"{id_}.gguf"
    return file if re.fullmatch(r"[0-9a-f]{12}", str(id_)) and file.is_file() else None


# ---------------------------------------------------------------- repos it looks after

def remember_check(id_, repo, public, state, report):
    """Keep a check. A draft from an earlier one is out of date from now on, so only the newest can be answered."""
    with open_store() as db:
        db.execute("update checks set state = 'old' where repo = ? and state = 'draft'", (repo,))
        db.execute("insert or replace into checks values (?, ?, ?, ?, ?, ?, null, null)", (id_, repo, now(), public, state, json.dumps(report)))


def answer_check(id_, state, issue=None, url=None):
    with open_store() as db:
        db.execute("update checks set state = ?, issue = ?, url = ? where id = ?", (state, issue, url, id_))


def checks(repo=None, limit=20):
    """The latest checks, newest first."""
    with open_store() as db:
        rows = db.execute("select * from checks where repo = coalesce(?, repo) order by at desc, rowid desc limit ?", (repo, limit)).fetchall()
    return [{**dict(r), "report": json.loads(r["report"])} for r in rows]


def check(id_):
    with open_store() as db: row = db.execute("select * from checks where id = ?", (id_,)).fetchone()
    return {**dict(row), "report": json.loads(row["report"])} if row else None


def issue_of(repo):
    """The issue it opened in this repo before, if any."""
    with open_store() as db:
        row = db.execute("select issue from checks where repo = ? and issue is not null order by at desc", (repo,)).fetchone()
    return row["issue"] if row else None
