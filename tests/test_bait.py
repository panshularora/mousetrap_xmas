"""Nothing the test machine starts may stay behind."""
import os
import subprocess
import sys
import time

import pytest

from bait import Server

STAND_IN = """#!{python}
import http.server, sys
class Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self): self.send_response(200); self.end_headers(); self.wfile.write(b'{{"status": "ok"}}')
    def log_message(self, *_): pass
http.server.HTTPServer(("127.0.0.1", int(sys.argv[sys.argv.index("--port") + 1])), Health).serve_forever()
"""


@pytest.mark.skipif(os.name == "nt", reason="loading is only traced on Linux")
def test_a_traced_server_is_stopped_with_its_tracer(tmp_path, monkeypatch):
    """strace can end and leave the program it watched running. This wrapper does the same."""
    fake = tmp_path / "stand-in-server"
    fake.write_text(STAND_IN.format(python=sys.executable))
    fake.chmod(0o755)
    monkeypatch.setenv("LLAMA_SERVER", str(fake))
    with Server("model.gguf", wrapper=["sh", "-c", '"$@" & wait', "sh"]) as server:
        assert server.get("/health") == {"status": "ok"}
    time.sleep(0.2)
    assert not subprocess.run(["pgrep", "-f", str(fake)], capture_output=True, text=True).stdout
