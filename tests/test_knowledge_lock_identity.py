"""Independent review regressions, separate from the frozen 137-case matrix."""
import json
import unittest

from deploom_mcp import shared_knowledge_batch as batch
import test_knowledge_predicates as signed
from test_knowledge_recipients import PROFILES, recipient
from test_shared_knowledge_batch import query


class LockIdentityReview(unittest.TestCase):
    def setUp(self):
        self.fixture = signed.SignedTypedKnowledgeTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.project = self.fixture.project
        self.manifest = self.project / "package.json"

    def publish(self, mode):
        record = self.fixture.record
        self.manager = PROFILES[mode][0]
        record["packageManagers"] = [self.manager]
        record["conditions"] = ["Manager", "Observed peer"]
        record["applicability"]["predicates"] = [
            signed.predicate("PACKAGE_MANAGER", names=[self.manager], modes=[mode]),
            {**signed.predicate("PEER_VERSION", package="react", range="18.3.1", state="ANY"),
             "id": "react-peer", "conditionIndex": 1}]
        self.fixture.publish([record])
        recipient(self.project, mode)
        self.check("APPLICABLE")

    def check(self, expected="UNKNOWN"):
        result = batch.lookup_batch(self.fixture.fx.root, [query(manager=self.manager)],
                                    project_path=str(self.project), _observed_syntax=signed.syntax())
        self.assertEqual(4, result["snapshotSchema"])
        self.assertNotIn("opaque-canary", json.dumps(result))
        self.assertEqual(expected, result["results"][0]["knowledge"][0]["applicability"]["status"])

    def test_npm_declared_owners_and_slots_are_mandatory(self):
        self.publish("npm")
        lock = self.project / "package-lock.json"
        root_data, lock_data = self.manifest.read_bytes(), lock.read_bytes()
        for package in ("react", "react-dom"):
            for scenario in ("changed-manifest", "removed-manifest", "changed-lock", "unknown-owner",
                             "unsafe-owner", "git-slot", "wrong-archive", "linked-slot", "bad-version"):
                with self.subTest(package=package, scenario=scenario):
                    root, data = json.loads(root_data), json.loads(lock_data)
                    slots = data["packages"]
                    entry = slots["node_modules/" + package]
                    if scenario == "changed-manifest":
                        root["dependencies"][package] = "19.0.0"
                    if scenario == "removed-manifest":
                        del root["dependencies"][package]
                    if scenario == "changed-lock":
                        slots[""]["dependencies"][package] = "19.3.0"
                    if scenario in ("unknown-owner", "unsafe-owner"):
                        del root["dependencies"][package]
                        value = slots[""]["dependencies"].pop(package)
                        name = ("../" if scenario == "unsafe-owner" else "") + "opaque-canary"
                        slots[name] = {"dependencies": {package: value}}
                    if scenario == "git-slot":
                        entry["resolved"] = "git+https://example.invalid/opaque-canary.git#abcd"
                    if scenario == "wrong-archive":
                        entry["resolved"] = "https://example.invalid/opaque-canary/-/another-1.0.0.tgz"
                    if scenario == "linked-slot":
                        entry["link"] = True
                    if scenario == "bad-version":
                        entry["version"] = "opaque-canary"
                    self.manifest.write_text(json.dumps(root))
                    lock.write_text(json.dumps(data))
                    self.check()
        for version in (1, 0, 99):
            with self.subTest(version=version):
                self.manifest.write_bytes(root_data)
                lock.write_text(json.dumps(dict(json.loads(lock_data), lockfileVersion=version)))
                self.check()

    def test_pnpm_registry_and_peer_binding(self):
        self.publish("pnpm")
        lock = self.project / "pnpm-lock.yaml"
        base, saved = self.manifest.read_bytes(), lock.read_bytes()
        for change in ("overrides", "lock-overrides", "null", "git", "peer-provider", "peer-snapshot"):
            with self.subTest(change=change):
                data, root = json.loads(saved), json.loads(base)
                if change == "overrides":
                    root["pnpm"] = {"overrides": {"react": "19.0.0"}}
                if change == "lock-overrides":
                    data["overrides"] = {"react": "19.0.0"}
                if change == "null":
                    data["packages"]["react@18.3.1"] = None
                if change == "git":
                    data["packages"]["react@18.3.1"] = {"resolution": {"type": "git", "repo": "opaque-canary"}}
                if change == "peer-provider":
                    ref = "18.2.0(react@19.0.0)"
                    data["importers"]["."]["dependencies"]["react-dom"]["version"] = ref
                    data["snapshots"]["react-dom@" + ref] = {}
                if change == "peer-snapshot":
                    data["snapshots"]["react-dom@18.2.0"] = {"dependencies": {"react": "19.0.0"}}
                self.manifest.write_text(json.dumps(root))
                lock.write_text(json.dumps(data))
                self.check()

    def test_yarn_classic_archive_and_ranged_resolution(self):
        self.publish("yarn-classic")
        lock = self.project / "yarn.lock"
        lock.write_text(lock.read_text().replace("# yarn lockfile v1", ""))
        self.check()
        recipient(self.project, "yarn-classic")
        lock.write_text(lock.read_text().replace("react/-/react-", "another/-/another-"))
        self.check()
        recipient(self.project, "yarn-classic")
        self.manifest.write_text(json.dumps(dict(json.loads(self.manifest.read_bytes()),
                                                 resolutions={"**/react@18.3.1": "19.0.0"})))
        self.check()

    def test_conflicting_manager_declarations_and_lockfiles(self):
        for mode in PROFILES:
            (self.fixture.fx.root / batch.typed.DB).unlink(missing_ok=True)
            self.publish(mode)
            for manager in ("bun@1.2.0", "unknown"):
                with self.subTest(mode=mode, manager=manager):
                    root = json.loads(self.manifest.read_bytes())
                    self.manifest.write_text(json.dumps(dict(root, packageManager=manager)))
                    self.check()
            for conflict in ("bun.lock", "deno.lock"):
                with self.subTest(mode=mode, conflict=conflict):
                    recipient(self.project, mode)
                    (self.project / conflict).write_text("{}")
                    self.check()

    def test_berry_metadata_and_ranged_resolution(self):
        self.publish("yarn-berry-pnp")
        lock = self.project / "yarn.lock"
        lock.write_text(lock.read_text().replace("version: 8", "version: opaque-canary"))
        self.check()
        recipient(self.project, "yarn-berry-pnp")
        self.manifest.write_text(json.dumps(dict(json.loads(self.manifest.read_bytes()),
                                                 resolutions={"**/react@18.3.1": "19.0.0"})))
        self.check()

    def test_workspace_selector_can_disprove_but_not_confirm_the_requested_manager(self):
        self.publish("npm")
        recipient(self.project, "pnpm")
        (self.project / "pnpm-workspace.yaml").write_text("packages: ['packages/*']\n")
        response = batch.lookup_batch(self.fixture.fx.root, [query(), query(to_version="18.3.2")],
                                      project_path=str(self.project))
        self.assertEqual("LOCAL_LOCK_SELECTOR_ONLY", response["projectObservation"]["managerBasis"])
        for row in response["results"]:
            self.assertEqual("QUERY_MANAGER_MISMATCH", row["diagnostic"]["reason"])
            self.assertIn("pnpm", row["diagnostic"]["nextProjectCheck"])
            self.assertEqual("NOT_APPLICABLE", row["knowledge"][0]["applicability"]["status"])

    def test_exact_card_preserves_independent_range_diagnostic_in_summaries(self):
        from deploom_mcp.shared_knowledge_evidence import lookup_evidence
        cases = (
            ("UNKNOWN", "APPLICABILITY_UNCONFIRMED", signed.predicate("BROWSER", engines=["firefox"])),
            ("NOT_APPLICABLE", "APPLICABILITY_CONTRADICTED", signed.predicate("WORKSPACE", mode="WORKSPACE")),
            ("APPLICABLE", "LOCAL_DECLARATION_CHECK", signed.predicate("WORKSPACE", mode="STANDALONE")),
        )
        recipient(self.project, "npm")
        for state, reason, rule in cases:
            with self.subTest(state=state):
                (self.fixture.fx.root / batch.typed.DB).unlink(missing_ok=True)
                self.fixture.record["applicability"]["predicates"] = [rule]
                self.fixture.publish()
                response = batch.lookup_batch(self.fixture.fx.root, [query()], project_path=str(self.project))
                row = response["results"][0]
                self.assertEqual(state, row["knowledge"][0]["applicability"]["status"])
                gap = row["diagnostic"]
                self.assertEqual(("UNKNOWN", reason), (gap["status"], gap["reason"]))
                self.assertEqual("18.2.0", gap["observedVersion"])
                self.assertFalse(gap["targetInDeclaredRange"])
                self.assertIn("package.json dependencies.react-dom", gap["nextProjectCheck"])
                detail = lookup_evidence(self.fixture.fx.root, **row["evidenceRequest"], project_path=str(self.project))
                self.assertEqual(gap, detail["diagnostic"])
                summary = batch.compact_tool_payload(response, lambda result: result.get("detailLevel") == "summary")
                self.assertEqual(gap, summary["results"][0]["diagnostic"])
