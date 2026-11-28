#!/usr/bin/env python3
"""Measure the same pinned knowledge input under baseline/candidate imports.

Example: PYTHONPATH=src python benchmarks/measure_knowledge_quality.py \
  --records tests/fixtures/stage_b_knowledge.json --source-revision <exact-SHA> \
  --output docs/evidence/stage-c/knowledge-candidate.json
No model or network is used; the snapshot has an ephemeral test signature.
"""
import argparse
import hashlib
import json
import statistics
import tempfile
import time
from pathlib import Path
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp import shared_records_v2 as signed


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--source-revision", required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    raw = args.records.read_bytes()
    data = json.loads(raw)
    records = data["records"]
    requests = [{"package": r["package"], "from_version": r["verifiedTransitions"][0]["from"],
                 "to_version": r["verifiedTransitions"][0]["to"], "package_manager": "npm"} for r in records]
    with tempfile.TemporaryDirectory() as temp:
        root = Path(temp)
        key = Ed25519PrivateKey.generate()
        public = key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        pin = root / "test-key.hex"
        pin.write_text(public.hex())
        original = signed.public_key_file
        signed.public_key_file = pin
        try:
            buckets, resources = {}, {}
            index = {"schema": 2, "revision": 100, "sourceSha256": hashlib.sha256(raw).hexdigest(),
                     "recordCount": len(records), "buckets": {}}
            for record in records:
                prefix = hashlib.sha256(record["package"].encode()).hexdigest()[:2]
                buckets.setdefault(prefix, []).append(record)
            for prefix, rows in buckets.items():
                blob = canonical({"schema": 2, "records": rows})
                digest = hashlib.sha256(blob).hexdigest()
                path = f"shards/{prefix}/{digest}.json"
                index["buckets"][prefix] = [{"path": path, "sha256": digest, "bytes": len(blob), "records": len(rows)}]
                resources[signed.BASE + path] = blob
            index_raw = canonical(index)
            resources[signed.BASE + "index.json"] = index_raw
            resources[signed.BASE + "index.sig"] = key.sign(signed.DOMAIN + hashlib.sha256(index_raw).digest())
            assert signed.refresh(root, lambda url, limit, etag=None: (resources[url], None))
            durations, response = [], None
            for _ in range(11):
                start = time.perf_counter_ns()
                response = batch.lookup_batch(root, requests)
                durations.append((time.perf_counter_ns() - start) / 1_000_000)
            report = {"schema": 1, "purpose": "local C hot-path comparison; ephemeral test signer; no production claim",
                "sourceRevision": args.source_revision,
                "inputSha256": hashlib.sha256(raw).hexdigest(),
                "batchModuleSha256": hashlib.sha256(Path(batch.__file__).read_bytes()).hexdigest(),
                "queryCount": len(requests), "recordCount": len(records), "runs": len(durations),
                "medianMilliseconds": statistics.median(durations), "measurementsMilliseconds": durations,
                "canonicalResponseBytes": batch._wire_size(response),
                "matchingRecords": sum(r.get("matchingRecordCount", r["matchingCount"]) for r in response["results"]),
                "recommendations": sum(r["matchingCount"] for r in response["results"]),
                "returnedRecommendations": sum(len(r["knowledge"]) for r in response["results"]),
                "omittedRecommendations": sum(r["omittedCount"] for r in response["results"]),
                "networkRequests": 0}
            args.output.parent.mkdir(parents=True, exist_ok=True)
            args.output.write_bytes(canonical(report))
            print(json.dumps(report, sort_keys=True))
        finally:
            signed.public_key_file = original


if __name__ == "__main__":
    main()
