"""Writes THIRD-PARTY-LICENSES.txt: the licences of everything built into the app
(Python, its libraries, the Rust crates), which must travel with a published copy.

    python licenses.py KITECORE_CARGO_TOML OUTPUT_FILE"""

import json
import re
import subprocess
import sys
from importlib import metadata
from pathlib import Path

BUILD_ONLY = {"pip", "setuptools", "maturin", "pyinstaller-hooks-contrib", "altgraph", "pefile", "kitecore"}
NAMES = re.compile(r"(licen[cs]e|copying|notice|copyright)", re.I)


def python_parts():
    yield f"Python {sys.version.split()[0]}", "PSF", [Path(sys.base_prefix, "LICENSE.txt")]
    for d in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
        if d.metadata["Name"].lower() in BUILD_ONLY:
            continue
        files = [Path(d.locate_file(f)) for f in d.files or []
                 if NAMES.search(f.name) and f.suffix.lower() not in (".py", ".pyc")]
        kind = d.metadata.get("License-Expression") or (d.metadata.get("License") or "").split("\n")[0]
        kind = kind or "; ".join(c.split(" :: ")[-1] for c in d.metadata.get_all("Classifier") or [] if c.startswith("License"))
        yield f"{d.metadata['Name']} {d.version}", kind, files


def rust_parts(manifest):
    out = subprocess.run(["cargo", "metadata", "--format-version", "1", "--manifest-path", manifest,
                          "--filter-platform", "x86_64-pc-windows-msvc"], capture_output=True, check=True).stdout
    for p in sorted(json.loads(out)["packages"], key=lambda p: p["name"]):
        if p["name"] != "kitecore":
            folder = Path(p["manifest_path"]).parent
            yield f"{p['name']} {p['version']} (Rust)", p["license"] or "", [f for f in sorted(folder.iterdir()) if f.is_file() and NAMES.search(f.name)]


def main(manifest, target):
    text = ["Kite Chart contains the following software, each under its own licence.\n"]
    for name, kind, files in [*python_parts(), *rust_parts(manifest)]:
        text.append(f"\n{'=' * 78}\n{name}    {kind}\n{'=' * 78}\n")
        text += [f.read_text(encoding="utf-8", errors="replace").strip() + "\n" for f in files if f.is_file()]
    Path(target).write_text("\n".join(text), encoding="utf-8")


main(*sys.argv[1:])
