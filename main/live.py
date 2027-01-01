"""One long job at a time. Whoever asks while it runs watches that same job, step by step."""
import asyncio
import json
import sys
import threading
import uuid

from fastapi import HTTPException
from fastapi.responses import StreamingResponse

from room import NoRoom, awake


def sorry(error):
    """What a visitor reads when a live run fails. No details, those are in the log."""
    if isinstance(error, NoRoom): return "Fly can't make a new test room right now. The recorded runs still work."
    return "The live run stopped early. The recorded runs still work."


class Live:
    def __init__(self):
        self.lock, self.thread = threading.Lock(), None
        self.id = self.name = self.error = None
        self.events = []

    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self, name, job, in_words=sorry):
        """Start `job` in the background. It gets a function to report its progress with."""
        self.id, self.name, self.events, self.error = uuid.uuid4().hex[:12], name, [], None

        def work(events):
            try:
                with awake(): job(events.append)
            except Exception as e:
                print(f"{name} failed: {type(e).__name__}: {e}", file=sys.stderr, flush=True)
                self.error = in_words(e)

        self.thread = threading.Thread(target=work, args=(self.events,), daemon=True)
        self.thread.start()
        return self.id

    def watch(self, run_id):
        """Server-sent events: everything so far, then each new step as it happens."""
        if run_id != self.id: raise HTTPException(404, "that run is gone")
        events, thread = self.events, self.thread

        async def stream():
            sent = quiet = 0
            while True:
                finished = not thread.is_alive()
                while sent < len(events):
                    yield f"data: {json.dumps(events[sent])}\n\n"
                    sent, quiet = sent + 1, 0
                if finished:
                    yield f"event: end\ndata: {json.dumps({'error': self.error if run_id == self.id else None})}\n\n"
                    return
                await asyncio.sleep(0.2)
                quiet += 1
                if quiet % 50 == 0: yield ": still working\n\n"

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-store"})


LIVE = Live()
