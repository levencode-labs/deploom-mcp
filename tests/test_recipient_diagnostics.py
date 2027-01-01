"""Never turn absent knowledge, an unverified profile or a Git selector into a positive."""
import copy
import json
import unittest
from unittest.mock import patch

from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp import shared_knowledge_evidence as detail
import test_knowledge_predicates as signed
from test_knowledge_recipients import PROFILES, recipient
from test_shared_knowledge_batch import query


class RecipientDiagnostics(unittest.TestCase):
    def setUp(self):
        self.fx = signed.SignedTypedKnowledgeTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.project = self.fx.project
        self.cache = self.fx.fx.root

    def lookup(self, transition):
        result = batch.lookup_batch(self.cache, [transition], project_path=str(self.project))
        self.assertTrue(result["ok"])
        row = result["results"][0]
        evidence = detail.lookup_evidence(self.cache, **row["evidenceRequest"], project_path=str(self.project))
        self.assertEqual(row.get("diagnostic"), evidence.get("diagnostic"))
        self.assertEqual(result["projectObservation"], evidence["projectObservation"])
        return row

    def test_five_profiles_compare_owning_range_and_lock_without_installing(self):
        self.fx.publish()
        with patch("socket.getaddrinfo", side_effect=AssertionError("Offline")), \
             patch("subprocess.Popen", side_effect=AssertionError("No scripts")):
            for mode, (manager, _) in PROFILES.items():
                with self.subTest(mode=mode):
                    recipient(self.project, mode)
                    row = self.lookup(query("react", "18.3.1", "18.3.2", manager))
                    self.assertFalse(row["knowledge"])
                    gap = row["diagnostic"]
                    self.assertEqual("UNKNOWN", gap["status"])
                    self.assertEqual("PACKAGE_NOT_COVERED", gap["reason"])
                    self.assertEqual("18.3.1", gap["observedVersion"])
                    self.assertFalse(gap["targetInDeclaredRange"])
                    self.assertIn("dependencies.react", gap["nextProjectCheck"])
                    self.assertIn("18.3.2", gap["nextProjectCheck"])
                    self.assertIn(manager, gap["nextProjectCheck"])

    def test_missed_profile_is_a_lead_only_and_a_neighbor_never_inherits_the_exact_result(self):
        self.fx.publish()
        recipient(self.project, "yarn-classic")
        row = self.lookup(query(manager="yarn"))
        self.assertEqual([], row["knowledge"])
        self.assertEqual("UNKNOWN", row["diagnostic"]["status"])
        self.assertEqual("MANAGER_PROFILE_NOT_VERIFIED", row["diagnostic"]["reason"])
        self.assertEqual(["npm"], row["diagnostic"]["investigationOnly"]["managers"])
        recipient(self.project, "npm")
        neighboring = self.lookup(query(to_version="18.3.2"))
        self.assertEqual("TRANSITION_NOT_VERIFIED", neighboring["diagnostic"]["reason"])
        self.assertEqual("UNKNOWN", neighboring["knowledge"][0]["applicability"]["status"])
        mismatch = self.lookup(query(from_version="18.1.0"))
        self.assertEqual("LOCKED_SOURCE_MISMATCH", mismatch["diagnostic"]["reason"])
        self.assertEqual("NOT_APPLICABLE", mismatch["diagnostic"]["status"])
        self.assertEqual("NOT_APPLICABLE", mismatch["knowledge"][0]["applicability"]["status"])

    def test_batch_and_transport_compaction_keep_the_target_and_profile_check(self):
        self.fx.publish()
        def fits(value):
            return batch._wire_size(value) <= batch.MAX_BATCH_BYTES

        for linker in ("node-modules", "pnp"):
            with self.subTest(linker=linker):
                recipient(self.project, f"yarn-berry-{linker}")
                response = batch.lookup_batch(self.cache, [query(manager="yarn")], project_path=str(self.project))
                row = response["results"][0]
                self.assertIn("yarn install --immutable", row["diagnostic"]["nextProjectCheck"])
                row["diagnostic"]["nextProjectCheck"] += " " * batch.MAX_BATCH_BYTES
                bounded = batch._bounded(copy.deepcopy(response))
                transported = batch.compact_tool_payload(response, fits)
                for compacted in (bounded, transported):
                    self.assertTrue(compacted["ok"])
                    self.assertTrue(fits(compacted))
                    check = compacted["results"][0]["diagnostic"]["nextProjectCheck"]
                    self.assertIn("react-dom@18.3.1", check)
                    self.assertIn("package.json dependencies", check)
                    self.assertIn(linker, check.lower())
                    self.assertIn("yarn install --immutable", check)

    def test_exact_unscoped_yarn_install_uses_no_inferred_linker(self):
        self.fx.record["packageManagers"] = ["yarn"]
        self.fx.publish()
        recipient(self.project, "yarn-berry-pnp")
        app = self.lookup(query(manager="yarn"))["knowledge"][0]["applicability"]
        self.assertEqual("UNKNOWN", app["status"])
        self.assertIn("SIGNED_YARN_INSTALL_PROFILE_UNOBSERVED", {x.get("reason") for x in app["unknownConditions"]})

    def test_git_and_resolution_values_never_escape_or_claim_exact_registry_coverage(self):
        self.fx.publish()
        for key in ("resolutions", "overrides", "dependencies"):
            with self.subTest(key=key):
                recipient(self.project, "npm")
                path = self.project / "package.json"
                manifest = json.loads(path.read_bytes())
                manifest.setdefault(key, {})["react-dom"] = "git+https://example.invalid/opaque-canary.git#v1"
                path.write_text(json.dumps(manifest))
                row = self.lookup(query())
                self.assertEqual("UNKNOWN", row["knowledge"][0]["applicability"]["status"])
                self.assertNotIn("opaque-canary", json.dumps(row))
                row = self.lookup(query(to_version="18.3.2"))
                self.assertIn(row["diagnostic"]["sourceReason"],
                              {"RESOLUTION_OVERRIDE", "NON_REGISTRY_OR_UNSUPPORTED_SPEC"})
                self.assertNotIn("opaque-canary", json.dumps(row))

    def test_lookup_requires_verified_edition_and_handles_ambiguous_linker(self):
        self.assertNotIn("diagnostic", batch.lookup_batch(None, [query()])["results"][0])
        self.fx.record["packageManagers"] = ["yarn"]
        self.fx.record["applicability"]["predicates"] = [
            signed.predicate("PACKAGE_MANAGER", names=["yarn"], modes=["yarn-berry-pnp"])]
        self.fx.publish()
        recipient(self.project, "yarn-berry-pnp")
        (self.project / ".yarnrc.yml").write_text("nodeLinker: pnp\nnodeLinker: node-modules\n")
        app = self.lookup(query(manager="yarn"))["knowledge"][0]["applicability"]
        self.assertEqual("UNKNOWN", app["status"])

    def test_large_workspace_importer_is_only_a_diagnostic_for_an_unsigned_transition(self):
        self.fx.record["packageManagers"] = ["pnpm"]
        self.fx.record["applicability"]["predicates"] = [
            signed.predicate("PACKAGE_MANAGER", names=["pnpm"], modes=["pnpm"])]
        self.fx.publish()
        recipient(self.project, "pnpm")
        (self.project / "package.json").write_text('{"packageManager":"pnpm@10.14.0"}')
        (self.project / "pnpm-workspace.yaml").write_text("packages: ['packages/*']\n")
        payload = """lockfileVersion: '9.0'
catalogs:
  default:
    react-dom:
      specifier: ^18.2.0
      version: 18.2.0
importers:
  .: {}
  packages/a:
    dependencies:
      react-dom:
        specifier: 'catalog:'
        version: 18.2.0(react@18.2.0)
packages:
"""
        lock = self.project / "pnpm-lock.yaml"
        lock.write_text(payload + "# " + "x" * 100000)
        with patch("subprocess.Popen", side_effect=AssertionError("No manager")):
            row = self.lookup(query(manager="pnpm", to_version="19.0.0"))
            self.assertEqual("PNPM_CATALOG", row["diagnostic"]["selectorBasis"])
            self.assertEqual("dependencies", row["diagnostic"]["declarationSection"])
            self.assertEqual("LOCK_IMPORTER", row["diagnostic"]["declarationBasis"])
            self.assertIn("package.json dependencies.react-dom", row["diagnostic"]["nextProjectCheck"])
            self.assertIn("pnpm-workspace.yaml", row["diagnostic"]["nextProjectCheck"])
            profile = batch.lookup_batch(self.cache, [query(manager="pnpm")], project_path=str(self.project))["projectObservation"]
            self.assertEqual(("OBSERVED", "pnpm", "UNAVAILABLE"),
                             (profile["status"], profile["managerMode"], profile["typedContextStatus"]))
            self.assertEqual("18.2.0", row["diagnostic"]["observedVersion"])
            self.assertFalse(row["diagnostic"]["targetInDeclaredRange"])
            self.assertEqual("UNKNOWN", row["diagnostic"]["status"])
            self.assertNotIn("packages/a", json.dumps(row))
            exact = self.lookup(query(manager="pnpm"))
            self.assertEqual("UNKNOWN", exact["knowledge"][0]["applicability"]["status"])
        for invalid in (payload.replace("packages/a", "../outside"), payload.replace("packages/a", "."),
                        payload.replace("packages/a:", "packages/a: &x").replace("packages:\n", "  other: *x\npackages:\n"),
                        payload.replace("18.2.0(react@18.2.0)", "git+https://example.invalid/opaque-secret")):
            with self.subTest(invalid=invalid):
                lock.write_text(invalid)
                row = self.lookup(query(manager="pnpm", to_version="19.0.0"))
                self.assertNotIn("selectorBasis", row["diagnostic"])
                self.assertNotIn("opaque-secret", json.dumps(row))
        lock.write_text(payload)
        (self.project / "yarn.lock").write_text("# yarn lockfile v1")
        self.assertNotIn("selectorBasis", self.lookup(query(manager="pnpm", to_version="19.0.0"))["diagnostic"])

    def test_two_pnpm_documents_and_stale_lock_cannot_supply_an_install_claim(self):
        self.fx.publish()
        recipient(self.project, "pnpm")
        lock = self.project / "pnpm-lock.yaml"
        lock.write_text("""---
lockfileVersion: '9.0'
importers:
  .:
    packageManagerDependencies: {}
---
lockfileVersion: '9.0'
importers:
  .:
    dependencies:
      react:
        specifier: 18.3.1
        version: 18.3.1
packages: {}
""")
        lookup = query("react", "18.3.1", "19.0.0", "pnpm")
        self.assertEqual("PNPM_IMPORTER", self.lookup(lookup)["diagnostic"]["selectorBasis"])
        from deploom_mcp import knowledge_lock_diagnostics as hints
        read = hints._read_bytes
        reads = 0

        def mutate(path, *args, **kwargs):
            nonlocal reads
            if path == lock:
                reads += 1
                if reads == 2:
                    lock.write_text(lock.read_text().replace("18.3.1", "18.3.2"))
            return read(path, *args, **kwargs)

        with patch.object(hints, "_read_bytes", side_effect=mutate):
            self.assertEqual({}, hints.lock_hints(str(self.project), {"react"}))
        self.assertEqual(2, reads)

    def test_berry_workspace_issuer_is_a_lead_without_traversing_child_manifests(self):
        self.fx.publish()
        recipient(self.project, "yarn-berry-pnp")
        (self.project / "package.json").write_text('{"packageManager":"yarn@4.12.0","workspaces":["packages/*"]}')
        path = self.project / "yarn.lock"
        path.write_text(path.read_text() + """
"consumer@workspace:packages/consumer":
  resolution: "consumer@workspace:packages/consumer"
  dependencies:
    react: "npm:18.3.1"
""")
        row = self.lookup(query("react", "18.3.1", "19.0.0", "yarn"))
        self.assertEqual("YARN_DESCRIPTOR", row["diagnostic"]["selectorBasis"])
        self.assertEqual(1, row["diagnostic"]["matchingOwnerCount"])
        self.assertFalse(row["diagnostic"]["targetInDeclaredRange"])
        self.assertNotIn("packages/consumer", json.dumps(row))

    def test_nested_npm_copy_never_promotes_a_root_fact_to_signed_applicability(self):
        from deploom_mcp.knowledge_lock_diagnostics import lock_hints
        self.fx.publish()
        recipient(self.project, "npm")
        lock = self.project / "package-lock.json"
        data = json.loads(lock.read_bytes())
        data["packages"]["node_modules/tool/node_modules/react-dom"] = {"version": "17.0.2"}
        lock.write_text(json.dumps(data))
        row = self.lookup(query())
        self.assertEqual("UNKNOWN", row["knowledge"][0]["applicability"]["status"])
        gap = row["diagnostic"]
        self.assertEqual("UNKNOWN", gap["status"])
        self.assertEqual("NPM_ROOT_SLOT", gap["selectorBasis"])
        self.assertEqual("18.2.0", gap["observedVersion"])
        self.assertFalse(gap["targetInDeclaredRange"])
        self.assertIn("root package.json dependencies.react-dom", gap["nextProjectCheck"])
        self.assertNotIn("observedVersion", self.lookup(query(from_version="17.0.2"))["diagnostic"])
        self.assertEqual({}, lock_hints(str(self.project), {"react-dom"}, npm_context="stale"))
        data["packages"]["node_modules/react-dom"]["link"] = True
        lock.write_text(json.dumps(data))
        self.assertNotIn("observedVersion", self.lookup(query())["diagnostic"])

    def test_dev_install_cannot_prove_or_override_a_peer_contract(self):
        self.fx.publish()
        for profile in PROFILES:
            with self.subTest(profile=profile):
                recipient(self.project, profile)
                manifest = self.project / "package.json"
                root = json.loads(manifest.read_bytes())
                source = root["dependencies"].pop("react-dom")
                root["devDependencies"] = {"react-dom": source}
                root["peerDependencies"] = {"react-dom": "^18.0.0"}
                manifest.write_text(json.dumps(root))
                if profile == "npm":
                    lock = self.project / "package-lock.json"
                    data = json.loads(lock.read_bytes())
                    data["packages"][""] = root
                    lock.write_text(json.dumps(data))
                if profile == "pnpm":
                    lock = self.project / "pnpm-lock.yaml"
                    data = json.loads(lock.read_bytes())
                    importer = data["importers"]["."]
                    importer["devDependencies"] = {"react-dom": importer["dependencies"].pop("react-dom")}
                    lock.write_text(json.dumps(data))
                manager = PROFILES[profile][0]
                gap = self.lookup(query(manager=manager))["diagnostic"]
                self.assertEqual("devDependencies", gap["declarationSection"])
                self.assertEqual("18.2.0", gap["observedVersion"])
                self.assertFalse(gap["targetInDeclaredRange"])
                self.assertNotIn("observedVersion", self.lookup(query(manager=manager, to_version="19.0.0"))["diagnostic"])
                root["resolutions"] = {"react-dom": "18.2.0"}
                manifest.write_text(json.dumps(root))
                self.assertNotIn("observedVersion", self.lookup(query(manager=manager))["diagnostic"])

    def test_root_pnpm_range_is_independent_of_a_member_with_the_same_version(self):
        self.fx.publish()
        recipient(self.project, "pnpm")
        lock = self.project / "pnpm-lock.yaml"
        data = json.loads(lock.read_bytes())
        data["importers"]["packages/示例 space"] = {
            "devDependencies": {"react-dom": {"specifier": "^18.0.0", "version": "18.2.0"}}}
        lock.write_text(json.dumps(data))
        row = self.lookup(query(manager="pnpm"))
        gap = row["diagnostic"]
        self.assertEqual("ROOT_MANIFEST", gap["declarationBasis"])
        self.assertEqual("dependencies", gap["declarationSection"])
        self.assertFalse(gap["targetInDeclaredRange"])
        self.assertNotIn("space", gap["nextProjectCheck"])
        data["importers"]["../escape"] = {}
        lock.write_text(json.dumps(data))
        self.assertNotIn("selectorBasis", self.lookup(query(manager="pnpm"))["diagnostic"])

    def test_berry_archive_binding_is_exact_and_advisory_only(self):
        from urllib.parse import quote
        self.fx.publish()
        recipient(self.project, "yarn-berry-pnp")
        lock = self.project / "yarn.lock"
        text = lock.read_text()
        archive = "https://registry.npmjs.org/react-dom/-/react-dom-18.2.0.tgz"
        locator = 'resolution: "react-dom@npm:18.2.0'
        for url in (archive, archive + "?opaque-canary", archive.replace("18.2.0", "18.1.0"),
                    archive.replace("registry.npmjs.org", "example.invalid")):
            with self.subTest(url=url):
                lock.write_text(text.replace(locator, locator + "::__archiveUrl=" + quote(url, safe="")))
                gap = self.lookup(query(manager="yarn"))["diagnostic"]
                self.assertEqual(url == archive, "observedVersion" in gap)
                self.assertNotIn("opaque-canary", json.dumps(gap))
                self.assertEqual("UNKNOWN", gap["status"])
