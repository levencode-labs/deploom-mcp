"""Version-pinned local syntax workload for cold, warm, changed and capped inspections."""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import tracemalloc
from unittest.mock import patch

def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--python-memory", action="store_true")
    args = parser.parse_args()
    sys.path.insert(0, str(args.source_root.resolve() / "src"))
    from deploom_mcp import migration_usage as usage

    results = []
    original = usage.run_process
    for series in range(5):
        with tempfile.TemporaryDirectory() as scratch:
            root = Path(scratch).resolve()
            project, state = root / "project", root / "state"
            project.mkdir()
            for i in range(48):
                text = ("import { useId } from 'react';\n" if i < 8 else "") + f"export const n{i} = {i};\n"
                (project / f"{i:02}.ts").write_text(text, encoding="utf-8")
            for phase in ("cold", "warm", "one-change", "capped"):
                if phase == "one-change":
                    (project / "47.ts").write_text("import { useState } from 'react';\n", encoding="utf-8")
                if phase == "capped":
                    (project / "47.ts").write_text("import 'react';\n" * 35, encoding="utf-8")
                calls = []
                def counted(argv, **kwargs):
                    payload = json.loads(Path(argv[-1]).read_bytes())
                    calls.append(len(payload["files"]))
                    return original(argv, **kwargs)
                if args.python_memory:
                    tracemalloc.start()
                started = time.perf_counter()
                with patch.object(usage, "run_process", counted):
                    output = usage.inspect_usage(project, ["react"], state, deadline=time.monotonic() + 30,
                                                 source_identity="changes-" + phase)
                elapsed = (time.perf_counter() - started) * 1000
                memory = tracemalloc.get_traced_memory()[1] if args.python_memory else None
                if args.python_memory:
                    tracemalloc.stop()
                assert output["localCoverage"]["scanned"] == 48, output
                assert output["localCoverage"]["omittedObservations"] > 0 if phase == "capped" else output["status"] == "OBSERVED_SYNTAX_ONLY"
                semantic = {key: output[key] for key in ("status", "reason", "localCoverage", "observations", "fileManifestDigest")}
                results.append({"series": series, "phase": phase, "wallMs": round(elapsed, 3), "parserCalls": len(calls),
                                "parsedFiles": calls, "parserCpuSeconds": output.get("parserReportedCpuSeconds"),
                                "peakPythonAllocatedBytes": memory,
                                "observableSha256": hashlib.sha256(json.dumps(semantic, sort_keys=True).encode()).hexdigest()})
    node = shutil.which("node")
    print(json.dumps({"os":sys.platform, "python":sys.version.split()[0],
                      "node":subprocess.check_output([node, "--version"], text=True).strip(),
                      "typescriptSha256":usage._BUNDLED_PARSER_SHA256, "rows":results}, indent=2))


if __name__ == "__main__":
    main()
