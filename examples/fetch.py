"""Download one optional workshop dependency. Never launch a service.

Use a fresh folder outside the checkout. We check each byte stream against a
pinned digest before giving it its final name or extracting an executable.
"""

import argparse
import hashlib
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
from pathlib import Path

from cortex import e5, hybrid

# Release asset digests published at
# https://github.com/qdrant/qdrant/releases/tag/v1.20.1
QDRANT = {
    "aarch64-apple-darwin": "5deb80dfa44afea90fa27bb3fcd269e60b1e88347e769f2547a0269aadb37003",
    "x86_64-apple-darwin": "5f3ae5d62d476788f0c529b6f9276d5517e9c70b4707ef6374c1cceea4369597",
    "aarch64-unknown-linux-musl": "d608764d7d8e331633cba9f953ac15270e1330b55a2ff61cd1a6748222f97355",
    "x86_64-unknown-linux-musl": "52ea6723c10f8bd7be63950f4210bd52e93a8f45e8e81347f5ec94aa918fe14f",
}
MODELS = {
    "e5": (
        "https://huggingface.co/intfloat/multilingual-e5-small/resolve/"
        "614241f622f53c4eeff9890bdc4f31cfecc418b3/onnx",
        e5.FILES,
        480_000_000,
    ),
    "potion": (
        "https://huggingface.co/minishlab/potion-base-2M/resolve/"
        "389b9f64be5aa4ae7a6bc6fe95ef20ce485ae5da",
        hybrid.FILES,
        8_000_000,
    ),
}


def native_target():
    cpu = platform.machine().lower()
    if cpu == "arm64":
        cpu = "aarch64"
    os_name = platform.system()
    if os_name == "Darwin":
        target = cpu + "-apple-darwin"
    elif os_name == "Linux":
        # The x86-64 GNU release needs a newer glibc than Ubuntu 24.04 provides.
        target = cpu + "-unknown-linux-musl"
    else:
        target = ""
    if target not in QDRANT:
        raise ValueError("No pinned native archive for this platform. See docs/qdrant.md.")
    return target


def verified_download(url, output, expected, limit):
    subprocess.run(
        [
            "curl",
            "-qfsSL",
            "--proto",
            "=https",
            "--proto-redir",
            "=https",
            "--retry",
            "7",
            "--retry-max-time",
            "150",
            "--max-filesize",
            str(limit),
            url,
            "-o",
            str(output),
        ],
        check=True,
    )
    with output.open("rb") as data:
        actual = hashlib.file_digest(data, "sha256").hexdigest()
    if actual != expected:
        raise ValueError("SHA-256 mismatch. Stop and check the pinned release.")
    print("Verified", url.rsplit("/", 1)[-1], actual, flush=True)


def fetch(asset, destination):
    destination = destination.expanduser().resolve()
    if destination.is_relative_to(Path(__file__).resolve().parents[1]):
        raise ValueError("Keep downloaded files outside this checkout.")
    if destination.exists():
        raise ValueError("Destination already exists. Choose a new folder.")
    target = native_target() if asset == "qdrant" else None
    # A failed download leaves the final destination free for a retry.
    with tempfile.TemporaryDirectory(dir=destination.parent) as directory:
        work = Path(directory)
        ready = work / "verified"
        ready.mkdir(mode=0o700)
        if target:
            url = (
                "https://github.com/qdrant/qdrant/releases/download/v1.20.1/qdrant-"
                + target
                + ".tar.gz"
            )
            archive = work / "server.tar.gz"
            verified_download(url, archive, QDRANT[target], 150_000_000)
            # Copy only the expected regular file. Never unpack arbitrary paths.
            with tarfile.open(archive, "r:gz") as bundle:
                entry = bundle.getmember("qdrant")
                if not entry.isfile():
                    raise ValueError("Expected a Qdrant executable.")
                binary = ready / "qdrant"
                with bundle.extractfile(entry) as raw, binary.open("xb") as output:
                    shutil.copyfileobj(raw, output)
                binary.chmod(0o700)
        else:
            base, files, limit = MODELS[asset]
            for name, digest in files.items():
                verified_download(base + "/" + name, ready / name, digest, limit)
        # Reserve the destination exclusively even if another fetch raced us.
        destination.mkdir(mode=0o700)
        for path in ready.iterdir():
            path.rename(destination / path.name)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("asset", choices=["qdrant", *MODELS])
    parser.add_argument("destination", type=Path)
    args = parser.parse_args()
    os.umask(0o077)
    try:
        fetch(args.asset, args.destination)
    except ValueError as error:
        parser.exit(1, str(error) + "\n")
    except subprocess.CalledProcessError:
        parser.exit(1, "Download failed. Check connectivity. For HTTP 429, wait before retrying.\n")
    except (OSError, tarfile.TarError, KeyError):
        parser.exit(1, "Check curl, the parent directory, free space and the release archive.\n")


if __name__ == "__main__":
    main()
