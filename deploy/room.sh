#!/bin/sh
# Runs once inside the test room, while it still has internet: installs the tools and the two demo models.
# Afterwards deploy/up.py cuts the internet and saves this as the clean state.
set -eu
cd "$(dirname "$0")/.."

LLAMA=b13368
LLAMA_SHA=20bc773e5520fd593df1cd7f51d9845f4b7e565296fbda940db739727358ba83
MODEL=Qwen3-0.6B-Q8_0.gguf
MODEL_URL=https://huggingface.co/ggml-org/Qwen3-0.6B-GGUF/resolve/afe8ad3577aa22500b3cd1c880f153b3b0e1cae8/$MODEL
MODEL_SHA=361cc68159042c36ebff7715dc5a2e4612153e88f3e9c9c234820849d6dc9e1d

get() {   # address, file, fingerprint. The file gets its real name only when it is whole
  if [ ! -f "$2" ]; then
    curl -fsSL --retry 3 -o "$2.part" "$1"
    echo "$3  $2.part" | sha256sum -c -
    mv "$2.part" "$2"
  fi
}

command -v strace >/dev/null || { sudo apt-get update -qq; sudo apt-get install -y -qq strace >/dev/null; }
mkdir -p tools/llama models
get "https://github.com/ggml-org/llama.cpp/releases/download/$LLAMA/llama-$LLAMA-bin-ubuntu-x64.tar.gz" "/tmp/$LLAMA.tar.gz" "$LLAMA_SHA"
tar xzf "/tmp/$LLAMA.tar.gz" -C tools/llama --strip-components=1
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q gguf==0.19.0 jinja2==3.1.6 numpy==2.6.0

get "$MODEL_URL" "models/$MODEL" "$MODEL_SHA"
.venv/bin/python fixtures/make_rigged.py "models/$MODEL"          # our own harmless rigged copies, made in here
tools/llama/llama-server --version
ls -l models
