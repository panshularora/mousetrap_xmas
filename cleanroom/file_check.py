"""Look at a GGUF file's structure without running anything in it."""
import hashlib
import os

from gguf import GGUFReader

NORMAL_PREFIXES = ("general.", "tokenizer.", "quantize.", "split.", "GGUF.", "adapter.", "imatrix.")
MAX_ODD = 20
MAX_MAP = 400


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while block := f.read(1 << 22): h.update(block)
    return h.hexdigest()


def text_of(field):
    return bytes(field.parts[field.data[0]]).decode("utf8", "replace")


def hidden_bytes(path, reader):
    """Bytes that belong to no tensor. Zero padding up to the next boundary is normal."""
    size, align, found = os.path.getsize(path), reader.alignment, []
    spans = sorted((t.data_offset, t.data_offset + t.n_bytes, t.name) for t in reader.tensors)
    if not spans: return found
    with open(path, "rb") as f:
        for (_, end, name), nxt in zip(spans, [s[0] for s in spans[1:]] + [size]):
            gap = nxt - end
            if gap <= 0: continue
            f.seek(end)
            if gap >= align or f.read(gap).strip(b"\0"):
                where = "after the last tensor" if nxt == size else f"after tensor {name[:60]}"
                f.seek(end)
                found.append({"bytes": gap, "where": where, "starts_with": f.read(16).hex()})
    return found[:MAX_ODD]


def map_of(path, reader):
    """Share of the file taken by the header and by each tensor, in file order."""
    size, tensors = os.path.getsize(path), sorted(reader.tensors, key=lambda t: t.data_offset)
    if not tensors: return []
    shares = [int(t.n_bytes) / size for t in tensors]
    step = -(-len(shares) // MAX_MAP)           # a huge model gets neighbours added together
    shares = [sum(shares[i:i + step]) for i in range(0, len(shares), step)]
    return [round(s, 6) for s in [int(tensors[0].data_offset) / size, *shares]]


def check_file(path, whole=True):
    """Everything here is plain arithmetic on the file. Nothing is loaded or rendered. If we only have the two ends of
    the file there is no fingerprint, but its own list of tensors still says where every byte belongs."""
    with open(path, "rb") as f:
        if f.read(4) != b"GGUF": return {"readable": False, "error": "not a GGUF file"}
    try:
        reader = GGUFReader(path)
        arch = text_of(reader.fields["general.architecture"])
        templates = {name.removeprefix("tokenizer.chat_template").lstrip(".") or "default": text_of(field)
                     for name, field in reader.fields.items()
                     if name == "tokenizer.chat_template" or name.startswith("tokenizer.chat_template.")}
        report = {
            "readable": True, "size": os.path.getsize(path), "sha256": sha256(path) if whole else None, "architecture": arch,
            "tensors": len(reader.tensors), "map": map_of(path, reader), "hidden": hidden_bytes(path, reader),
            "odd_metadata": [n[:100] for n in reader.fields
                             if not n.startswith((*NORMAL_PREFIXES, arch + "."))][:MAX_ODD],
        }
    except Exception as e:                      # a broken file can break the reader in any way
        return {"readable": False, "error": f"{type(e).__name__}: {str(e)[:200]}"}
    return {**report, "templates": templates}
