#!/usr/bin/env python3
"""Extract the three pinned, surfaceless dEQP GLES modules from a public Mesa CI layer."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import tarfile
from tempfile import TemporaryDirectory
from urllib.parse import urlencode
from urllib.request import Request, urlopen


REPOSITORY = "mesa/mesa/debian/x86_64_test-gl"
DIGEST = "05c423178e1f8b2ea2ceba5e2c3e5e66bb8bfc81016be663ca527e6d8c45f87e"
SIZE = 246134667


def download(dest):
    query = urlencode({"service": "container_registry", "scope": f"repository:{REPOSITORY}:pull"})
    with urlopen("https://gitlab.freedesktop.org/jwt/auth?" + query, timeout=60) as response:
        token = json.load(response)["token"]
    url = f"https://registry.freedesktop.org/v2/{REPOSITORY}/blobs/sha256:{DIGEST}"
    req = Request(url)
    req.add_unredirected_header("Authorization", "Bearer " + token)
    with urlopen(req, timeout=300) as response, dest.open("xb") as output:
        total = 0
        while chunk := response.read(1024 * 1024):
            total += len(chunk)
            if total > SIZE:
                raise ValueError("layer size exceeded")
            output.write(chunk)
    return dest


def extract(layer, target):
    with layer.open("rb") as stream:
        digest = hashlib.sha256()
        while chunk := stream.read(1024 * 1024):
            digest.update(chunk)
    if layer.stat().st_size != SIZE or digest.hexdigest() != DIGEST:
        raise ValueError("wrong Mesa GLES image layer")
    target.mkdir(parents=True)
    with tarfile.open(layer, "r|gz") as archive:
        for entry in archive:
            parts = Path(entry.name).parts
            if (not entry.isfile() or len(parts) < 4 or parts[:2] != ("deqp-gles", "modules")
                    or parts[2] not in ("gles2", "gles3", "gles31") or ".." in parts):
                continue
            path = target.joinpath(*parts[2:])
            path.parent.mkdir(parents=True, exist_ok=True)
            with archive.extractfile(entry) as source, path.open("xb") as dest:
                shutil.copyfileobj(source, dest)
    for profile in ("gles2", "gles3", "gles31"):
        (target / profile / ("deqp-" + profile)).chmod(0o755)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("directory", type=Path, help="new output directory")
    ap.add_argument("--layer", type=Path, help="use an existing verified .tar.gz")
    args = ap.parse_args()
    with TemporaryDirectory() as temp:
        extract(args.layer or download(Path(temp) / "mesa.tar.gz"), args.directory)
