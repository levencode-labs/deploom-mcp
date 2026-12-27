"""Read-only React peer review, using the public MCP planning path."""
import asyncio
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp import workspace_peer_review as peer
from deploom_mcp.workspace_edits import plan_workspace_edits

NPM = "https://registry.npmjs.org"


class PeerReviewTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve(strict=True)
        env = patch.dict(os.environ, {"DEPLOOM_WORKSPACE_NPM_REGISTRY": NPM})
        env.start()
        self.addCleanup(env.stop)
        self.manifest = {"name": "sample", "dependencies": {"react": "^18.3.1", "react-dom": "18.3.1"}}
        self.slots = {"": self.manifest}
        for i, n in enumerate(("react", "react-dom")):
            self.slots["node_modules/" + n] = {
                "version": "18.3.1", "resolved": f"{NPM}/{n}/-/{n}-18.3.1.tgz",
                "integrity": peer._RELEASES["18.3.1"][i],
            }
        self.dom = self.slots["node_modules/react-dom"]
        self.dom["peerDependencies"] = {"react": "^18.3.1"}
        self.request = {
            "schemaVersion": 3, "responseMode": "EDITS", "editsStrategy": "NATIVE_INTENT",
            "goalKind": "TARGETED_UPGRADE", "registry": NPM, "environment": {"node": "24.18.0"},
            "scope": [{"selector": {"owner": ".", "section": "dependencies", "name": "react"},
                       "approvedLines": [19], "exactTarget": "19.0.0"}],
            "peerReview": {"blockedVersions": {}},
        }

    def run_review(self):
        files = {"package.json": self.manifest, "package-lock.json": {"lockfileVersion": 3, "packages": self.slots}}
        for name, value in files.items():
            (self.root / name).write_text(json.dumps(value))
        with patch("deploom_mcp.workspace_edits._save_patch") as save:
            result = asyncio.run(plan_workspace_edits(str(self.root), self.request))
        save.assert_not_called()
        self.assertFalse(result["ok"])
        self.assertNotIn("action", result)
        self.assertNotIn("patch", result)
        for name, value in files.items():
            self.assertEqual(json.loads((self.root / name).read_bytes()), value)
        return result

    def test_exact_choices_and_legacy_error(self):
        self.slots["node_modules/@types/react"] = {"version": "18.3.11"}
        out = self.run_review()
        self.assertFalse(out["executionReady"] or out["applyAuthorized"])
        self.assertEqual(out["security"], "NOT_EVALUATED")
        self.assertEqual(out["error"]["code"], "HELD_LOCK_PROVIDER_CHANGED")
        yes, no = out["peerReview"]["options"]
        self.assertEqual(yes["additionalSelector"]["name"], "react-dom")
        self.assertTrue(yes["keepsGoal"])
        self.assertEqual(yes["versions"], {"react": "19.0.0", "react-dom": "19.0.0"})
        self.assertFalse(no["keepsGoal"])
        self.assertEqual(no["versions"], {"react": "18.3.1", "react-dom": "18.3.1"})
        del self.request["peerReview"]
        self.assertEqual(self.run_review()["error"], out["error"])

    def test_renderer_and_both_hard_exclusions(self):
        self.request["scope"][0]["selector"]["name"] = "react-dom"
        review = self.run_review()["peerReview"]
        self.assertEqual(review["peerRange"], "^19.0.0")
        self.assertEqual(review["options"][0]["additionalSelector"]["name"], "react")
        rules = self.request["peerReview"]["blockedVersions"]
        rules["react"] = ["19.0.0"]
        self.assertEqual(self.run_review()["peerReview"]["options"], [review["options"][1]])
        rules["react-dom"] = ["18.3.1"]
        self.assertEqual(self.run_review()["peerReview"]["options"], [])

    def test_partial_or_mismatched_metadata(self):
        for field, value in (("peerDependencies", {"react": "*"}), ("integrity", peer._RELEASES["19.0.0"][1]),
                             ("optional", True), ("dependencies", {"react": "*"})):
            with self.subTest(field=field), patch.dict(self.dom, {field: value}):
                self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")
        self.slots["node_modules/lib/node_modules/react"] = {"version": "18.2.0"}
        self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")

    def test_additional_consumers_and_unknown_release(self):
        self.slots["node_modules/a"] = {"peerDependencies": {"react-dom": "*"}}
        self.assertEqual(self.run_review()["peerReview"]["options"], [])
        del self.slots["node_modules/a"]
        self.request["scope"][0]["exactTarget"] = "19.0.42"
        self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")

    def test_engine_and_timeout_are_not_success(self):
        with patch.object(peer, "_BUDGET_MS", 0):
            self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")
        self.manifest["engines"] = {"node": "<22"}
        self.assertEqual(self.run_review()["peerReview"]["reason"], "ROOT_ENGINE_MISMATCH")
        self.request["environment"] = {}
        self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")

    def test_profile_cannot_ignore_project_constraints(self):
        self.manifest["packageManager"] = "npm@11.16.0"
        self.assertEqual(self.run_review()["peerReview"]["reason"], "NPM_VERSION_UNPROVEN")
        self.request["environment"]["npm"] = "11.16.0"
        self.assertEqual(len(self.run_review()["peerReview"]["options"]), 2)
        for setting in ("min-release-age=999999", "package-lock=false", "ignore-scripts=false"):
            with self.subTest(setting=setting):
                (self.root / ".npmrc").write_text(setting)
                self.assertEqual(self.run_review()["peerReview"]["reason"], "NPM_CONFIGURATION_UNMODELED")
                with patch.dict(self.request):
                    del self.request["peerReview"]
                    self.assertEqual(self.run_review()["error"]["code"], "HELD_LOCK_PROVIDER_CHANGED")

    def test_drift_rejects_replanned_pair(self):
        prior = self.run_review()
        del self.request["peerReview"]
        self.request["reviewInventoryDigest"] = prior["inventoryDigest"]
        self.request["scope"].append({"selector": prior["peerReview"]["options"][0]["additionalSelector"],
                                      "approvedLines": [19], "exactTarget": "19.0.0"})
        self.manifest["description"] = "drift"
        self.assertEqual(self.run_review()["error"]["code"], "STALE_WORKSPACE_INVENTORY")

    def add_group(self, *, testing=True, router=True):
        def add(name, version, sri):
            filename = name.split("/")[-1] + "-" + version + ".tgz"
            row = {"version": version, "resolved": f"{NPM}/{name}/-/{filename}", "integrity": sri}
            self.slots["node_modules/" + name] = row
            return row

        if testing:
            self.manifest["devDependencies"] = {"@testing-library/react": "^16.0.1"}
            for name, version in (("@testing-library/dom", "10.4.0"), ("@babel/runtime", "7.25.0")):
                add(name, version, "sha512-" + "A" * 86 + "==")
        if router:
            self.manifest["dependencies"]["react-router-dom"] = "^6.26.2"
        for name, (release, _) in peer.RELEASES.items():
            if not (testing if name == "@testing-library/react" else router):
                continue
            row = add(name, release.version, release.integrity)
            row.update(engines={"node": release.node}, dependencies=release.deps,
                       peerDependencies=release.peers,
                       peerDependenciesMeta={n: {"optional": True} for n in release.optional})

    def test_group_repin_preserves_router_and_respects_transitive_exclusions(self):
        self.add_group()
        for requested in ("react", "react-dom"):
            self.request["scope"][0]["selector"]["name"] = requested
            review = self.run_review()["peerReview"]
            expand, defer = review["options"]
            self.assertEqual(expand["repinned"], ["react-router-dom"])
            self.assertEqual(expand["versions"]["react-router-dom"], "6.26.2")
            self.assertEqual(expand["versions"]["@testing-library/react"], "16.3.2")
            self.assertEqual(expand["transitiveVersions"], {"react-router": "6.26.2", "@remix-run/router": "1.19.2"})
            self.assertEqual(review["targetIntegrity"]["react-router"], peer.RELEASES["react-router"][0].integrity)
            self.assertIsNone(expand["additionalSelector"])
            self.assertEqual({s["name"] for s in expand["additionalSelectors"]}, set(expand["versions"]) - {requested})
            self.assertEqual(next(s for s in expand["additionalSelectors"] if s["name"].startswith("@"))["section"],
                             "devDependencies")
            self.assertEqual({c["name"]: c["currentAcceptsTarget"] for c in review["consumers"]},
                             {"react-router": True, "react-router-dom": True, "@testing-library/react": False})
            self.assertFalse(defer["keepsGoal"])
        blocked = self.request["peerReview"]["blockedVersions"]
        blocked["react-router"] = ["6.26.2"]
        expanded, = self.run_review()["peerReview"]["options"]
        self.assertEqual(expanded["versions"]["react-router-dom"], "6.30.3")
        self.assertEqual(expanded["transitiveVersions"]["@remix-run/router"], "1.23.2")
        blocked["@remix-run/router"] = ["1.23.2"]
        self.assertEqual(self.run_review()["peerReview"]["options"], [])

    def test_exact_router_cannot_be_reauthorized_by_a_noop(self):
        self.add_group(testing=False)
        self.manifest["dependencies"]["react-router-dom"] = "~6.26.2"
        self.assertEqual(self.run_review()["peerReview"]["options"][0]["repinned"], ["react-router-dom"])
        for spec in ("6.26.2", "=6.26.2", "6.26.2 || 6.26.2", ">=6.26.2 <=6.26.2"):
            with self.subTest(spec=spec):
                self.manifest["dependencies"]["react-router-dom"] = spec
                expand, _ = self.run_review()["peerReview"]["options"]
                self.assertEqual(expand["versions"]["react-router-dom"], "6.30.3")
                self.assertFalse(expand["repinned"])
        self.request["peerReview"]["blockedVersions"]["react-router"] = ["6.30.3"]
        only, = self.run_review()["peerReview"]["options"]
        self.assertFalse(only["keepsGoal"])

    def test_testing_library_requires_dom_and_node(self):
        self.add_group(router=False)
        self.assertEqual(len(self.run_review()["peerReview"]["options"]), 2)
        self.request["environment"]["node"] = "16.0.0"
        self.assertFalse(self.run_review()["peerReview"]["options"])
        self.request["environment"]["node"] = "24.18.0"
        row = self.slots["node_modules/@testing-library/dom"]
        row.update(version="9.0.0", resolved=f"{NPM}/@testing-library/dom/-/dom-9.0.0.tgz")
        self.assertFalse(self.run_review()["peerReview"]["options"])
        del self.slots["node_modules/@testing-library/dom"]
        self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")

    def test_missing_direct_slot_or_unavailable_provider_is_not_a_smaller_group(self):
        self.add_group()
        for name in ("@testing-library/react", "react-router-dom", "react-router", "@remix-run/router"):
            with self.subTest(name=name), patch.dict(self.slots):
                del self.slots["node_modules/" + name]
                self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")
        provider = self.slots["node_modules/@testing-library/dom"]
        for field, value in (("os", ["aix"]), ("engines", {"node": ">=99"}), ("engines", {"npm": "*"})):
            with self.subTest(field=field), patch.dict(provider, {field: value}):
                self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")
        self.manifest["dependencies"]["another-consumer"] = "^1.0.0"
        self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")

    def test_missing_nested_dependency_or_required_peer_stops_review(self):
        self.add_group()
        dom = self.slots["node_modules/@testing-library/dom"]
        dom["dependencies"] = {"@babel/code-frame": "^7.10.4"}
        self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")
        self.slots["node_modules/@testing-library/dom/node_modules/@babel/code-frame"] = {"version": "7.20.0"}
        extra = self.slots["node_modules/another"] = {"version": "1.0.0", "peerDependencies": {"missing": "*"}}
        self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")
        extra["peerDependenciesMeta"] = {"missing": {"optional": True}}
        self.assertEqual(len(self.run_review()["peerReview"]["options"]), 2)

    def test_optional_types_are_required_by_another_provider(self):
        self.add_group()
        self.slots["node_modules/@types/react-dom"] = {
            "version": "18.3.0", "integrity": "sha512-" + "A" * 86 + "==",
            "resolved": f"{NPM}/@types/react-dom/-/react-dom-18.3.0.tgz",
            "dependencies": {"@types/react": "*"},
        }
        self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")

    def test_unproven_group_stops_before_solving(self):
        self.add_group()
        row = self.slots["node_modules/@testing-library/react"]
        for field, value in (("peerDependencies", {}), ("integrity", peer._RELEASES["19.0.0"][1]),
                             ("dependencies", {}), ("peerDependenciesMeta", {})):
            with self.subTest(field=field), patch.dict(row, {field: value}):
                self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")
        for path, entry in (("nested/node_modules/react-router", {"version": "6.26.2"}),
                            ("alias", {"name": "react-router"}),
                            ("another", {"optionalDependencies": {"@remix-run/router": "*"}})):
            with self.subTest(path=path), patch.dict(self.slots, {"node_modules/" + path: entry}):
                self.assertEqual(self.run_review()["peerReview"]["status"], "UNKNOWN")
        self.manifest["devDependencies"]["react-router-dom"] = "^6.26.2"
        self.assertFalse(self.run_review().get("peerReview", {}).get("options"))

    def test_refuse_invalid_rules_and_mixed_authority(self):
        for review in (True, None, {}, {"blockedVersions": {"react": ["19.x"]}},
                       {"blockedVersions": {"react": []}, "allow": True}):
            self.request["peerReview"] = review
            self.assertEqual(self.run_review()["error"]["code"], "INVALID_PEER_REVIEW")
        self.request["migrationCard"] = True
        self.assertEqual(self.run_review()["error"]["code"], "PEER_REVIEW_REQUIRES_SEPARATE_REQUEST")
