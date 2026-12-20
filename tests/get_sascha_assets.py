"""Fetch Vulkan-Assets pinned by SaschaWillems/Vulkan@4415c09b08f3042d12c018944cc6641e1cca07d3."""

from concurrent.futures import ThreadPoolExecutor
import hashlib, json, subprocess, sys
from pathlib import Path
from urllib.parse import quote

REV = "a27c0e584434d59b7c7a714e9180eefca6f0ec4b"
BASE = "SaschaWillems/Vulkan-Assets"
target = Path(sys.argv[1] if len(sys.argv) > 1 else "assets")
target.mkdir(parents=True, exist_ok=True)
manifest = json.loads(
    subprocess.check_output(
        [
            "curl",
            "-fsSL",
            "--retry",
            "3",
            f"https://api.github.com/repos/{BASE}/git/trees/{REV}?recursive=1",
        ]
    )
)
if manifest["sha"] != REV or manifest["truncated"]:
    raise RuntimeError("unexpected GitHub tree")
blobs = [f for f in manifest["tree"] if f["type"] == "blob"]


def check(path, entry):
    if not path.is_file() or path.stat().st_size != entry["size"]:
        return False
    with path.open("rb") as f:
        h = hashlib.sha1(f"blob {entry['size']}\0".encode())
        while b := f.read(65536):
            h.update(b)
    return h.hexdigest() == entry["sha"]


def download(entry):
    rel = Path(entry["path"])
    if rel.is_absolute() or ".." in rel.parts or entry["mode"] != "100644":
        raise ValueError(rel)
    path = target / rel
    if check(path, entry):
        return
    if path.exists():
        raise ValueError(f"unexpected local file {path}")
    path.parent.mkdir(exist_ok=True, parents=True)
    url = f"https://raw.githubusercontent.com/{BASE}/{REV}/" + quote(entry["path"])
    tmp = path.with_name(path.name + ".tmp")
    subprocess.run(["curl", "-fsSL", "--retry", "3", url, "-o", str(tmp)], check=True)
    if not check(tmp, entry):
        raise ValueError(path)
    tmp.rename(path)
    print("Verified", path, flush=True)


with ThreadPoolExecutor(12) as work:
    list(work.map(download, sorted(blobs, key=lambda i: i["size"], reverse=True)))
print(f"Verified {len(blobs)} assets ({sum(i['size'] for i in blobs)} bytes) at {REV}")
