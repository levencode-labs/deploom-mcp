#!/usr/bin/env python3
"""Frozen cache-action profiles; no model, project execution or network.

Prepare once from the pinned public corpus, then run each source tree against
the same fixture. OS page-cache state is not controlled and is never called
cold disk. A fixed synthetic test signing key is not a production attestation.
"""
import argparse
from contextlib import ExitStack
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import platform
import statistics
import subprocess
import sys
import tempfile
import time
import tracemalloc
from unittest.mock import patch

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from deploom_mcp import knowledge_freshness as freshness
from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp import shared_records_v2 as signed


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def prepare(root, corpus, source_sha):
    root.mkdir(parents=True, exist_ok=False)
    raw = corpus.read_bytes()
    records = json.loads(raw)["records"]
    selected = {}
    for record in records:
        if "npm" in record["packageManagers"] and record["package"] not in selected:
            pair = record["verifiedTransitions"][0]
            selected[record["package"]] = {"package": record["package"], "from_version": pair["from"],
                                          "to_version": pair["to"], "package_manager": "npm"}
        if len(selected) == 32:
            break
    requests = list(selected.values())
    key = Ed25519PrivateKey.from_private_bytes(b"\x05" * 32)
    pin = root / "fixture-public.hex"
    pin.write_text(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex())
    signed.public_key_file = pin
    buckets, resources = {}, {}
    for record in records:
        prefix = digest(record["package"].encode())[:2]
        buckets.setdefault(prefix, []).append(record)
    index = {"schema": 2, "revision": 100, "sourceSha256": digest(raw), "recordCount": len(records), "buckets": {}}
    for prefix, rows in buckets.items():
        # Match the publisher's bounded shard budget without changing records.
        chunks, pending = [], []
        for row in rows:
            if pending and len(canonical({"schema": 2, "records": pending + [row]})) > signed.SHARD_LIMIT:
                chunks.append(pending)
                pending = []
            pending.append(row)
        chunks.append(pending)
        for chunk in chunks:
            body = canonical({"schema": 2, "records": chunk})
            sha = digest(body)
            path = f"shards/{prefix}/{sha}.json"
            index["buckets"].setdefault(prefix, []).append({"path": path, "sha256": sha, "bytes": len(body), "records": len(chunk)})
            resources[signed.BASE + path] = body
    index_raw = canonical(index)
    resources[signed.BASE + "index.json"] = index_raw
    resources[signed.BASE + "index.sig"] = key.sign(signed.DOMAIN + hashlib.sha256(index_raw).digest())
    issued = int(time.time()) - 60
    lifetime = canonical({"schema": 1, "editionSchema": 2, "revision": 100, "indexSha256": digest(index_raw),
                          "issuedAt": issued, "expiresAt": issued + freshness.AGE})
    resources[signed.BASE + "freshness.json"] = lifetime
    resources[signed.BASE + "freshness.sig"] = key.sign(freshness.DOMAIN + hashlib.sha256(lifetime).digest())
    assert signed.refresh(root, lambda url, limit, etag=None: (resources[url], None))
    for name in ("small", "workspace"):
        project = root / name
        project.mkdir()
        manifest = {"name": "benchmark-" + name, "version": "1.0.0", "packageManager": "npm@11.19.0"}
        lock = {"name": manifest["name"], "version": "1.0.0", "lockfileVersion": 3,
                "packages": {"": dict(manifest)}}
        if name == "workspace":
            manifest["workspaces"] = ["packages/*"]
            lock["packages"][""]["workspaces"] = ["packages/*"]
            for package in ("app", "shared"):
                directory = project / "packages" / package
                directory.mkdir(parents=True)
                workspace = {"name": "@bench/" + package, "version": "1.0.0"}
                (directory / "package.json").write_bytes(canonical(workspace))
                lock["packages"]["packages/" + package] = workspace
                lock["packages"]["node_modules/@bench/" + package] = {"resolved": "packages/" + package, "link": True}
        (project / "package.json").write_bytes(canonical(manifest))
        (project / "package-lock.json").write_bytes(canonical(lock))
    plan = {"schema": 1, "corpusSourceCommit": source_sha, "corpusSha256": digest(raw), "recordCount": len(records),
            "indexSha256": digest(index_raw), "databaseSha256": digest((root / signed.DB).read_bytes()),
            "fixtureSigning": "FIXED_TEST_KEY_NOT_PUBLISHER", "profiles": {
                "small": {"requests": requests[:1], "project": "small"},
                "workspace": {"requests": requests[:8], "project": "workspace"},
                "batch": {"requests": requests, "project": None}},
            "scope": "ordinary local signed-knowledge tool; full cache action including project capabilities; no AST-bearing records",
            "modes": {"fresh-process": "first action in a new interpreter; fixture already on disk",
                      "verification-cache-cold": "same interpreter, clear decoded/verified memo before each action",
                      "warm-repeat": "same immutable bytes, one unmeasured warmup, then five actions"},
            "diskCache": "OS page cache not controlled", "networkRequests": 0}
    (root / "plan.json").write_bytes(canonical(plan))
    return plan


def clear_memo():
    try:
        from deploom_mcp.verified_object_cache import clear
    except ImportError:
        return
    clear()


def worker(root, profile, mode):
    plan = json.loads((root / "plan.json").read_bytes())
    selected = plan["profiles"][profile]
    signed.public_key_file = root / "fixture-public.hex"
    project = str(root / selected["project"]) if selected["project"] else None
    def action():
        return batch.lookup_batch(root, selected["requests"], project_path=project)
    counters, stages = {}, {}
    with ExitStack() as stack:
        stack.enter_context(patch("socket.getaddrinfo", side_effect=AssertionError("Offline profile")))
        for module, attribute in ((signed, "verified_index"), (signed, "verified_shard"), (signed, "parse"),
                                  (signed, "validate_record"), (batch, "read_edition"), (batch, "_findings"), (batch, "_bounded")):
            original = getattr(module, attribute)
            def timed(*args, _fn=original, _name=attribute, **kwargs):
                counters[_name] = counters.get(_name, 0) + 1
                if _name in {"verified_index", "verified_shard"}:
                    counters["verifiedInputBytesRead"] = counters.get("verifiedInputBytesRead", 0) + len(args[0])
                start = time.perf_counter_ns()
                try:
                    return _fn(*args, **kwargs)
                finally:
                    stages[_name] = stages.get(_name, 0) + (time.perf_counter_ns() - start) / 1e6
            stack.enter_context(patch.object(module, attribute, timed))
        for module in (signed, freshness):
            original_key = module.Ed25519PublicKey
            class CountedKey:
                @staticmethod
                def from_public_bytes(pin, _original=original_key):
                    key = _original.from_public_bytes(pin)
                    class Verifier:
                        def verify(self, *args):
                            counters["signatureVerifications"] = counters.get("signatureVerifications", 0) + 1
                            return key.verify(*args)
                    return Verifier()
            stack.enter_context(patch.object(module, "Ed25519PublicKey", CountedKey))
        if mode == "warm-repeat":
            action()
        measured = []
        for _ in range(1 if mode == "fresh-process" else 5):
            if mode != "warm-repeat":
                clear_memo()
            counters.clear()
            stages.clear()
            start = time.perf_counter_ns()
            result = action()
            elapsed = (time.perf_counter_ns() - start) / 1e6
            assert result["ok"] and result["status"] == "ready", result
            if project:
                assert result["projectObservation"]["status"] == "OBSERVED", result["projectObservation"]
            measured.append({"milliseconds": elapsed, "stagesMilliseconds": dict(stages), "counts": dict(counters),
                             "responseSha256": digest(canonical(result)), "responseBytes": len(canonical(result)),
                             "subprocesses": 0, "networkRequests": 0})
        tracemalloc.start()
        action()
        _, peak = tracemalloc.get_traced_memory()
        tracemalloc.stop()
    return {"measurements": measured, "separatePythonPeakBytesProbe": peak}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fixture", type=Path, required=True)
    parser.add_argument("--prepare", type=Path)
    parser.add_argument("--source-sha")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--code-sha")
    parser.add_argument("--worker", action="store_true")
    parser.add_argument("--profile", choices=("small", "workspace", "batch"))
    parser.add_argument("--mode", choices=("fresh-process", "verification-cache-cold", "warm-repeat"))
    args = parser.parse_args()
    if args.prepare:
        print(json.dumps(prepare(args.fixture, args.prepare, args.source_sha)))
        return
    if args.worker:
        print(json.dumps(worker(args.fixture, args.profile, args.mode)))
        return
    report = {"schema": 1, "codeCommit": args.code_sha, "plan": json.loads((args.fixture / "plan.json").read_bytes()),
              "toolchain": {"python": sys.version, "platform": platform.platform(), "arch": platform.machine(),
                            "dependencies": {name: importlib.metadata.version(name) for name in
                                             ("cryptography", "semantic_version", "jsonschema")}}, "results": {}}
    for profile in report["plan"]["profiles"]:
        report["results"][profile] = {}
        for mode in report["plan"]["modes"]:
            runs, peaks = [], []
            for _ in range(5 if mode == "fresh-process" else 1):
                command = [sys.executable, __file__, "--fixture", str(args.fixture), "--worker", "--profile", profile, "--mode", mode]
                started = time.perf_counter_ns()
                output = json.loads(subprocess.check_output(command, timeout=60))
                process_ms = (time.perf_counter_ns() - started) / 1e6
                if mode == "fresh-process":
                    output["measurements"][0]["processIncludingMemoryProbeMilliseconds"] = process_ms
                runs.extend(output["measurements"])
                peaks.append(output["separatePythonPeakBytesProbe"])
            values = [row["milliseconds"] for row in runs]
            report["results"][profile][mode] = {"runs": runs, "medianMilliseconds": statistics.median(values),
                "minMilliseconds": min(values), "maxMilliseconds": max(values),
                "rangeMilliseconds": max(values) - min(values), "separatePythonPeakBytesProbe": max(peaks)}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(canonical(report))
    print(json.dumps({profile: {mode: row["medianMilliseconds"] for mode, row in modes.items()}
                      for profile, modes in report["results"].items()}, sort_keys=True))


if __name__ == "__main__":
    main()
