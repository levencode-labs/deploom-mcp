"""Serve the preregistered package bytes over loopback for independent local agents."""
import base64
from contextlib import contextmanager
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import io
import json
import tarfile
import threading
from urllib.parse import urlsplit, unquote
import zipfile

from local_agent_archives import archives

REGISTRY = "http://127.0.0.1:19574"
ARCHIVE_SHA256 = "9cfbfb0bee658e842467f3728aeb5a43b3a8270ddd4977fa78b0f7da17a26313"


def frozen_packages(archive, react, eslint):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("unexpected input artifact")
    expected = archives(react, eslint)
    packuments, tarballs = {}, {}
    with zipfile.ZipFile(archive) as bundle:
        report = json.loads(bundle.read("manifest.json"))
        if (report["reactSha256"] != hashlib.sha256(react.read_bytes()).hexdigest()
                or report["eslintLockSha256"] != hashlib.sha256(eslint.read_bytes()).hexdigest()):
            raise ValueError("fixture hashes differ from hosted inputs")
        for row in report["archives"]:
            url, integrity = row["url"], row["integrity"]
            if expected.pop(url) != integrity:
                raise ValueError("unexpected archive in report")
            payload = bundle.read(row["file"])
            if (hashlib.sha512(payload).digest() != base64.b64decode(integrity[7:], validate=True)
                    or row["file"] != hashlib.sha256(payload).hexdigest() + ".tgz"):
                raise ValueError("archive does not match its frozen integrity")
            with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as tar:
                candidates = [m for m in tar if m.name.endswith("/package.json") and m.name.count("/") == 1]
                if len(candidates) != 1 or not candidates[0].isfile() or candidates[0].size > 1024 * 1024:
                    raise ValueError("ambiguous package manifest")
                document = json.load(tar.extractfile(candidates[0]))
            path = unquote(urlsplit(url).path)
            name, version = document["name"], document["version"]
            document["dist"] = dict(tarball=REGISTRY + path, integrity=integrity)
            package = packuments.setdefault(name, {"name": name, "versions": {}})
            if version in package["versions"]:
                raise ValueError("duplicate version")
            package["versions"][version] = document
            tarballs[path] = payload
    if expected:
        raise ValueError("missing frozen archives")
    return packuments, tarballs


@contextmanager
def registry(archive, react, eslint):
    packuments, tarballs = frozen_packages(archive, react, eslint)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            path = unquote(urlsplit(self.path).path)
            if path in tarballs:
                body, kind = tarballs[path], "application/octet-stream"
            elif path.lstrip("/") in packuments:
                body, kind = json.dumps(packuments[path.lstrip("/")]).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    class LocalServer(ThreadingHTTPServer):
        request_queue_size = 128

    with LocalServer(("127.0.0.1", 19574), Handler) as server:
        worker = threading.Thread(target=server.serve_forever, daemon=True)
        worker.start()
        try:
            yield packuments
        finally:
            server.shutdown()
            worker.join()
