"""Measure declared synthetic controls against an installed wheel, without project uploads."""
import argparse
from collections import Counter
import hashlib
from importlib.metadata import distribution
import json
from pathlib import Path
import sys

import deploom_mcp


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path, help="New JSON file for the full observation matrix")
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[1]
    client = Path(deploom_mcp.__file__).resolve()
    dist = distribution("deploom-mcp")
    if client != Path(dist.locate_file("deploom_mcp/__init__.py")).resolve() or client.is_relative_to(root / "src"):
        parser.error("Run outside the source tree with an installed, non-editable wheel")
    sys.path.insert(0, str(root / "tests"))
    import test_knowledge_recipients as matrix
    rows = []
    fixture = matrix.SignedRecipientControls()
    try:
        fixture.setUp()
        for profile in matrix.PROFILES:
            for name, mutation, expected in matrix.controls(profile):
                result = fixture.run_control(profile, name, mutation)
                rows.append({"mode": profile, "case": name, "expected": expected, "actual": result["status"]})
    finally:
        fixture.doCleanups()
    raw = (json.dumps(rows, indent=2) + "\n").encode()
    with args.output.open("xb") as output:
        output.write(raw)
    print(json.dumps({
        "version": dist.version,
        "scope": "SYNTHETIC_SIGNED_V4_LOCAL_CONTROLS",
        "controlsSha256": hashlib.sha256(Path(matrix.__file__).read_bytes()).hexdigest(),
        "resultsSha256": hashlib.sha256(raw).hexdigest(),
        "counts": dict(Counter(f"{row['expected']} -> {row['actual']}" for row in rows))
    }, indent=2))
    return int(any(row["expected"] != row["actual"] for row in rows))


if __name__ == "__main__":
    sys.exit(main())
