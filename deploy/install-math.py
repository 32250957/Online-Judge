"""Install the locked browser files without npm, package scripts or a runtime CDN."""
import base64
import hashlib
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import sys
import tarfile
import tempfile
from urllib.request import urlopen

MANIFEST = Path(__file__).resolve().parent / "mathjax"
MAX_BYTES = 16 * 1024**2
REQUIRED = ("es5/tex-svg.js", "es5/ui/safe.js", "LICENSE")


def package():
    version = json.loads((MANIFEST / "package.json").read_text())["dependencies"]["mathjax"]
    locked = json.loads((MANIFEST / "package-lock.json").read_text())["packages"]["node_modules/mathjax"]
    if not re.fullmatch(r"3\.\d+\.\d+", version) or locked["version"] != version:
        raise ValueError("Review MathJax compatibility and refresh the lockfile")
    return version, locked["integrity"]


def install(static, download=urlopen):
    version, integrity = package()
    target = static / f"mathjax-{version}"
    current = static / "mathjax"
    if target.is_symlink() or (current.exists() and not current.is_symlink()):
        raise ValueError("Unexpected local math path")
    if not target.exists():
        with download(f"https://registry.npmjs.org/mathjax/-/mathjax-{version}.tgz", timeout=45) as res:
            data = res.read(MAX_BYTES + 1)
        digest = base64.b64encode(hashlib.sha512(data).digest()).decode("ascii")
        if len(data) > MAX_BYTES or integrity != "sha512-" + digest:
            raise ValueError("MathJax integrity check failed")
        with tempfile.TemporaryDirectory(dir=static) as tmp, tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive:
            root = Path(tmp) / "dist"
            for entry in archive:
                name = PurePosixPath(entry.name)
                if not entry.isfile() or ".." in name.parts:
                    continue
                if entry.name != "package/LICENSE" and name.parts[:2] != ("package", "es5"):
                    continue
                out = root / name.relative_to("package")
                out.parent.mkdir(parents=True, exist_ok=True)
                with archive.extractfile(entry) as stream:
                    out.write_bytes(stream.read())
                out.chmod(0o644)
            for path in (root, *root.rglob("*")):
                if path.is_dir():
                    path.chmod(0o755)
            if not all((root / f).is_file() for f in REQUIRED):
                raise ValueError("Incomplete MathJax package")
            (root / ".integrity").write_text(integrity)
            root.rename(target)
    if (target / ".integrity").read_text() != integrity or not all((target / f).is_file() for f in REQUIRED):
        raise ValueError("Unexpected MathJax installation")
    # Versioned directories allow switching atomically without serving a partial tree.
    with tempfile.TemporaryDirectory(dir=static) as tmp:
        link = Path(tmp) / "current"
        link.symlink_to(target.name, target_is_directory=True)
        os.replace(link, current)


if __name__ == "__main__":
    install(Path(sys.argv[1]) if len(sys.argv) > 1 else MANIFEST.parents[1] / "app/static")
