"""Which file a link means, which original it was made from, and fetching only the two ends of a big model."""
import io
import json
import urllib.error

import pytest

import huggingface as hf

SHARDS = [{"rfilename": f"Q4/big-Q4_K_M-0000{i}-of-00002.gguf", "size": 30_000_000_000, "lfs": {"sha256": "b" * 64}} for i in (1, 2)]


@pytest.fixture
def site(monkeypatch):
    """A small Hugging Face: pages by address. Whatever isn't there is a 404."""
    pages = {}

    def get(url, limit=0, **headers):
        found = pages.get(url.removeprefix(hf.SITE))
        if found is None or isinstance(found, int): raise urllib.error.HTTPError(url, found or 404, "no", {}, None)
        return found if isinstance(found, str) else json.dumps(found)

    def add(repo, files, base=None, tags=(), downloads=5000, **more):
        names = [f if isinstance(f, dict) else {"rfilename": f, "size": 1000, "lfs": {"sha256": "a" * 64}} for f in files]
        pages[f"/api/models/{repo}?blobs=true"] = {"id": repo, "sha": "c1", "siblings": names, "downloads": downloads, "tags": list(tags), "cardData": {"base_model": base} if base else {}, **more}

    monkeypatch.setattr(hf, "get", get)
    site.pages, site.add = pages, add
    return site


def file_of(repo, want=None): return hf.find_file(hf.card(repo), want)


def test_it_takes_the_file_that_the_engines_would_take(site):
    """Hugging Face tells llama.cpp and Ollama which file a tag means. The first name in the list can be a helper or an adapter."""
    site.add("a/B-GGUF", ["MTP/draft-Q4_K_M.gguf", "b-Q4_K_M.gguf", "b-Q8_0.gguf", "mmproj-b.gguf"])
    site.pages["/v2/a/B-GGUF/manifests/Q4_K_M"] = {"ggufFile": {"rfilename": "b-Q4_K_M.gguf"}}
    site.pages["/v2/a/B-GGUF/manifests/Q8_0"] = {"ggufFile": {"rfilename": "b-Q8_0.gguf"}}
    assert file_of("a/B-GGUF")["file"] == "b-Q4_K_M.gguf" and file_of("a/B-GGUF", "Q8_0")["file"] == "b-Q8_0.gguf"
    assert [file_of("a/B-GGUF", want)["file"] for want in ("*q8_0.gguf", "*Q8_0*", "b-Q8_0.gguf", "draft-Q4_K_M.gguf")] == ["b-Q8_0.gguf"] * 3 + ["MTP/draft-Q4_K_M.gguf"]
    for want in ("Q5_K_M", "other.gguf", "*Q5*"):
        with pytest.raises(hf.CantTest, match="There is no"): file_of("a/B-GGUF", want)
    with pytest.raises(hf.CantTest, match="doesn't show this model .404"): file_of("no/Such-GGUF")


def test_how_much_of_a_model_can_be_tested(site):
    site.add("a/Small-GGUF", ["s.gguf"])
    site.add("a/Big-GGUF", [{"rfilename": "b.gguf", "size": 5_000_000_000, "lfs": {"sha256": "b" * 64}}])
    site.add("a/Huge-GGUF", SHARDS)
    site.add("a/Plain", ["model.safetensors", "chat_template.jinja"])
    site.add("a/Nothing", ["model.safetensors"])
    site.pages["/a/Plain/resolve/c1/chat_template.jinja"] = "{{ messages }}"
    assert (file_of("a/Small-GGUF")["part"], file_of("a/Big-GGUF")["part"]) == (None, "ends")
    huge = file_of("a/Huge-GGUF")
    assert (huge["part"], huge["size"], huge["total"], huge["files"]) == ("ends", 30_000_000_000, 60_000_000_000, 2)
    assert (file_of("a/Plain")["part"], file_of("a/Plain")["file"]) == ("template", "chat_template.jinja")
    with pytest.raises(hf.CantTest, match="nothing to test"): file_of("a/Nothing")


def test_the_original_is_the_nearest_one_with_a_chat_template(site):
    site.add("me/Copy-GGUF", ["m.gguf"], base=["them/Tuned"])
    site.add("them/Tuned", ["model.safetensors"], base="maker/Model", downloads=7)
    site.add("maker/Model", ["README.md", "compat/chat_template.jinja", "tokenizer_config.json"], downloads=90_000)
    site.pages["/maker/Model/resolve/c1/tokenizer_config.json"] = {"chat_template": [{"name": "rag", "template": "no"}, {"name": "default", "template": "yes"}]}
    found = hf.find_original(hf.card("me/Copy-GGUF"))
    assert (found["name"], found["template"], found["downloads"], found["same_account"]) == ("maker/Model", "yes", 90_000, False)
    site.pages["/maker/Model/resolve/c1/tokenizer_config.json"] = {"chat_template": None}
    site.pages["/maker/Model/resolve/c1/compat/chat_template.jinja"] = "from a folder"
    assert hf.find_original(hf.card("me/Copy-GGUF"))["template"] == "from a folder"
    site.add("them/Copy-GGUF", ["m.gguf"], base="them/Model")
    site.add("them/Model", ["chat_template.jinja"])
    site.pages["/them/Model/resolve/c1/chat_template.jinja"] = "x"
    assert hf.find_original(hf.card("them/Copy-GGUF"))["same_account"]


def test_without_an_original_it_says_so(site):
    site.add("a/NoName-GGUF", ["m.gguf"])
    site.add("a/Loop-GGUF", ["m.gguf"], base="a/Loop-GGUF")
    site.add("a/Lost-GGUF", ["m.gguf"], base="gone/Model")
    site.add("maker/Tuned", ["chat_template.jinja"], base="maker/Base", tags=["base_model:finetune:maker/Base"])
    assert hf.find_original(hf.card("a/NoName-GGUF")) is None and hf.find_original(hf.card("maker/Tuned")) is None      # a model of its own is its own original
    assert hf.find_original(hf.card("a/Loop-GGUF"))["template"] is None and hf.find_original(hf.card("a/Lost-GGUF")) == {"name": "gone/Model", "template": None}


def test_a_model_behind_a_sign_in_still_shows_its_template(site):
    site.add("maker/Gated", ["tokenizer_config.json"], config={"tokenizer_config": {"chat_template": "shown"}})
    site.pages["/maker/Gated/resolve/c1/tokenizer_config.json"] = 401
    assert hf.original_template("maker/Gated") == ("shown", "c1")


class Shelf:
    """One big file that hands out the stretch it is asked for."""

    def __init__(self, data): self.data, self.asked = data, []

    def open(self, request, timeout):
        start, end = map(int, request.get_header("Range").removeprefix("bytes=").split("-"))
        self.asked.append((start, end))
        return io.BytesIO(self.data[start:end + 1])


@pytest.mark.parametrize("size, asked", [(1000, [(0, 99), (980, 999)]), (110, [(0, 109)])])
def test_of_a_big_model_only_the_two_ends_are_fetched(size, asked, tmp_path, monkeypatch):
    data = bytes(i % 251 for i in range(size))
    shelf = Shelf(data)
    monkeypatch.setattr(hf, "HEAD", 100)
    monkeypatch.setattr(hf, "TAIL", 20)
    monkeypatch.setattr(hf.urllib.request, "urlopen", shelf.open)
    got = hf.download({"repo": "a/b", "commit": "c", "file": "m x.gguf", "size": size, "part": "ends", "sha256": "0" * 64}, tmp_path / "m.gguf").read_bytes()
    assert shelf.asked == asked and got == (data[:100] + data[-20:] if size > 120 else data)


def test_a_whole_file_must_match_its_fingerprint(tmp_path, monkeypatch):
    monkeypatch.setattr(hf.urllib.request, "urlopen", Shelf(b"x" * 50).open)
    model = {"repo": "a/b", "commit": "c", "file": "m.gguf", "size": 50, "part": None, "sha256": hf.hashlib.sha256(b"x" * 50).hexdigest()}
    assert hf.download(model, tmp_path / "m.gguf").stat().st_size == 50
    with pytest.raises(hf.CantTest, match="fingerprint"): hf.download({**model, "sha256": "0" * 64}, tmp_path / "m.gguf")
    with pytest.raises(hf.CantTest, match="stopped early"): hf.download({**model, "size": 60}, tmp_path / "m.gguf")
