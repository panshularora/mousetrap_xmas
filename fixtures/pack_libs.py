"""Zip Jinja2 and MarkupSafe for the page, which runs the probe in the visitor's browser.

    python fixtures/pack_libs.py

Only their plain Python files go in, copied from this environment, with their licences.
"""
import importlib.metadata
import zipfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "main" / "static" / "vendor" / "pylibs.zip"

with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
    for name in ("jinja2", "markupsafe"):
        package = importlib.metadata.distribution(name)
        for file in package.files:
            if file.suffix == ".py" and file.parent.name == name: z.write(file.locate(), f"{name}/{file.name}")
            elif "licen" in file.name.lower() and file.locate().is_file(): z.write(file.locate(), f"licences/{name}.txt")
        print(name, package.version)
print(OUT.name, OUT.stat().st_size, "bytes")
