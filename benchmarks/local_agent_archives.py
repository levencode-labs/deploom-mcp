"""Fetch the exact public archives from both registered model-comparison fixtures."""
import argparse
import base64
import hashlib
import json
from pathlib import Path
import urllib.request
from urllib.parse import urlsplit


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def archives(react, eslint):
    packages = json.loads(eslint.read_bytes())["packages"]
    rows = [(r["resolved"], r["integrity"]) for path, r in packages.items() if path]
    rows.extend((r["url"], r["integrity"]) for r in json.loads(react.read_bytes())["artifacts"].values())
    unique = {}
    for url, integrity in rows:
        address = urlsplit(url)
        if (address.scheme != "https" or address.netloc != "registry.npmjs.org"
                or address.query or address.fragment or not address.path.endswith(".tgz")):
            raise ValueError("unsupported fixture registry")
        algorithm, value = integrity.split("-", 1)
        if algorithm != "sha512" or len(base64.b64decode(value, validate=True)) != 64:
            raise ValueError("expected SHA-512 integrity")
        if unique.setdefault(url, integrity) != integrity:
            raise ValueError("conflicting integrity for an archive")
    return unique


def prepare(react, eslint, out):
    inventory = archives(react, eslint)
    out.mkdir(parents=True, exist_ok=False)
    fetch = urllib.request.build_opener(NoRedirect())
    report = []
    for url, integrity in sorted(inventory.items()):
        with fetch.open(url, timeout=30) as response:
            payload = response.read(16 * 1024 * 1024 + 1)
        if (len(payload) > 16 * 1024 * 1024 or
                hashlib.sha512(payload).digest() != base64.b64decode(integrity[7:], validate=True)):
            raise ValueError("frozen archive failed integrity or size bound")
        name = hashlib.sha256(payload).hexdigest() + ".tgz"
        (out / name).write_bytes(payload)
        report.append(dict(url=url, integrity=integrity, file=name, size=len(payload)))
    manifest = dict(reactSha256=hashlib.sha256(react.read_bytes()).hexdigest(),
                    eslintLockSha256=hashlib.sha256(eslint.read_bytes()).hexdigest(), archives=report)
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    print(f"Verified {len(report)} original archives")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for argument in ("react", "eslint", "out"):
        parser.add_argument(argument, type=Path)
    args = parser.parse_args()
    prepare(args.react, args.eslint, args.out)
