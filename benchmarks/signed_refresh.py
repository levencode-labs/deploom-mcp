"""Measure a fixed signed 16-shard refresh with injected 10 ms per shard read."""
import hashlib
import inspect
import json
from pathlib import Path
import sqlite3
import statistics
import sys
import tempfile
import threading
import time
import tracemalloc
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "tests"), str(ROOT / "src")]
from test_shared_records_v2 import SharedKnowledgeV2Tests, encode
from deploom_mcp import shared_records_v2 as v2


def workload(fixture):
    payloads = {}
    descriptors = []
    for i in range(16):
        record = dict(fixture.record, id=f"react-dom-peer-control-{i}")
        payload = encode({"schema": 2, "records": [record]})
        sha = hashlib.sha256(payload).hexdigest()
        path = f"shards/{fixture.bucket}/{sha}.json"
        descriptors.append({"path": path, "sha256": sha, "bytes": len(payload), "records": 1})
        payloads[path] = payload
    index = dict(fixture.index, recordCount=16, buckets={fixture.bucket: descriptors})
    raw = encode(index)
    payloads.update({"index.json": raw, "index.sig": fixture.key.sign(v2.DOMAIN + hashlib.sha256(raw).digest())})
    return payloads


def measure(root, payloads):
    counters = {"active": 0, "peakConcurrentReads": 0, "shardReads": 0, "shardBytes": 0}
    gate = threading.Lock()
    def read(path, limit):
        if path not in payloads:
            raise FileNotFoundError(path)
        data = payloads[path]
        assert len(data) <= limit
        if path.startswith("shards/"):
            with gate:
                counters["active"] += 1
                counters["shardReads"] += 1
                counters["shardBytes"] += len(data)
                counters["peakConcurrentReads"] = max(counters["active"], counters["peakConcurrentReads"])
            try:
                time.sleep(0.010)
            finally:
                with gate:
                    counters["active"] -= 1
        return data

    connect = sqlite3.connect
    write_windows = []
    def traced_connect(*args, **kwargs):
        db = connect(*args, **kwargs)
        begin = None
        def trace(statement):
            nonlocal begin
            if statement == "BEGIN IMMEDIATE":
                begin = time.perf_counter()
            elif statement == "COMMIT" and begin is not None:
                write_windows.append((time.perf_counter() - begin) * 1000)
                begin = None
        db.set_trace_callback(trace)
        return db

    parallel = {"parallel": True} if "parallel" in inspect.signature(v2.refresh_from_mirror).parameters else {}
    tracemalloc.start()
    started = time.perf_counter()
    try:
        with patch.object(v2.sqlite3, "connect", traced_connect):
            assert v2.refresh_from_mirror(root, read, **parallel)
        elapsed = (time.perf_counter() - started) * 1000
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert len(write_windows) == 1
    result = v2.lookup(root, "react-dom", "18.2.0", "18.3.1")
    assert result["status"] == "found" and len(result["knowledge"]) == 16
    return {**counters, "wallMs": round(elapsed, 3), "writeTransactionMs": round(write_windows[0], 3),
            "peakPythonBytes": peak}


def main():
    fixture = SharedKnowledgeV2Tests()
    fixture.setUp()
    try:
        data = workload(fixture)
        samples = {"cold": [], "warm": []}
        for _ in range(7):
            with tempfile.TemporaryDirectory() as root:
                for mode in samples:
                    samples[mode].append(measure(Path(root), data))
        print(json.dumps({"python": sys.version.split()[0], "platform": sys.platform,
                          "indexSha256": hashlib.sha256(data["index.json"]).hexdigest(),
                          "shards": 16, "injectedMsPerShard": 10, "trials": samples,
                          "medians": {mode: {k: statistics.median(row[k] for row in runs) for k in runs[0]}
                                      for mode, runs in samples.items()}}, indent=2))
    finally:
        fixture.doCleanups()


if __name__ == "__main__":
    main()
