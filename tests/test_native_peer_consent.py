"""Replay a dependency-only history change and negative controls via the public plan/apply path."""
import asyncio
import base64
from copy import deepcopy
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.project_capabilities import get_project_capabilities
from deploom_mcp.workspace_edits import apply_workspace_patch, plan_workspace_edits
from deploom_mcp.workspace_inventory import observe_npm_workspace

REGISTRY = "https://registry.example.invalid"


class NativeConsentTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        home = Path(temp.name).resolve(strict=True)
        self.project = home / "input"
        self.project.mkdir()
        self.state = home / "state"
        self.enterContext(patch("deploom_mcp.workspace_edits.configured_state_root", return_value=self.state))
        self.enterContext(patch.dict(os.environ, {"DEPLOOM_WORKSPACE_NPM_REGISTRY": REGISTRY}))
        self.manifest = {
            "name": "sample", "version": "1.0.0",
            "dependencies": {"provider": "1.0.0", "plugin": "1.1.0"},
            "devDependencies": {"loader": "file:.", "legacy": "npm:@example/old@1.2.3"},
            "overrides": {"other": {"nested": "^2"}},
        }
        self.packages = {
            "": self.manifest,
            "node_modules/provider": {
                "version": "1.0.0", "resolved": REGISTRY + "/provider/-/provider-1.0.0.tgz",
                "integrity": "sha512-" + base64.b64encode(bytes(64)).decode(),
            },
            "node_modules/plugin": {"version": "1.1.0", "peerDependencies": {"provider": ">=1 <3"}},
            "node_modules/legacy": {"name": "@example/old", "version": "1.2.3"},
            "node_modules/loader": {"link": True, "resolved": ""},
        }
        self.request = {
            "schemaVersion": 3, "goalKind": "TARGETED_UPGRADE", "registry": REGISTRY,
            "responseMode": "EDITS", "editsStrategy": "NATIVE_INTENT",
            "scope": [{"selector": {"name": "provider", "section": "dependencies", "owner": "."},
                       "approvedLines": [2], "exactTarget": "2.0.0"}],
        }

    def plan(self, **options):
        (self.project / "package.json").write_text(json.dumps(self.manifest, indent=2))
        (self.project / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": self.packages}))
        inputs = {p: p.read_bytes() for p in self.project.iterdir()}
        response = asyncio.run(plan_workspace_edits(str(self.project), {**self.request, **options}))
        self.assertEqual(inputs, {p: p.read_bytes() for p in self.project.iterdir()})
        if not response["ok"]:
            self.assertNotIn("patch", response)
            self.assertFalse(list(self.state.rglob("*.patch")))
        return response

    def test_only_approved_target_changes_and_only_after_review(self):
        initial = self.plan()
        self.assertEqual(initial["error"]["code"], "HELD_LOCK_PROVIDER_CHANGED")
        self.assertEqual(initial["overrideReview"]["status"], "HELD")
        self.assertEqual(initial["heldInputCount"], 2)
        self.assertEqual(initial["nextAction"], "REQUEST_EXPLICIT_PEER_CONSENT")
        self.assertIn("exactPinRoute", get_project_capabilities(str(self.project)))
        with self.assertRaisesRegex(GoalContractError, "WORKSPACE_SENSITIVE_OR_UNSUPPORTED_SPEC"):
            observe_npm_workspace(self.project, allow_root_only=True)
        consent = initial["peerConsentRequest"]
        self.assertEqual(consent["bindings"][0]["consumerSlot"], "node_modules/plugin")
        result = self.plan(peerConsent=consent)
        self.assertTrue(result["ok"], result)
        self.assertFalse(result["executionReady"])
        self.assertEqual(result["authority"], "MANIFEST_INTENT_ONLY")
        self.assertEqual(result["packageManagerValidation"]["status"], "REQUIRED")
        self.assertTrue(result["peerConsent"]["requiresLockReview"])
        before = (self.project / "package-lock.json").read_bytes()
        artifact = result["patch"]
        apply_workspace_patch(self.project, result["inventoryDigest"], Path(artifact["path"]), artifact["sha256"])
        expected = deepcopy(self.manifest)
        expected["dependencies"]["provider"] = "2.0.0"
        self.assertEqual(expected, json.loads((self.project / "package.json").read_bytes()))
        self.assertEqual(before, (self.project / "package-lock.json").read_bytes())

    def test_binding_set_request_and_inventory_must_match(self):
        grant = self.plan()["peerConsentRequest"]
        for change in ({"bindings": []}, {"extra": True}, {"inventoryDigest": "0"*64}):
            self.assertEqual(self.plan(peerConsent={**grant, **change})["error"]["code"],
                             "INVALID_OR_STALE_PEER_CONSENT")
        for value in (True, None, "yes", []):
            self.assertEqual(self.plan(peerConsent=value)["error"]["code"], "INVALID_PEER_CONSENT")
        self.assertEqual(self.plan(peerConsent=grant, environment={"node": "24.0.0"})["error"]["code"],
                         "INVALID_OR_STALE_PEER_CONSENT")
        self.request["scope"][0]["exactTarget"] = "2.1.0"
        self.assertEqual(self.plan(peerConsent=grant)["error"]["code"], "INVALID_OR_STALE_PEER_CONSENT")
        self.request["scope"][0]["exactTarget"] = "2.0.0"
        self.manifest["description"] = "changed"
        self.assertEqual(self.plan(peerConsent=grant)["error"]["code"], "INVALID_OR_STALE_PEER_CONSENT")

    def test_nested_consumer_bound_to_root_vs_nearer_provider(self):
        path = "node_modules/plugin/node_modules/child"
        self.packages[path] = {"version": "1.0.0", "peerDependencies": {"provider": "^1"}}
        out = self.plan()
        self.assertNotIn("peerConsentRequest", out)
        self.assertEqual(out["peerAssessment"]["incompatible"], 1)
        self.assertEqual(out["peerAssessment"]["bindings"][0]["consumerSlot"], path)
        self.packages["node_modules/plugin/node_modules/provider"] = {"version": "1.0.0"}
        self.assertEqual(len(self.plan()["peerConsentRequest"]["bindings"]), 1)

    def test_unknowns_hidden_inputs_and_incompatibility_never_grant(self):
        grant = self.plan()["peerConsentRequest"]
        for spec in ("^1", "secret://private.example/path", "^1.0.0-0 || ^3.0.0", "bad || ^2.0.0"):
            self.packages["node_modules/plugin"]["peerDependencies"]["provider"] = spec
            result = self.plan()
            self.assertNotIn("secret", json.dumps(result))
            self.assertNotIn("peerConsentRequest", result)
            self.assertEqual(self.plan(peerConsent=grant)["error"]["code"], "INVALID_OR_STALE_PEER_CONSENT")

    def test_only_stable_disjunct_proves_a_match(self):
        self.packages["node_modules/plugin"]["peerDependencies"]["provider"] = "^1.0.0-0 || ^2.0.0"
        result = self.plan()
        self.assertEqual(result["peerAssessment"]["compatible"], 1)
        self.assertEqual(result["error"]["heldRootPeers"]["conflicts"][0]["candidateCompatibility"][0]["status"],
                         "RANGE_COMPATIBLE_BUT_HELD")

    def test_large_review_cannot_authorize_unshown_bindings(self):
        for i in range(33):
            self.packages[f"node_modules/z{i:02}"] = {"version": "1.0.0", "peerDependencies": {"provider": "*"}}
        self.packages["node_modules/z32"]["peerDependencies"]["provider"] = "^1"
        result = self.plan()
        self.assertNotIn("peerConsentRequest", result)
        self.assertEqual(result["peerAssessment"]["incompatible"], 1)
        self.assertEqual(result["peerAssessment"]["bindings"][0]["consumerSlot"], "node_modules/z32")
        self.packages["node_modules/z32"]["peerDependencies"]["provider"] = "*"
        self.assertNotIn("peerConsentRequest", self.plan())

    def test_alias_or_local_link_cannot_be_a_target_or_escape(self):
        for name in ("legacy", "loader"):
            scope = deepcopy(self.request["scope"])
            scope[0]["selector"].update(name=name, section="devDependencies")
            self.assertEqual(self.plan(scope=scope)["error"]["code"], "NATIVE_INTENT_HELD_SPEC")
        self.packages["node_modules/legacy"]["name"] = "other"
        self.assertEqual(self.plan()["error"]["package"], "legacy")
        self.packages["node_modules/legacy"]["name"] = "@example/old"
        for spec in ("file:../private", "file:/private", "file:./private", "npm:private@latest"):
            self.manifest["devDependencies"]["loader"] = spec
            result = self.plan()
            self.assertEqual(result["error"]["code"], "WORKSPACE_SENSITIVE_OR_UNSUPPORTED_SPEC")
            self.assertEqual(result["error"]["package"], "loader")
            self.assertNotIn("private", json.dumps(result))

    def test_nested_only_blocker_cannot_disappear(self):
        del self.packages["node_modules/plugin"]["peerDependencies"]
        self.packages["node_modules/plugin/node_modules/child"] = {
            "version": "1.0.0", "peerDependencies": {"provider": "^1"}}
        out = self.plan()
        self.assertFalse(out["ok"])
        self.assertEqual(out["peerAssessment"]["incompatible"], 1)
        self.assertNotIn("peerConsentRequest", out)

    def test_repin_is_still_the_same_consumer(self):
        self.packages["node_modules/plugin"].update(
            resolved=REGISTRY + "/plugin/-/plugin-1.1.0.tgz",
            integrity=self.packages["node_modules/provider"]["integrity"])
        self.manifest["dependencies"].update(plugin="^1.0.0", other="1.0.0")
        self.packages["node_modules/other"] = {"version": "1.0.0", "peerDependencies": {"provider": "*"}}
        self.packages["node_modules/plugin"]["peerDependencies"]["provider"] = "^1"
        self.request["scope"].append({"selector": {"name": "plugin", "section": "dependencies", "owner": "."},
                                      "approvedLines": [1], "exactTarget": "1.1.0"})
        out = self.plan()
        self.assertNotIn("peerConsentRequest", out)
        self.assertEqual(out["peerAssessment"]["incompatible"], 1)

        del self.manifest["overrides"], self.manifest["devDependencies"], self.manifest["dependencies"]["other"]
        del self.packages["node_modules/loader"], self.packages["node_modules/legacy"], self.packages["node_modules/other"]
        self.packages["node_modules/plugin"]["peerDependencies"]["provider"] = "*"
        retry = self.plan()
        self.assertEqual(retry["peerConsentRequest"]["bindings"][0]["consumerSlot"], "node_modules/plugin")
        self.assertFalse(retry["ok"])

    def test_adding_a_hoisted_provider_cannot_skip_a_nested_hold(self):
        del self.packages["node_modules/plugin"]["peerDependencies"]
        self.packages["node_modules/new"] = {"version": "1.0.0"}
        self.packages["node_modules/plugin/node_modules/child"] = {
            "version": "1.0.0", "peerDependencies": {"new": "^1"}}
        self.request["scope"].append({"selector": {"name": "new", "section": "dependencies", "owner": "."},
                                      "operation": "ADD", "approvedLines": [2], "exactTarget": "2.0.0"})
        out = self.plan()
        self.assertFalse(out["ok"])
        self.assertEqual(out["peerAssessment"]["incompatible"], 1)
        self.assertNotIn("peerConsentRequest", out)

        for record in ({"version": "2.0.0", "name": "other"}, {"version": "private://secret"},
                       {"version": "2.0.0-beta.1"}, {"version": "01.0.0"}):
            self.packages["node_modules/new"] = record
            refusal = self.plan()
            self.assertEqual(refusal["error"]["code"], "NATIVE_INTENT_ADD_SLOT_UNPROVEN")
            self.assertNotIn("secret", json.dumps(refusal))

    def test_multiple_sections_cannot_claim_one_slot(self):
        self.manifest["devDependencies"]["provider"] = "1.0.0"
        first = self.request["scope"][0]
        second = {"selector": dict(first["selector"], section="devDependencies"),
                  "approvedLines": [3], "exactTarget": "3.0.0"}
        for scope in ([first], [first, second], [second, first]):
            out = self.plan(scope=scope)
            self.assertEqual(out["error"]["code"], "NATIVE_INTENT_AMBIGUOUS_ROOT_TARGET")

    def test_oversized_candidate_does_not_get_caret_exception(self):
        self.packages["node_modules/plugin"]["peerDependencies"]["provider"] = "^1.0.0-0 || ^2.0.0"
        self.request["scope"][0]["exactTarget"] = "2.99999999999999999.0"
        out = self.plan()
        self.assertFalse(out["ok"])
        self.assertNotIn("peerConsentRequest", out)

    def test_self_link_and_peer_review_stay_narrow(self):
        self.assertEqual(self.plan(peerReview={"blockedVersions": {}})["error"]["code"],
                         "PEER_REVIEW_UNSUPPORTED_HELD_INPUTS")
        self.packages["node_modules/loader"]["resolved"] = "../private"
        self.assertEqual(self.plan()["error"]["code"], "WORKSPACE_SENSITIVE_OR_UNSUPPORTED_SPEC")

    def test_override_on_target_or_reference_blocks(self):
        for rules in ({"parent": {"provider": "1.0.0"}}, {"other": "$provider"}):
            self.manifest["overrides"] = rules
            result = self.plan()
            self.assertEqual(result["error"]["overrideReview"]["status"], "BLOCKED")
            self.assertNotIn("peerConsentRequest", result)
