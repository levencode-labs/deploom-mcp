#!/usr/bin/env python3
"""Exercise Stage C MCP handlers from an installed candidate outside checkout.

This uses an ephemeral test signer and retained Stage B record inputs. It does
not qualify release A, production signatures, OSV freshness or registry install.
Run with no PYTHONPATH and the candidate wheel already installed in a clean
venv; the import guard rejects a checkout/editable distribution.
"""
from __future__ import annotations
import argparse
import asyncio
import hashlib
import importlib.metadata
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import time
from unittest.mock import patch


def canonical(value):
    return (json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True) + "\n").encode()


def assert_installed():
    import deploom_mcp
    from deploom_mcp import shared_knowledge_batch, shared_knowledge_evidence
    dist = importlib.metadata.distribution("deploom-mcp")
    direct = json.loads(dist.read_text("direct_url.json") or "{}")
    if direct.get("dir_info", {}).get("editable"):
        raise RuntimeError("C user-path gate rejects editable installations")
    files = dist.files or ()
    hashes = {}
    for module in (deploom_mcp, shared_knowledge_batch, shared_knowledge_evidence):
        imported = Path(module.__file__).resolve()
        matching = [entry for entry in files if Path(dist.locate_file(entry)).resolve() == imported]
        if len(matching) != 1 or "site-packages" not in imported.parts:
            raise RuntimeError("C user-path gate requires imports from installed wheel files")
        hashes[module.__name__] = hashlib.sha256(imported.read_bytes()).hexdigest()
    return {"version": dist.version, "origin": "INSTALLED_WHEEL", "moduleSha256": hashes}


def publish_test_pair(root, records):
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives import serialization
    from deploom_mcp import knowledge_freshness, shared_records_v2 as signed, shared_records_v3 as scoped
    key = Ed25519PrivateKey.generate()
    pin = root / "ephemeral-test-public.hex"
    pin.write_text(key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw).hex())
    original = signed.public_key_file
    signed.public_key_file = pin
    issued_at = int(time.time())
    try:
        for reader in (signed, scoped):
            rows = records if reader is scoped else [{k: v for k, v in r.items() if k != "evidenceScope"} for r in records]
            buckets, resources = {}, {}
            index = {"schema": reader.SCHEMA, "revision": 100, "sourceSha256": hashlib.sha256(canonical(rows)).hexdigest(),
                     "recordCount": len(rows), "buckets": {}}
            for row in rows:
                bucket = hashlib.sha256(row["package"].encode()).hexdigest()[:2]
                buckets.setdefault(bucket, []).append(row)
            for bucket, selected in buckets.items():
                payload = canonical({"schema": 2, "records": selected})
                digest = hashlib.sha256(payload).hexdigest()
                name = f"shards/{bucket}/{digest}.json"
                index["buckets"][bucket] = [{"path": name, "sha256": digest, "bytes": len(payload), "records": len(selected)}]
                resources[name] = payload
            raw = canonical(index)
            resources["index.json"] = raw
            resources["index.sig"] = key.sign(reader.DOMAIN + hashlib.sha256(raw).digest())
            statement = canonical({"schema": 1, "editionSchema": reader.SCHEMA, "revision": index["revision"],
                                   "indexSha256": hashlib.sha256(raw).hexdigest(), "issuedAt": issued_at,
                                   "expiresAt": issued_at + knowledge_freshness.AGE})
            resources["freshness.json"] = statement
            resources["freshness.sig"] = key.sign(knowledge_freshness.DOMAIN + hashlib.sha256(statement).digest())
            # Test-only bytes: no public transport or production signer.
            assert signed._refresh(root, lambda path, limit: resources[path], if_due=False,
                                   database=reader.DB, domain=reader.DOMAIN, schema=reader.SCHEMA)
        return original
    except BaseException:
        signed.public_key_file = original
        raise


def wire(result, *, diagnostic=False):
    value = result.structured_content
    if not isinstance(value, dict) or (result.is_error and not diagnostic):
        raise RuntimeError("MCP handler failed: " + repr(value))
    return value


TEST_LOOP_SETUP = """
import asyncio, json, runpy, socket, sys
from pathlib import Path
assert not any(name == 'deploom_mcp' or name.startswith('deploom_mcp.') for name in sys.modules)
# Windows Proactor builds its stdlib wakeup socketpair with loopback connect.
# Prepare that real loop before the network guard and before product imports.
_policy = asyncio.get_event_loop_policy()
_normal_loop_factory = _policy.new_event_loop
_no_override = object()
_old_factory_override = vars(_policy).get('new_event_loop', _no_override)
_prepared_loop = _normal_loop_factory()
_prepared_loop_taken = False
def _restore_loop_factory():
    if _old_factory_override is _no_override:
        vars(_policy).pop('new_event_loop', None)
    else:
        _policy.new_event_loop = _old_factory_override
def _take_prepared_loop_once():
    global _prepared_loop_taken
    if _prepared_loop_taken:
        raise AssertionError('Prepared stdlib loop can be consumed only once')
    _prepared_loop_taken = True
    _restore_loop_factory()
    return _prepared_loop
# asyncio.Runner creates its loop through the policy; set_event_loop alone
# would leave Runner constructing a second Proactor under the strict guard.
_policy.new_event_loop = _take_prepared_loop_once
def forbidden(*args, **kwargs):
    raise AssertionError('Network forbidden in ephemeral Stage C test')
socket.getaddrinfo = forbidden
socket.create_connection = forbidden
socket.socket.connect = forbidden
def _running_loop_receipt():
    assert asyncio.get_running_loop() is _prepared_loop
    assert _prepared_loop_taken and _policy.new_event_loop == _normal_loop_factory
    assert socket.getaddrinfo is forbidden and socket.create_connection is forbidden
    assert socket.socket.connect is forbidden
    return {'source': 'STDLIB_DEFAULT_POLICY', 'loopClass': type(_prepared_loop).__name__,
            'preparedBeforeProductImports': True, 'preparedBeforeNetworkGuard': True,
            'runnerConsumedPreparedLoop': True, 'oneUseFactoryRestored': True,
            'networkGuardBeforeProductImports': True, 'networkAddressExceptions': [],
            'scope': 'Product DNS/connect entry points blocked; stdlib loop self-pipe prepared first.'}
"""


TEST_BOOTSTRAP = TEST_LOOP_SETUP + """
_key_file, _loop_receipt_file = map(Path, sys.argv[1:3])
def _record_running_loop():
    _loop_receipt_file.write_text(json.dumps(_running_loop_receipt(), sort_keys=True) + '\\n', encoding='utf-8')
_prepared_loop.call_soon(_record_running_loop)
try:
    from deploom_mcp import shared_records_v2
    shared_records_v2.public_key_file = _key_file
    sys.argv = ['deploom-mcp']
    runpy.run_module('deploom_mcp', run_name='__main__')
finally:
    _restore_loop_factory()
    if not _prepared_loop.is_closed():
        _prepared_loop.close()
"""


async def exercise(records, settings, key_file, loop_receipt_file):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    transitions = [{"package": row["package"], "from_version": row["verifiedTransitions"][0]["from"],
                    "to_version": row["verifiedTransitions"][0]["to"], "package_manager": "npm"} for row in records]
    environment = dict(os.environ, **settings)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    parameters = StdioServerParameters(command=sys.executable,
        args=["-I", "-B", "-c", TEST_BOOTSTRAP, str(key_file), str(loop_receipt_file)], env=environment)
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            advertised = {tool.name for tool in (await session.list_tools()).tools}
            assert {"get_shared_migration_knowledge_batch", "get_shared_migration_evidence", "get_installed_state"} <= advertised
            summary = wire(await session.call_tool("get_shared_migration_knowledge_batch", {"transitions": transitions}))
            assert summary["snapshotSchema"] == 3 and len(summary["results"]) == 5
            details = []
            for row in summary["results"]:
                assert row["matchingCount"] == 1 and len(row["knowledge"]) == 1
                card = row["knowledge"][0]
                assert card["matchStrength"] == "verified-exact-transition"
                assert card["evidenceScope"]["level"] == "fixture-behavior"
                assert card["applicability"]["status"] == "UNKNOWN"
                detail = wire(await session.call_tool("get_shared_migration_evidence", {**row["evidenceRequest"], "record_id": card["id"]}))
                assert detail["snapshotSha256"] == summary["snapshotSha256"]
                inspected = detail["knowledge"][0]
                assert inspected["evidenceAvailability"]["retainedInputs"]["status"] == "DIGEST_ONLY"
                assert not inspected["evidenceAvailability"]["retainedInputs"]["manifestAvailable"]
                assert inspected["nextProjectCheck"] == card["verification"][0]
                details.append({"recordId": inspected["recordId"], "recommendationId": inspected["recommendationId"],
                                "nextProjectCheck": inspected["nextProjectCheck"], "authority": inspected["authority"],
                                "recipientApplicability": inspected["applicability"]["status"],
                                "referenceCatalog": inspected.get("referenceCatalog"),
                                "jointMigration": inspected["jointMigration"],
                                "reports": inspected["evidenceAvailability"]["reports"]})
            assert details[-2]["recommendationId"] != details[-1]["recommendationId"]
            assert len(details[-2]["jointMigration"]["packages"]) == 4
            assert details[-2]["jointMigration"]["packages"] == details[-1]["jointMigration"]["packages"]
            assert all(detail["reports"]["status"] == "REFERENCE_ONLY" for detail in details)
            assert all(detail["referenceCatalog"]["signedRecord"] is False for detail in details)
            diagnostics = wire(await session.call_tool("get_installed_state", {}), diagnostic=True)
            assert diagnostics["readOnly"] and diagnostics["requiresProjectVerification"]
            assert diagnostics["runtime"]["loadingSource"] == "INSTALLED_WHEEL"
            assert diagnostics["runtime"]["status"] == "READY"
            assert diagnostics["sources"]["knowledgeV2"]["status"] == "READY"
            assert diagnostics["sources"]["knowledgeV3"]["status"] == "READY"
            assert diagnostics["sources"]["osv"]["status"] == "UNKNOWN"
            assert diagnostics["knowledgeStates"]["published"]["status"] == "NOT_CHECKED"
            return {"query": summary, "evidence": details, "diagnostics": diagnostics,
                    "mcpStdio": {"initialized": True, "toolsAdvertised": sorted(advertised),
                                 "testTrustAnchor": "EPHEMERAL_IN_CHILD_MEMORY", "network": "FORBIDDEN"}}


async def production_anchor_startup(settings):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    environment = dict(os.environ, **settings)
    environment.pop("PYTHONPATH", None)
    environment.pop("PYTHONHOME", None)
    parameters = StdioServerParameters(command=sys.executable, args=["-I", "-B", "-m", "deploom_mcp"], env=environment)
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {tool.name for tool in (await session.list_tools()).tools}
            assert "get_installed_state" in tools
            diagnostics = wire(await session.call_tool("get_installed_state", {}), diagnostic=True)
            assert diagnostics["readOnly"] and diagnostics["requiresProjectVerification"]
            assert diagnostics["runtime"]["loadingSource"] == "INSTALLED_WHEEL"
            assert diagnostics["runtime"]["status"] == "READY"
            assert diagnostics["sources"]["knowledgeV3"]["status"] == "UNKNOWN"
            return {"initialized": True, "trustAnchor": "DEFAULT_PRODUCTION", "diagnostics": diagnostics}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--records", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    runtime = assert_installed()
    inputs = args.records.read_bytes()
    data = json.loads(inputs)
    records = data["records"]
    assert len(records) == 5 and all(r["id"].startswith("stageb-") for r in records)
    with tempfile.TemporaryDirectory() as temporary, tempfile.TemporaryDirectory() as control_temporary:
        root = Path(temporary)
        loop_receipt_file = Path(control_temporary) / "stdlib-loop.json"
        record_root = root / "records"
        record_root.mkdir()
        from deploom_mcp import shared_records_v2 as signed
        original = publish_test_pair(record_root, records)
        settings = {"DEPLOOM_MCP_RECORDS_DIR": str(record_root), "DEPLOOM_MCP_OSV_DIR": str(root / "osv"),
                    "DEPLOOM_MCP_RECORDS_MIRROR_ONLY": "0", "DEPLOOM_MCP_LOCAL_CACHE_ONLY": "1",
                    "DEPLOOM_MCP_KNOWLEDGE_DISABLED": "0", "DEPLOOM_MCP_DISABLE_EXTERNAL_EVIDENCE": "0",
                    "DEPLOOM_MCP_PRIVATE_SCOPES": ""}
        try:
            before = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                      for p in root.rglob("*") if p.is_file()}
            with patch.dict(os.environ, settings):
                path = asyncio.run(exercise(records, settings, record_root / "ephemeral-test-public.hex", loop_receipt_file))
                loop_receipt = json.loads(loop_receipt_file.read_bytes())
                assert loop_receipt["runnerConsumedPreparedLoop"] and loop_receipt["oneUseFactoryRestored"]
                assert loop_receipt["networkGuardBeforeProductImports"] and loop_receipt["networkAddressExceptions"] == []
                path["mcpStdio"]["loopSetup"] = loop_receipt
                # Independent startup with the default production trust root,
                # unmodified installed module entrypoint and no test fixture.
                default_settings = dict(settings, DEPLOOM_MCP_RECORDS_DIR=str(root / "empty-records"))
                path["defaultAnchorStartup"] = asyncio.run(production_anchor_startup(default_settings))
            after = {p.relative_to(root).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
                     for p in root.rglob("*") if p.is_file()}
            assert before == after, "The read-only path changed local state"
        finally:
            signed.public_key_file = original
    report = {"schema": 1, "status": "PASS", "purpose": "installed Stage C candidate user path; ephemeral TEST signer",
              "productionReleaseAcceptance": False, "productionSignatureAcceptance": False,
              "runtime": runtime, "inputSha256": hashlib.sha256(inputs).hexdigest(),
              "fixtureChildNetwork": "FORBIDDEN", "localStateUnchanged": True, **path}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_bytes(canonical(report))
    print(json.dumps({"status": "PASS", "runtime": runtime, "inputSha256": report["inputSha256"],
                      "checks": "migration query -> distinct recommendations -> pinned evidence -> installed diagnostics -> project check"}, sort_keys=True))


if __name__ == "__main__":
    main()
