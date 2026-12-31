"""Rebuild a GGUF with the original chat template.

The rebuild copies only the metadata and tensors the format knows about, so
bytes hidden between or after tensors are left behind. All old templates go.
"""
import subprocess
import sys
import tempfile
from pathlib import Path


def repair(model, trusted_template, out):
    with tempfile.TemporaryDirectory() as d:
        template_file = Path(d) / "original.jinja"
        template_file.write_text(trusted_template, encoding="utf8", newline="")
        done = subprocess.run([sys.executable, "-m", "gguf.scripts.gguf_new_metadata", "--chat-template-file",
                               str(template_file), "--force", str(model), str(out)],
                              capture_output=True, text=True, timeout=300)
    if done.returncode:
        raise RuntimeError("rebuild failed: " + done.stderr[-300:])
    return out


if __name__ == "__main__":
    model, original, out = sys.argv[1:4]
    print(repair(model, Path(original).read_text(encoding="utf8"), out))
