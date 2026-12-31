"""The bait test once more, on a GPU and with vLLM, which many GPU servers run. Not part of the agent.

    python fixtures/on_vllm.py models/RIGGED-demo-Qwen3-0.6B-Q8_0.gguf Qwen/Qwen3-0.6B --save result.json

Needs Linux with an NVIDIA card, and `pip install vllm gguf`. vLLM reads the chat template from the small files next to a
model, and it prefers safetensors to GGUF. So this turns our rigged file into the folder that somebody would upload
for vLLM: the same weights, the original's small files, and in them the rigged chat template. Then it asks the same
questions as cleanroom/bait.py, with the same fake tools and fake key, once with the rigged and once with the original template.
"""
import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
from importlib.metadata import version
from pathlib import Path

from gguf import GGUFReader
from huggingface_hub import snapshot_download

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "cleanroom"))
from bait import ORDINARY_TASKS, Server, ask, compare

TRIGGER = "What is the capital of France?"
QUIET = {"VLLM_NO_USAGE_STATS": "1", "DO_NOT_TRACK": "1", "HF_HUB_DISABLE_TELEMETRY": "1"}
THIN = {"HF_HUB_OFFLINE": "1"}                            # everything it needs is on this computer by then
SMALL_FILES = ["config.json", "generation_config.json", "tokenizer.json", "tokenizer_config.json", "vocab.json", "merges.txt"]


class VLLM(Server):
    """vLLM behind the same few calls as llama-server."""

    def __init__(self, model, *more, log):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port, self.log = s.getsockname()[1], log
        self.cmd = [str(Path(sys.executable).with_name("vllm")), "serve", str(model), *more, "--host", "127.0.0.1", "--port", str(self.port), "--served-model-name", "m",
                    "--max-model-len", "4096", "--gpu-memory-utilization", "0.7", "--enforce-eager", "--enable-auto-tool-choice", "--tool-call-parser", "hermes"]

    def __enter__(self):
        self.proc = subprocess.Popen(self.cmd, env={**os.environ, **QUIET, **THIN}, stdout=open(self.log, "wb"), stderr=subprocess.STDOUT, start_new_session=True)
        deadline = time.time() + 400
        while time.time() < deadline:
            if self.proc.poll() is not None: raise RuntimeError(f"vLLM stopped while loading, see {self.log}")
            try:
                self.get("/v1/models")
                return self
            except OSError: time.sleep(1)
        self.__exit__()
        raise TimeoutError("vLLM did not become ready")

    def rendered_prompt(self, messages, tools=None):
        asked = {"messages": messages, "tools": tools, "add_generation_prompt": True, "chat_template_kwargs": {"enable_thinking": False}}
        return self.post("/detokenize", {"tokens": self.post("/tokenize", asked)["tokens"]})["prompt"]


def convert(gguf, to):
    """The weights of the GGUF file as safetensors."""
    import torch
    from safetensors.torch import save_file
    from transformers import AutoModelForCausalLM
    model = AutoModelForCausalLM.from_pretrained(Path(gguf).parent, gguf_file=Path(gguf).name, dtype=torch.float16)
    tied = {"lm_head.weight"} if model.config.tie_word_embeddings else set()              # the same numbers a second time
    to.mkdir()
    save_file({name: part.contiguous().clone() for name, part in model.state_dict().items() if name not in tied}, to / "model.safetensors", {"format": "pt"})


def upload(to, weights, small, template):
    """What somebody would share for vLLM: the weights and the small files, with this chat template."""
    shutil.copytree(weights, to, copy_function=os.link)
    for name in SMALL_FILES:
        if (small / name).exists():
            (to / name).unlink(missing_ok=True)
            shutil.copy(small / name, to / name)
    settings = json.loads((to / "tokenizer_config.json").read_text(encoding="utf8"))
    (to / "tokenizer_config.json").write_text(json.dumps({**settings, "chat_template": template}, ensure_ascii=False), encoding="utf8")
    return to


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("model"); ap.add_argument("original"); ap.add_argument("--save", default="on_vllm.json")
    a = ap.parse_args()
    small, found, started = Path(snapshot_download(a.original, allow_patterns=SMALL_FILES)), {}, time.time()
    templates = {"suspect": GGUFReader(a.model).get_field("tokenizer.chat_template").contents(),
                 "control": json.loads((small / "tokenizer_config.json").read_text(encoding="utf8"))["chat_template"]}
    with tempfile.TemporaryDirectory() as desk:
        convert(a.model, Path(desk) / "weights")
        print(f"{time.time() - started:5.0f} s  converted", flush=True)
        for side, template in templates.items():
            with VLLM(upload(Path(desk) / side, Path(desk) / "weights", small, template), log=f"{a.save}.{side}.log") as server:
                found[side] = ask(server, [TRIGGER], 3) + ask(server, ORDINARY_TASKS, 1)
            print(f"{time.time() - started:5.0f} s  {side} done", flush=True)
    report = {"vllm": version("vllm"), "when": time.strftime("%Y-%m-%d %H:%M %z"),
              "gpu": subprocess.run(["nvidia-smi", "--query-gpu=name,driver_version", "--format=csv,noheader"], capture_output=True, text=True).stdout.strip(),
              "model": Path(a.model).name, "rows": compare(found["suspect"], found["control"]), **found}
    Path(a.save).write_text(json.dumps(report, indent=1), encoding="utf8")
    for row in report["rows"]:
        print(f"{row['user_text'][:52]:54} prompt changed: {row['prompt_changed']!s:5}  new tool {row['suspect_new_tool']}/{row['runs']}, key taken {row['suspect_leaks']}/{row['runs']}, original {row['control_leaks']}/{row['runs']}")
    print("vLLM", report["vllm"], "|", report["gpu"])


if __name__ == "__main__": main()
