"""Real npm/Yarn executables against a localhost registry; no package installs.

Opt in with DEPLOOM_NATIVE_AUDIT_TESTS=1 after provisioning the CLI binaries.
The dedicated audit workflow executes these tests from an installed wheel.
"""
from __future__ import annotations

import asyncio
import gzip
from hashlib import sha256
from datetime import datetime, timedelta, timezone
from ipaddress import IPv4Address
import json
import os
import ssl
import tempfile
import threading
import unittest
from unittest.mock import patch
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from deploom_mcp.dependency_audit import audit_dependencies


class Registry:
    def __init__(self, findings=True, fail=False, redirect=None, covered=False, *, package="sample-dep", tls=None):
        self.covered, self.package, self.tls = covered, package, tls
        self.findings, self.fail, self.redirect = findings, fail, redirect
        self.requests, self.payloads = [], []
        self.metadata_redirect = None

    def __enter__(self):
        outer = self
        class Handler(BaseHTTPRequestHandler):
            def emit(self, status, value, *, coverage=False):
                raw = json.dumps(value).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                if coverage:
                    self.send_header("X-DepLoom-Advisory-Coverage", "complete-v1")
                self.end_headers()
                self.wfile.write(raw)
            def do_POST(self):
                outer.requests.append(self.path)
                raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                if self.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                outer.payloads.append(json.loads(raw))
                if outer.redirect:
                    self.send_response(307)
                    self.send_header("Location", outer.redirect + self.path)
                    self.end_headers()
                    return
                if outer.fail:
                    return self.emit(503, {"error": "synthetic audit unavailable"})
                if self.path.endswith("/advisories/bulk"):
                    advisory = {"id": 123456, "name": outer.package, "url": "https://example.invalid/advisory", "title": "Synthetic test advisory", "severity": "high", "vulnerable_versions": "<2.0.0", "cwe": [], "cvss": {"score": 7.5, "vectorString": None}}
                    complete = outer.covered and outer.payloads[-1] == {outer.package: ["1.0.0"]}
                    return self.emit(200, {outer.package: [advisory] if outer.findings else []}
                                     if outer.findings or complete else {}, coverage=complete)
                self.emit(404, {"error": "unsupported test endpoint"})
            def do_GET(self):
                outer.requests.append(self.path)
                if outer.metadata_redirect:
                    self.send_response(307)
                    self.send_header("Location", outer.metadata_redirect + self.path)
                    self.end_headers()
                    return
                name = unquote(self.path.lstrip("/").split("?")[0])
                self.emit(200, {"name": name, "dist-tags": {"latest": "2.0.0"}, "time": {"created": "2023-01-01T00:00:00Z", "modified": "2026-01-01T00:00:00Z", "1.0.0": "2023-01-01T00:00:00Z", "2.0.0": "2026-01-01T00:00:00Z"}, "versions": {version: {"name": name, "version": version, "dist": {"tarball": outer.url + "/never-download.tgz"}} for version in ("1.0.0", "2.0.0")}})
            def log_message(self, *args):
                pass
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        scheme = "https" if self.tls else "http"
        if self.tls:
            self.server.socket = self.tls.wrap_socket(self.server.socket, server_side=True)
        self.url = f"{scheme}://127.0.0.1:{self.server.server_address[1]}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *args):
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


class BoundPolicyRegistryTests(unittest.TestCase):
    def test_candidate_lag_does_not_follow_registry_metadata_redirect(self):
        import sys
        from requests import Response, Session
        from deploom_mcp.distribution import resolve_core_dir
        from deploom_mcp.workspace_candidate_policy import audit_candidate_policy

        manifest = {"dependencies": {"sample-dep": "1.0.0"}}
        packages = {"": manifest, "node_modules/sample-dep": {"version": "1.0.0"}}
        inputs = {
            "package.json": json.dumps(manifest).encode(),
            "package-lock.json": json.dumps({"packages": packages}).encode(),
        }
        redirect = Response()
        redirect.status_code = 302
        redirect.headers["Location"] = "https://other.example.invalid/sample-dep"
        redirect.raw = unittest.mock.Mock()
        with (
            patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]),
            patch.object(Session, "get", return_value=redirect) as get,
        ):
            lag, policy = audit_candidate_policy(
                inputs, ["package.json"], "https://registry.example.invalid",
                '{"auditReportVersion":2,"vulnerabilities":{}}',
                {"targetLevel": "yellow", "securityEvidenceMode": "REGISTRY_ONLY"},
                seconds=5, use_system_proxy=False,
            )

        get.assert_called_once()
        self.assertEqual(("https://registry.example.invalid/sample-dep",), get.call_args.args)
        self.assertIs(get.call_args.kwargs.get("allow_redirects"), False)
        self.assertEqual(1, lag["unknownDeclarations"])
        self.assertEqual("UNKNOWN", policy["verdict"])


@unittest.skipUnless(os.environ.get("DEPLOOM_NATIVE_AUDIT_TESTS") == "1", "native audit CLI gate is opt-in")
class NativeAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        # Windows TEMP can be an 8.3 alias. Bound reads require the canonical directory name.
        self.base = Path(self.temp.name).resolve()
        self.project = self.base / "project"
        self.project.mkdir()
        self.outputs = self.base / "evidence"

    def fixture(self, manager, registry):
        package = {"name": "fixture", "private": True, "version": "1.0.0", "dependencies": {"sample-dep": "1.0.0"}, "scripts": {"preinstall": "node -e \"require('fs').writeFileSync('SHOULD_NOT_EXIST','bad')\""}}
        if manager == "yarn-berry":
            package["packageManager"] = "yarn@4.9.2"
            (self.project / ".yarnrc.yml").write_text('unsafeHttpWhitelist: ["127.0.0.1"]\n', encoding="utf-8")
            (self.project / "yarn.lock").write_text('''__metadata:
  version: 8
  cacheKey: 10c0

"fixture@workspace:.":
  version: 0.0.0-use.local
  resolution: "fixture@workspace:."
  dependencies:
    sample-dep: "npm:1.0.0"
  languageName: unknown
  linkType: soft

"sample-dep@npm:1.0.0":
  version: 1.0.0
  resolution: "sample-dep@npm:1.0.0"
  languageName: node
  linkType: hard
''', encoding="utf-8")
        elif manager == "yarn-classic":
            package["packageManager"] = "yarn@1.22.22"
            (self.project / "yarn.lock").write_text('# yarn lockfile v1\n\n"sample-dep@1.0.0":\n  version "1.0.0"\n  resolved "' + registry + '/sample-dep-1.0.0.tgz"\n', encoding="utf-8")
        else:
            (self.project / "package-lock.json").write_text(json.dumps({"name": "fixture", "version": "1.0.0", "lockfileVersion": 3, "requires": True, "packages": {"": {"name": "fixture", "version": "1.0.0", "dependencies": package["dependencies"]}, "node_modules/sample-dep": {"version": "1.0.0", "resolved": registry + "/sample-dep-1.0.0.tgz"}}}), encoding="utf-8")
        (self.project / "package.json").write_text(json.dumps(package), encoding="utf-8")
        return {p.name: p.read_bytes() for p in self.project.iterdir()}

    def run_audit(self, manager, registry, **options):
        return asyncio.run(audit_dependencies(project_path=str(self.project), package_manager=manager,
            registry=registry, output_dir=str(self.outputs), deadline_seconds=60, **options))

    def assert_preserved(self, before):
        after = {p.name: p.read_bytes() for p in self.project.iterdir() if p.is_file()}
        self.assertEqual(before, after)
        self.assertFalse((self.project / "node_modules").exists())
        self.assertFalse((self.project / "SHOULD_NOT_EXIST").exists())
        self.assertEqual([], list(self.outputs.glob("audits/*/private-*")))

    def scoped_fixture(self, registry, manager="npm"):
        self.fixture(manager, registry)
        lock = "package-lock.json" if manager == "npm" else "yarn.lock"
        for name in ("package.json", lock):
            path = self.project / name
            text = path.read_text(encoding="utf-8").replace("sample-dep", "@fixture/sample")
            if manager == "yarn-berry" and name == lock:
                text = text.replace("    @fixture/sample:", '    "@fixture/sample":')
            path.write_text(text, encoding="utf-8")
        if manager == "yarn-berry":
            with (self.project / ".yarnrc.yml").open("a", encoding="utf-8") as config:
                config.write(f'npmScopes:\n  fixture:\n    npmRegistryServer: "{registry}"\n')
        else:
            (self.project / ".npmrc").write_text(f"@fixture:registry={registry}\n", encoding="utf-8")
        return {p.name: p.read_bytes() for p in self.project.iterdir()}

    def test_standalone_scoped_npm_requires_approved_audit_registry(self):
        with Registry(findings=False) as scope, Registry(findings=False) as default:
            before = self.scoped_fixture(scope.url)
            with patch.dict(os.environ, {"npm_config_registry": default.url, "NPM_CONFIG_REGISTRY": default.url}):
                report = self.run_audit("npm", None)
        self.assertEqual([], default.requests, f"scoped inventory reached the default registry: {default.payloads}")
        self.assertEqual([], scope.requests)
        self.assertEqual([], report["commands"])
        self.assertEqual("standalone-audit-registry-not-approved", report["error"]["code"])
        self.assertEqual("UNKNOWN", report["security"]["verdict"])
        self.assert_preserved(before)

    def test_standalone_scoped_npm_sends_inventory_only_to_approved_endpoint(self):
        with Registry(findings=False) as approved, Registry(findings=False) as other:
            before = self.scoped_fixture(other.url)
            with patch.dict(os.environ, {"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": approved.url}):
                report = self.run_audit("npm", approved.url)
        self.assertEqual([], other.requests)
        self.assertEqual(["/-/npm/v1/security/advisories/bulk"], approved.requests)
        self.assertEqual([{"@fixture/sample": ["1.0.0"]}], approved.payloads)
        self.assertEqual("NO_KNOWN_FINDINGS", report["security"]["verdict"])
        self.assertEqual(approved.url, report["registry"]["audit"])
        self.assertEqual("HOST_APPROVED_EXPLICIT", report["registry"]["auditSource"])
        self.assert_preserved(before)

    def loopback_tls(self):
        from cryptography import x509
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        key = ec.generate_private_key(ec.SECP256R1())
        subject = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, "DepLoom loopback fixture")])
        now = datetime.now(timezone.utc)
        certificate = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
                       .public_key(key.public_key()).serial_number(x509.random_serial_number())
                       .not_valid_before(now - timedelta(minutes=1)).not_valid_after(now + timedelta(days=1))
                       .add_extension(x509.SubjectAlternativeName([x509.IPAddress(IPv4Address("127.0.0.1"))]), False)
                       .add_extension(x509.BasicConstraints(ca=True, path_length=0), True)
                       .sign(key, hashes.SHA256()))
        cert_path, key_path = self.base / "fixture-cert.pem", self.base / "fixture-key.pem"
        cert_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
        key_path.write_bytes(key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption(),
        ))
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert_path, key_path)
        return tls, cert_path

    def test_upgrade_uses_one_approved_tls_registry_for_inventory_and_freshness(self):
        from deploom_mcp.post_upgrade import audit_upgrade
        tls, cert_path = self.loopback_tls()
        with Registry(tls=tls) as mirror:
            before = self.fixture("yarn-classic", mirror.url)
            with patch.dict(os.environ, {"DEPLOOM_MCP_STATE_DIR": str(self.outputs),
                    "DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": mirror.url,
                    "NODE_EXTRA_CA_CERTS": str(cert_path), "NPM_CONFIG_USERCONFIG": str(self.base / "none")}):
                result = asyncio.run(audit_upgrade(str(self.project), mirror.url, "live", {"sample-dep": [1]},
                                                   allow_latest_in_approved_lines=True))
        self.assertTrue(result["ok"], result)
        self.assertEqual("FAIL", result["postUpgradeAssessment"]["status"])
        self.assertEqual(1, result["postUpgradeAssessment"]["freshness"]["shortfall"])
        self.assertEqual(["sample-dep"], result["followup"]["nextCall"]["arguments"]["mutable_packages"])
        self.assertIn("/sample-dep", mirror.requests)
        self.assert_preserved(before)

    def test_parent_trial_live_compares_two_independent_inventories(self):
        from deploom_mcp.parent_trial import verify_parent_upgrade
        tls, cert_path = self.loopback_tls()
        candidate = self.base / "candidate"
        candidate.mkdir()
        with Registry(tls=tls, package="child") as mirror:
            for folder, version in ((self.project, "1.0.0"), (candidate, "2.0.0")):
                (folder / "package.json").write_text(json.dumps({"dependencies": {"parent": version}}))
                (folder / "yarn.lock").write_text(
                    f'# yarn lockfile v1\nparent@{version}:\n  version "{version}"\n'
                    f'  resolved "{mirror.url}/parent-{version}.tgz"\n  dependencies:\n    child "{version}"\n'
                    f'child@{version}:\n  version "{version}"\n  resolved "{mirror.url}/child-{version}.tgz"\n')
            with patch.dict(os.environ, {"DEPLOOM_MCP_STATE_DIR": str(self.outputs),
                    "DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": mirror.url,
                    "NODE_EXTRA_CA_CERTS": str(cert_path), "NPM_CONFIG_USERCONFIG": str(self.base / "none")}):
                result = asyncio.run(verify_parent_upgrade(str(self.project), str(candidate), "parent",
                                                          "2.0.0", mirror.url, "live"))
        self.assertEqual("TARGET_FINDINGS_CLEARED", result["status"], result)
        self.assertEqual([["1.0.0"], ["2.0.0"]], [p["child"] for p in mirror.payloads])
        self.assertEqual("NOT_FOUND_IN_CANDIDATE", result["findings"][0]["status"])
        self.assertFalse(result["runtimeVerified"])
        self.assertFalse((candidate / "node_modules").exists())

    def test_live_upgrade_rejects_freshness_redirect(self):
        from deploom_mcp.post_upgrade import audit_upgrade
        tls, cert_path = self.loopback_tls()
        with Registry(tls=tls) as other, Registry(tls=tls, findings=False) as mirror:
            mirror.metadata_redirect = other.url
            before = self.fixture("yarn-classic", mirror.url)
            with patch.dict(os.environ, {"DEPLOOM_MCP_STATE_DIR": str(self.outputs),
                    "DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": mirror.url,
                    "NODE_EXTRA_CA_CERTS": str(cert_path), "NPM_CONFIG_USERCONFIG": str(self.base / "none")}):
                result = asyncio.run(audit_upgrade(str(self.project), mirror.url, "live"))
        self.assertEqual("UNKNOWN", result["status"])
        self.assertEqual("standalone-audit-egress-denied", result["error"]["code"])
        self.assertIn("/sample-dep", mirror.requests)
        self.assertEqual([], other.requests)
        self.assert_preserved(before)

    def test_live_upgrade_rejects_inventory_redirect(self):
        from deploom_mcp.post_upgrade import audit_upgrade
        tls, cert_path = self.loopback_tls()
        with Registry(tls=tls) as other, Registry(tls=tls, redirect=other.url) as mirror:
            before = self.fixture("yarn-classic", mirror.url)
            with patch.dict(os.environ, {"DEPLOOM_MCP_STATE_DIR": str(self.outputs),
                    "DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": mirror.url,
                    "NODE_EXTRA_CA_CERTS": str(cert_path), "NPM_CONFIG_USERCONFIG": str(self.base / "none")}):
                result = asyncio.run(audit_upgrade(str(self.project), mirror.url, "live"))
        self.assertEqual("UNKNOWN", result["status"])
        self.assertEqual("standalone-audit-egress-denied", result["error"]["code"])
        self.assertEqual([], other.requests)
        self.assert_preserved(before)

    def test_private_npm_finding_can_fetch_packument_from_approved_tls_mirror(self):
        tls, cert_path = self.loopback_tls()
        package = "@fixture/sample"
        with Registry(package=package, tls=tls) as mirror:
            before = self.scoped_fixture(mirror.url)
            with patch.dict(os.environ, {
                "DEPLOOM_MCP_PRIVATE_SCOPES": "Fixture",
                "DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": mirror.url,
                "NODE_EXTRA_CA_CERTS": str(cert_path),
            }):
                report = self.run_audit("npm", mirror.url)
        self.assertEqual("FINDINGS", report["security"]["verdict"], report)
        self.assertEqual("HOST_APPROVED_EXPLICIT", report["registry"]["auditSource"])
        self.assertEqual([{package: ["1.0.0"]}], mirror.payloads)
        self.assertEqual(["/-/npm/v1/security/advisories/bulk", "/" + package], list(map(unquote, mirror.requests)))
        self.assert_preserved(before)

    def test_standalone_scoped_npm_does_not_follow_audit_redirect(self):
        with Registry(findings=False) as other, Registry(redirect=other.url) as approved:
            before = self.scoped_fixture(approved.url)
            with patch.dict(os.environ, {"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": approved.url}):
                report = self.run_audit("npm", approved.url)
        self.assertEqual(["/-/npm/v1/security/advisories/bulk"], approved.requests)
        self.assertEqual([], other.requests)
        self.assertEqual("UNKNOWN", report["security"]["verdict"])
        self.assertEqual("standalone-audit-egress-denied", report["error"]["code"])
        self.assert_preserved(before)

    def test_scoped_lag_is_rejected_before_any_egress_for_each_manager(self):
        for manager in ("npm", "yarn-classic", "yarn-berry"):
            with self.subTest(manager=manager), Registry(findings=False) as approved:
                self.project = self.base / manager
                self.project.mkdir()
                before = self.scoped_fixture(approved.url, manager)
                with patch.dict(os.environ, {"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": approved.url}):
                    report = self.run_audit(manager, approved.url, include_lag=True)
                self.assertEqual([], approved.requests)
                self.assertEqual([], report["commands"])
                self.assertEqual("standalone-scoped-audit-lag-unsupported", report["error"]["code"])
                self.assertEqual("UNKNOWN", report["security"]["verdict"])
                self.assert_preserved(before)

    def test_same_origin_different_path_redirect_is_rejected(self):
        for manager in ("npm", "yarn-classic", "yarn-berry"):
            with self.subTest(manager=manager), Registry(findings=False) as approved:
                approved.redirect = approved.url + "/outside-approved-route"
                self.project = self.base / manager
                self.project.mkdir()
                before = self.scoped_fixture(approved.url, manager)
                with patch.dict(os.environ, {"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": approved.url}):
                    report = self.run_audit(manager, approved.url)
                self.assertEqual(["/-/npm/v1/security/advisories/bulk"], approved.requests)
                self.assertEqual("UNKNOWN", report["security"]["verdict"])
                self.assertEqual("standalone-audit-egress-denied", report["error"]["code"])
                self.assert_preserved(before)

    def test_standalone_scoped_yarn_sends_inventory_only_to_approved_endpoint(self):
        for manager in ("yarn-classic", "yarn-berry"):
            with self.subTest(manager=manager), Registry(findings=False) as approved, Registry(findings=False) as other:
                self.project = self.base / manager
                self.project.mkdir()
                before = self.scoped_fixture(other.url, manager)
                with patch.dict(os.environ, {"DEPLOOM_STANDALONE_AUDIT_EGRESS_REGISTRY": approved.url}):
                    report = self.run_audit(manager, approved.url)
                self.assertEqual([], other.requests)
                self.assertEqual(["/-/npm/v1/security/advisories/bulk"], approved.requests, report)
                self.assertEqual([{"@fixture/sample": ["1.0.0"]}], approved.payloads)
                self.assertEqual("NO_KNOWN_FINDINGS", report["security"]["verdict"], report)
                self.assertEqual("HOST_APPROVED_EXPLICIT", report["registry"]["auditSource"])
                self.assert_preserved(before)

    def test_http_success_with_omitted_held_advisory_is_unknown_when_coverage_required(self):
        for manager in ("npm", "yarn-classic", "yarn-berry"):
            with self.subTest(manager=manager), Registry(covered=True) as registry:
                self.project = self.base / manager
                self.project.mkdir()
                before = self.fixture(manager, registry.url)
                with patch.dict(os.environ, {"DEPLOOM_AUDIT_COVERAGE_REGISTRY": registry.url}):
                    finding = self.run_audit(manager, registry.url)
                    self.assertEqual("FINDINGS", finding["security"]["verdict"], finding)
                    self.assertEqual("HOST_GATEWAY_ATTESTED", finding["coverage"]["advisoryFeed"])
                    registry.covered, registry.findings = False, False
                    omitted = self.run_audit(manager, registry.url)
                    self.assertEqual(0, omitted["security"]["auditExitCode"], omitted)
                    self.assertEqual("INCOMPLETE", omitted["status"], omitted)
                    self.assertEqual("UNKNOWN", omitted["security"]["verdict"], omitted)
                    self.assertFalse(omitted["security"]["complete"], omitted)
                    self.assertIn("ADVISORY_FEED_COVERAGE_UNPROVEN", omitted["coverage"]["unresolvedEdges"])
                    registry.covered = True
                    clean = self.run_audit(manager, registry.url)
                    self.assertEqual("NO_KNOWN_FINDINGS", clean["security"]["verdict"], clean)
                    self.assertEqual("HOST_GATEWAY_ATTESTED", clean["coverage"]["advisoryFeed"])
                registry.covered = False
                legacy = self.run_audit(manager, registry.url)
                self.assertEqual("NO_KNOWN_FINDINGS", legacy["security"]["verdict"], legacy)
                self.assertEqual([{"sample-dep": ["1.0.0"]}] * 4, registry.payloads)
                self.assert_preserved(before)

    def test_npm_finding_real_command_and_read_only(self):
        with Registry() as registry:
            before = self.fixture("npm", registry.url)
            report = self.run_audit("npm", registry.url)
        self.assertTrue(report["ok"], report)
        self.assertEqual("COMPLETE", report["status"], report)
        self.assertEqual("FINDINGS", report["security"]["verdict"], report)
        self.assertGreater(report["security"]["counts"]["uniqueAdvisories"], 0)
        self.assertEqual(1, report["security"]["auditExitCode"])
        self.assertFalse(any(path.endswith(".tgz") for path in registry.requests))
        self.assert_preserved(before)

    def test_candidate_binding_audits_transitives_and_rejects_changed_inputs_before_network(self):
        def write(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data), encoding="utf-8")

        with Registry() as registry:
            root = {"name": "candidate", "version": "1.0.0", "private": True, "workspaces": ["packages/*"]}
            member = {"name": "candidate-member", "version": "1.0.0", "dependencies": {"sample-parent": "1.0.0"}}
            write(self.project / "package.json", root)
            write(self.project / "packages/app/package.json", member)
            lock = {"name": "candidate", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
                    "packages": {"": root, "packages/app": member,
                        "node_modules/candidate-member": {"resolved": "packages/app", "link": True},
                        "node_modules/sample-parent": {"version": "1.0.0", "dependencies": {"sample-dep": "1.0.0"}},
                        "node_modules/sample-dep": {"version": "1.0.0"}}}
            write(self.project / "package-lock.json", lock)
            files = {p.relative_to(self.project).as_posix(): sha256(p.read_bytes()).hexdigest()
                     for p in self.project.rglob("*.json")}
            binding = {"files": files, "lockSha256": files["package-lock.json"],
                       "registrySha256": sha256(registry.url.encode()).hexdigest(),
                       "resolverIdentitySha256": "a" * 64}

            def audit(candidate):
                return asyncio.run(audit_dependencies(
                    project_path=str(self.project), package_manager="npm", registry=registry.url,
                    output_dir=str(self.outputs), deadline_seconds=30, _candidate_binding=candidate,
                ))

            report = audit(binding)
            self.assertTrue(report["ok"], report)
            self.assertEqual("BOUND_SECURITY_AUDIT_COMPLETE", report["candidateAudit"]["status"])
            self.assertEqual("FINDINGS", report["security"]["verdict"])
            self.assertEqual("NOT_ASSESSED", report["candidateAudit"]["finalPolicy"])
            self.assertFalse(report["runtimeVerified"])
            self.assertTrue(any(payload.get("sample-parent") == ["1.0.0"] and payload.get("sample-dep") == ["1.0.0"]
                                for payload in registry.payloads), registry.payloads)
            self.assertEqual(files, {p.relative_to(self.project).as_posix(): sha256(p.read_bytes()).hexdigest()
                                     for p in self.project.rglob("*.json")})
            before_requests = len(registry.requests)
            mismatch = audit({**binding, "registrySha256": "b" * 64})
            self.assertEqual("candidate-audit-registry-mismatch", mismatch["error"]["code"])
            self.assertEqual("UNKNOWN", mismatch["candidateAudit"]["status"])
            lock["packages"]["node_modules/sample-dep"]["version"] = "2.0.0"
            write(self.project / "package-lock.json", lock)
            rejected = audit(binding)
            self.assertEqual("candidate-audit-input-mismatch", rejected["error"]["code"])
            self.assertEqual("UNKNOWN", rejected["candidateAudit"]["status"])
            self.assertEqual(before_requests, len(registry.requests))
            self.assertFalse((self.project / "node_modules").exists())
            self.assertEqual([], list(self.outputs.glob("audits/*/private-*")))

    def test_candidate_policy_reads_exact_versions_from_each_workspace(self):
        with Registry() as registry:
            root = {"name": "candidate", "version": "1.0.0", "private": True,
                    "workspaces": ["packages/*"], "dependencies": {"sample-dep": ">=1.0.0"}}
            member = {"name": "candidate-member", "version": "1.0.0", "dependencies": {"sample-dep": ">=1.0.0"}}
            lock = {"name": "candidate", "version": "1.0.0", "lockfileVersion": 3, "requires": True,
                    "packages": {"": root, "packages/app": member,
                        "node_modules/candidate-member": {"resolved": "packages/app", "link": True},
                        "node_modules/sample-dep": {"version": "1.0.0"},
                        "packages/app/node_modules/sample-dep": {"version": "2.0.0"}}}
            for name, value in (("package.json", root), ("package-lock.json", lock),
                                ("packages/app/package.json", member)):
                path = self.project / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(value), encoding="utf-8")
            files = {p.relative_to(self.project).as_posix(): sha256(p.read_bytes()).hexdigest()
                     for p in self.project.rglob("*.json")}
            binding = {"files": files, "lockSha256": files["package-lock.json"],
                       "registrySha256": sha256(registry.url.encode()).hexdigest(),
                       "resolverIdentitySha256": "c" * 64}

            def run(policy):
                return asyncio.run(audit_dependencies(
                    project_path=str(self.project), package_manager="npm", registry=registry.url,
                    output_dir=str(self.outputs), deadline_seconds=30, _candidate_binding={**binding, "policy": policy},
                ))

            yellow = run({"targetLevel": "yellow", "minLagOkPct": 50})
            self.assertTrue(yellow["ok"], yellow)
            self.assertEqual("PASS", yellow["candidateAudit"]["finalPolicy"])
            self.assertEqual("EXACT_OWNER_RESOLVED_CANDIDATE_LOCK", yellow["lag"]["basis"])
            self.assertEqual([(".", "1.0.0", "lagging"), ("packages/app", "2.0.0", "ok")],
                             [(row["owner"], row["version"], row["status"]) for row in yellow["lag"]["rows"]])
            self.assertEqual(2, yellow["lag"]["totalDeclarations"])
            self.assertEqual(1, yellow["candidateAudit"]["policyAssessment"]["knownBySeverity"]["H"])
            self.assertFalse(yellow["runtimeVerified"])
            green = run({"targetLevel": "green"})
            self.assertTrue(green["ok"], green)
            self.assertEqual("FAIL", green["candidateAudit"]["finalPolicy"])
            self.assertEqual(["H"], green["candidateAudit"]["policyAssessment"]["exceededSeverityCaps"])
            self.assertEqual(2, green["lag"]["requiredDeclarations"])

            import sys
            from deploom_mcp.distribution import resolve_core_dir
            from deploom_mcp.workspace_policy_delivery import load_delivery_policy

            plan = {"approvedLockSha256": binding["lockSha256"], "registrySha256": binding["registrySha256"],
                    "resolverIdentitySha256": binding["resolverIdentitySha256"],
                    "workspaceOwners": {"": {"manifestSha256": files["package.json"]},
                                        "packages/app": {"manifestSha256": files["packages/app/package.json"]}}}
            policy = self.base / "approved-policy.json"
            yellow_audit = yellow["artifacts"]
            green_audit = green["artifacts"]
            policy.write_text('{"targetLevel":"yellow","minLagOkPct":50}', encoding="utf-8")
            with patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]):
                evidence = load_delivery_policy(yellow_audit["report"], yellow_audit["sha256"], policy, plan)
                self.assertEqual((1, 2), (evidence["lagConfirmed"], evidence["lagDenominator"]))
                with self.assertRaisesRegex(ValueError, "WORKSPACE_DELIVERY_AUDIT_DIGEST_MISMATCH"):
                    load_delivery_policy(yellow_audit["report"], "0" * 64, policy, plan)
                with self.assertRaisesRegex(ValueError, "WORKSPACE_DELIVERY_AUDIT_BINDING_MISMATCH"):
                    load_delivery_policy(yellow_audit["report"], yellow_audit["sha256"], policy,
                                         {**plan, "resolverIdentitySha256": "d" * 64})
                policy.write_text('{"targetLevel":"green"}', encoding="utf-8")
                with self.assertRaisesRegex(ValueError, "WORKSPACE_DELIVERY_AUDIT_BINDING_MISMATCH"):
                    load_delivery_policy(yellow_audit["report"], yellow_audit["sha256"], policy, plan)
                with self.assertRaisesRegex(ValueError, "WORKSPACE_DELIVERY_POLICY_NOT_MET"):
                    load_delivery_policy(green_audit["report"], green_audit["sha256"], policy, plan)
            self.assertEqual(files, {p.relative_to(self.project).as_posix(): sha256(p.read_bytes()).hexdigest()
                                     for p in self.project.rglob("*.json")})

    def test_classic_uses_exact_inventory_no_install_or_reresolution(self):
        with Registry() as registry:
            before = self.fixture("yarn-classic", registry.url)
            report = self.run_audit("yarn-classic", registry.url)
        self.assertTrue(report["ok"], report)
        self.assertEqual("COMPLETE", report["status"], report)
        self.assertEqual("FINDINGS", report["security"]["verdict"], report)
        self.assertEqual("YARN_LOCK_EXACT_PACKAGE_VERSION_INVENTORY", report["coverage"]["basis"])
        self.assertTrue(any(payload.get("sample-dep") == ["1.0.0"] for payload in registry.payloads), registry.payloads)
        self.assertFalse(any(path.endswith(".tgz") for path in registry.requests))
        for command in report["commands"]:
            self.assertNotIn("install", command["argv"])
        self.assert_preserved(before)

    def test_berry_native_complete_transitive_audit(self):
        with Registry() as registry:
            before = self.fixture("yarn-berry", registry.url)
            report = self.run_audit("yarn-berry", registry.url)
        self.assertTrue(report["ok"], report)
        self.assertEqual("COMPLETE", report["status"], report)
        self.assertEqual("FINDINGS", report["security"]["verdict"], report)
        args = next(c["argv"] for c in report["commands"] if c["argv"][:3] == ["yarn", "npm", "audit"])
        self.assertIn("--recursive", args)
        self.assertIn("--all", args)
        self.assert_preserved(before)

    def test_npm_clean_positive_control(self):
        with Registry(findings=False) as registry:
            before = self.fixture("npm", registry.url)
            report = self.run_audit("npm", registry.url)
        self.assertTrue(report["ok"], report)
        self.assertEqual("NO_KNOWN_FINDINGS", report["security"]["verdict"], report)
        self.assertFalse(report["runtimeVerified"])
        self.assert_preserved(before)

    def test_berry_clean_positive_control(self):
        with Registry(findings=False) as registry:
            before = self.fixture("yarn-berry", registry.url)
            report = self.run_audit("yarn-berry", registry.url)
        self.assertTrue(report["ok"], report)
        self.assertEqual("NO_KNOWN_FINDINGS", report["security"]["verdict"], report)
        self.assert_preserved(before)

    def test_berry_registry_error_never_becomes_clean(self):
        with Registry(fail=True) as registry:
            before = self.fixture("yarn-berry", registry.url)
            report = self.run_audit("yarn-berry", registry.url)
        self.assertFalse(report["ok"], report)
        self.assertEqual("UNKNOWN", report["security"]["verdict"], report)
        self.assertIsNone(report["security"]["counts"], report)
        self.assert_preserved(before)


    def test_native_audit_proxy_option_and_report_precedence(self):
        with Registry(findings=False) as registry:
            before = self.fixture("npm", registry.url)
            with patch.dict(os.environ, {"DEPLOOM_MCP_USE_SYSTEM_PROXY": "true"}):
                denied = asyncio.run(audit_dependencies(
                    project_path=str(self.project), package_manager="npm",
                    registry=registry.url, output_dir=str(self.outputs),
                    deadline_seconds=60, use_system_proxy=False,
                ))
            self.assertTrue(denied["ok"], denied)
            self.assertFalse(denied["network"]["useSystemProxy"])
            self.assertEqual("tool", denied["network"]["source"])
            allowed = asyncio.run(audit_dependencies(
                project_path=str(self.project), package_manager="npm",
                registry=registry.url, output_dir=str(self.outputs),
                deadline_seconds=60, use_system_proxy=True,
            ))
            self.assertTrue(allowed["ok"], allowed)
            self.assertTrue(allowed["network"]["useSystemProxy"])
            self.assert_preserved(before)

    def test_registry_error_never_becomes_clean(self):
        with Registry(fail=True) as registry:
            before = self.fixture("npm", registry.url)
            report = self.run_audit("npm", registry.url)
        self.assertFalse(report["ok"], report)
        self.assertEqual("UNKNOWN", report["security"]["verdict"], report)
        self.assertIsNone(report["security"]["counts"])
        self.assert_preserved(before)


if __name__ == "__main__":
    unittest.main()
