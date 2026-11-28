#!/usr/bin/env python3
"""Reproduce reviewed Stage B reference links from immutable retained Git bytes.

This maintainer command only reads the supplied npm repository. It never
fetches URLs, installs packages, or executes a migration fixture. Runtime
readers consume the bundled result and must match every record/scope binding.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import zipfile

REPOSITORY = "levencode-labs/deploom-npm"
SOURCE_COMMIT = "b03d1549373db4fb9353bafbd66cda0f7af793ca"
BUNDLE = "knowledge/review/stage-b/qualification"
FIXTURES = {"package-managers": "fixtures/stageb-package-managers",
            "react-ui": "fixtures/stageb-react-ui",
            "typescript-workspaces": "fixtures/stageb-typescript-workspaces"}
B_RECORDS = {
    "stageb-prettier3-async-package-managers": "package-managers",
    "stageb-zod4-issues-package-managers": "package-managers",
    "stageb-typescript6-composite-workspace": "typescript-workspaces",
    "stageb-react-dom19-coupled-browser-transition": "react-ui",
    "stageb-react-router7-coupled-browser-splat": "react-ui",
}
DESTINATION = Path(__file__).resolve().parents[1] / "src/deploom_mcp/knowledge-reference-catalog.json"


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode("ascii")


def sha256(raw):
    return hashlib.sha256(raw).hexdigest()


def require(condition, message):
    if not condition:
        raise ValueError(message)


def git(repo, *args):
    return subprocess.check_output(["git", "-C", str(repo), *args], timeout=30)


def blob(repo, path, *, commit=SOURCE_COMMIT):
    require(re.fullmatch(r"[a-f0-9]{40}", commit) is not None, "Exact source commit required")
    require(isinstance(path, str) and not PurePosixPath(path).is_absolute()
            and not set(PurePosixPath(path).parts) & {"", ".", ".."}, "Invalid retained path")
    listing = git(repo, "ls-tree", "-z", commit, "--", path).split(b"\0")
    require(len(listing) == 2 and listing[-1] == b"", "Retained path must name one Git object")
    header, name = listing[0].split(b"\t", 1)
    mode, kind, oid = header.split()
    require(mode in {b"100644", b"100755"} and kind == b"blob" and name.decode() == path,
            "Retained path must be a regular Git blob")
    raw = git(repo, "cat-file", "blob", oid.decode("ascii"))
    require(len(raw) <= 16_000_000, "Retained blob exceeds bound")
    return raw


def reference(path, raw):
    return {"url": f"https://github.com/{REPOSITORY}/blob/{SOURCE_COMMIT}/{path}",
            "sha256": sha256(raw), "bytes": len(raw)}


def cohort(report, suite):
    if suite == "react-ui":
        before, after = report["packages"]["before"], report["packages"]["after"]
    elif suite == "package-managers":
        arms = report["results"][0]["arms"]
        before, after = arms["before"]["versions"], arms["after"]["versions"]
    else:
        transition = report["transition"]
        before, after = {transition["package"]: transition["from"]}, {transition["package"]: transition["to"]}
    require(set(before) == set(after) and 1 <= len(before) <= 16, "Incomplete report cohort")
    return [{"package": name, "from": before[name], "to": after[name], "held": before[name] == after[name]}
            for name in sorted(before)]


def build(repo):
    corpus_raw = blob(repo, "knowledge/v2/records.json")
    corpus = json.loads(corpus_raw)
    ledger_raw = blob(repo, "knowledge/v3/evidence-scopes.json")
    ledger = json.loads(ledger_raw)
    manifest_raw = blob(repo, BUNDLE + "/manifest.json")
    manifest = json.loads(manifest_raw)
    fixture_commit = manifest["source"]["commit"]
    run = manifest["qualification"]["workflowRunId"]
    require(manifest["qualification"]["status"] == "passed" and manifest["qualification"]["requiredLegs"] == 10,
            "Complete qualification required")
    git(repo, "merge-base", "--is-ancestor", fixture_commit, SOURCE_COMMIT)
    by_id = {row["id"]: row for row in corpus["records"]}
    retained, reports, receipts, receipt_hashes = {}, {}, {}, {}
    for artifact in manifest["artifacts"]:
        archive = artifact["archive"]
        raw = blob(repo, BUNDLE + "/" + archive["path"])
        require(len(raw) == archive["bytes"] and sha256(raw) == archive["sha256"]
                and artifact["githubDigest"] == "sha256:" + sha256(raw), "Artifact digest changed")
        with zipfile.ZipFile(io.BytesIO(raw)) as zipped:
            require(sorted(zipped.namelist()) == sorted(item["path"] for item in artifact["members"]), "Artifact members changed")
            for member in artifact["members"]:
                path = BUNDLE + "/" + artifact["extractedDirectory"] + "/" + member["path"]
                member_raw = blob(repo, path)
                require(len(member_raw) == member["bytes"] and sha256(member_raw) == member["sha256"]
                        and zipped.read(member["path"]) == member_raw, "Retained member bytes changed")
                retained[path] = member_raw
                if member["path"] == "execution.json":
                    reports[artifact["id"]] = (json.loads(member_raw), reference(path, member_raw))
                elif member["path"] == "receipt.json":
                    receipts[artifact["id"]] = json.loads(member_raw)
                    receipt_hashes[artifact["id"]] = sha256(member_raw)
    acceptance_raw = retained[BUNDLE + "/" + manifest["verification"]["acceptancePath"]]
    acceptance = json.loads(acceptance_raw)
    require(sha256(acceptance_raw) == manifest["verification"]["acceptanceSha256"]
            and acceptance["status"] == "passed" and acceptance["sourceCommit"] == fixture_commit
            and acceptance["runId"] == run and acceptance["requiredLegs"] == 10, "Acceptance binding changed")
    verified = {(leg["suite"], leg["runner"], leg["manager"]): leg for leg in acceptance["verifiedLegs"]}
    expected = {(suite, runner, manager) for suite in FIXTURES for runner in ("ubuntu-22.04", "windows-latest")
                for manager in (("npm", "pnpm", "yarn") if suite == "package-managers" else ("npm",))}
    require(set(verified) == expected and len(acceptance["verifiedLegs"]) == 10
            and len(manifest["legs"]) == 10
            and {(leg["suite"], leg["runner"], leg["manager"]) for leg in manifest["legs"]} == expected,
            "Qualification matrix changed")
    inputs = {}
    for leg in manifest["legs"]:
        key = leg["suite"], leg["runner"], leg["manager"]
        receipt = receipts[leg["artifactId"]]
        report, ref = reports[leg["artifactId"]]
        require(key in expected and leg["status"] == "passed" and report["status"] == "passed"
                and receipt["sourceCommit"] == fixture_commit and receipt["workflow"]["runId"] == run
                and (receipt["suite"], receipt["runner"], receipt["manager"]) == key
                and verified[key]["receiptSha256"] == receipt_hashes[leg["artifactId"]]
                and receipt["execution"]["sha256"] == ref["sha256"]
                and verified[key]["executionSha256"] == ref["sha256"]
                and verified[key]["inputManifestSha256"] == receipt["inputManifestSha256"]
                and receipt["inputManifestSha256"] == sha256(canonical(receipt["inputs"])), "Execution binding changed")
        if leg["suite"] not in inputs:
            for entry in receipt["inputs"]:
                raw = blob(repo, entry["path"], commit=fixture_commit)
                require(len(raw) == entry["bytes"] and sha256(raw) == entry["sha256"], "Fixture input changed")
            inputs[leg["suite"]] = receipt["inputs"]
        require(inputs[leg["suite"]] == receipt["inputs"], "Legs have different fixture inputs")
    reviews = {decision["id"]: (source, decision) for source in ledger["sources"] for decision in source["records"]}
    result = {}
    for record_id, suite in sorted(B_RECORDS.items()):
        row = by_id[record_id]
        source, review = reviews[record_id]
        require(review["recordSha256"] == sha256(canonical(row)) and review["level"] == "fixture-behavior",
                "Record review changed")
        expected_source = f"https://github.com/{REPOSITORY}/blob/{fixture_commit}/{FIXTURES[suite]}/check.cjs"
        require(row["evidence"]["source"] == source["source"] == expected_source
                and row["evidence"]["fixtureSha256"] == source["fixtureSha256"], "Fixture source changed")
        require(sha256(blob(repo, FIXTURES[suite] + "/check.cjs", commit=fixture_commit)) == source["fixtureSha256"],
                "Reviewed fixture checker digest changed")
        for entry in source["inputs"]:
            raw = blob(repo, entry["path"], commit=fixture_commit)
            require(len(raw) == entry["bytes"] and sha256(raw) == entry["sha256"], "Reviewed input changed")
        bound_scope = {"schema": 1, "source": source["source"], "fixtureSha256": source["fixtureSha256"],
                       "inputs": source["inputs"], "review": review}
        chosen = [leg for leg in manifest["legs"] if leg["suite"] == suite]
        cohorts = [cohort(reports[leg["artifactId"]][0], suite) for leg in chosen]
        require(cohorts and all(value == cohorts[0] for value in cohorts), "Reported cohorts disagree")
        representative = next(leg for leg in chosen if leg["runner"] == "ubuntu-22.04" and leg["manager"] == "npm")
        result[record_id] = {
            "recordSha256": review["recordSha256"], "source": source["source"],
            "fixtureSha256": source["fixtureSha256"], "retainedInputSha256": sha256(canonical(bound_scope)),
            "fixtureSourceCommit": fixture_commit, "referenceStatus": "REFERENCE_ONLY", "bytesAvailable": False,
            "reports": [reports[leg["artifactId"]][1] for leg in chosen],
            "manifests": [reference(BUNDLE + "/manifest.json", manifest_raw),
                          reference("knowledge/v3/evidence-scopes.json", ledger_raw)],
            "ci": [{"url": manifest["qualification"]["workflowUrl"]}],
            "jointMigration": {"status": "RETAINED_TEST_COHORT", "packages": cohorts[0],
                               "sourceReport": reports[representative["artifactId"]][1],
                               "recipientRequirement": "VERIFY_RECORD_CONDITIONS; the tested fixture cohort does not add recipient-project requirements."},
        }
    return {"schema": 1, "authority": "REVIEWED_BUNDLED_REFERENCES", "sourceRepository": REPOSITORY,
            "sourceCommit": SOURCE_COMMIT, "corpusSha256": sha256(corpus_raw),
            "reviewLedgerSha256": sha256(ledger_raw), "qualificationManifest": reference(BUNDLE + "/manifest.json", manifest_raw),
            "referenceStatus": "REFERENCE_ONLY", "bytesAvailable": False, "records": result}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--npm-repo", type=Path, required=True)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    raw = canonical(build(args.npm_repo.resolve()))
    if args.check:
        require(DESTINATION.is_file() and DESTINATION.read_bytes() == raw, "Knowledge reference catalog is stale")
    else:
        DESTINATION.write_bytes(raw)
    print(json.dumps({"status": "current" if args.check else "generated", "records": 5,
                      "sourceCommit": SOURCE_COMMIT, "catalogSha256": sha256(raw), "bytes": len(raw)}, sort_keys=True))


if __name__ == "__main__":
    main()
