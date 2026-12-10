#!/usr/bin/env python3
"""Apply the preset P3-A gate once; never rewrite or select measured samples."""
import argparse
import json
from pathlib import Path
import statistics

PROFILES = {"small", "workspace", "batch"}
MODES = {"fresh-process", "verification-cache-cold", "warm-repeat"}


def compare(before, after):
    failures, rows = [], {}
    if before["plan"] != after["plan"]:
        failures.append("FROZEN_FIXTURE_CHANGED")
    if before["toolchain"] != after["toolchain"]:
        failures.append("TOOLCHAIN_CHANGED")
    for label, report in (("before", before), ("after", after)):
        if set(report["results"]) != PROFILES:
            failures.append(f"{label}:PROFILE_MATRIX_CHANGED")
        for profile in PROFILES:
            if set(report["results"].get(profile, {})) != MODES:
                failures.append(f"{label}:{profile}:MODE_MATRIX_CHANGED")
    for profile in sorted(PROFILES):
        rows[profile] = {}
        for mode in sorted(MODES):
            old = before["results"][profile][mode]
            new = after["results"][profile][mode]
            old_runs, new_runs = old["runs"], new["runs"]
            if len(old_runs) != 5 or len(new_runs) != 5:
                failures.append(f"{profile}:{mode}:REPETITION_COUNT_CHANGED")
            old_values = [run["milliseconds"] for run in old_runs]
            new_values = [run["milliseconds"] for run in new_runs]
            old_median, new_median = statistics.median(old_values), statistics.median(new_values)
            noise = max(old_values) - min(old_values)
            allowance = max(noise, old_median * 0.15)
            identities = {run["responseSha256"] for run in old_runs + new_runs}
            if len(identities) != 1:
                failures.append(f"{profile}:{mode}:FUNCTIONAL_RESPONSE_CHANGED")
            if any(run["networkRequests"] or run["subprocesses"] for run in old_runs + new_runs):
                failures.append(f"{profile}:{mode}:ACTION_SCOPE_CHANGED")
            target = profile == "workspace" and mode == "warm-repeat"
            absolute_gain = old_median - new_median
            percentage_gain = absolute_gain / old_median * 100
            if target:
                if absolute_gain < 5 or percentage_gain < 25:
                    failures.append("TARGET_BELOW_PRESET_25_PERCENT_AND_5_MS")
                if absolute_gain <= noise:
                    failures.append("TARGET_EFFECT_NOT_ABOVE_OBSERVED_BASELINE_RANGE")
            elif new_median - old_median > allowance:
                failures.append(f"{profile}:{mode}:REGRESSION_EXCEEDS_PRESET_ALLOWANCE")
            rows[profile][mode] = {
                "beforeMedianMilliseconds": old_median, "afterMedianMilliseconds": new_median,
                "gainMilliseconds": absolute_gain, "gainPercent": percentage_gain,
                "beforeRangeMilliseconds": noise, "nonTargetRegressionAllowanceMilliseconds": allowance,
                "responseHashEqual": len(identities) == 1, "target": target,
                "beforePeakPythonProbeBytes": old["separatePythonPeakBytesProbe"],
                "afterPeakPythonProbeBytes": new["separatePythonPeakBytesProbe"],
            }
    return {"schema": 1, "decision": "REJECTED" if failures else "ACCEPTED",
            "baselineCommit": before["codeCommit"], "candidateCommit": after["codeCommit"],
            "preset": {"target": "workspace/warm-repeat", "minimumGainPercent": 25,
                       "minimumGainMilliseconds": 5, "repetitions": 5,
                       "otherProfiles": "maximum of baseline full range and 15 percent of median",
                       "functionalParity": "all response SHA-256 values identical"},
            "failures": failures, "profiles": rows,
            "limits": ["No OS page-cache control; cold means empty verification memo",
                       "No AST-bearing records; no AST improvement is asserted",
                       "Python probe measures one separate action, not whole-process RSS",
                       "Full raw measurements remain authoritative; no p95/p99 estimate"]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--before", type=Path, required=True)
    parser.add_argument("--after", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = compare(json.loads(args.before.read_bytes()), json.loads(args.after.read_bytes()))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2, sort_keys=True) + "\n")
    print(json.dumps(result, sort_keys=True))
    raise SystemExit(0 if result["decision"] == "ACCEPTED" else 1)


if __name__ == "__main__":
    main()
