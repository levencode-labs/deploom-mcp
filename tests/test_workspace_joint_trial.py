"""Workspace scope and trust controls through the existing trial entry point."""
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from deploom_mcp.distribution import resolve_core_dir
from deploom_mcp.workspace_trial import trial_lock
from test_workspace_trial import REGISTRY, package


class JointTrialTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(temp).resolve()
        self.project, self.cache = root / "source", root / "cache"
        self.cache.mkdir()
        self.request_path, self.candidate_path = root / "request.json", root / "candidate.json"
        self.alpha, self.beta = "workspaces/alpha", "workspaces/beta"
        self.nested = f"{self.beta}/node_modules/tool"
        self.base = {"lockfileVersion": 3, "packages": {
            "": {"name": "fixture", "version": "1.0.0", "workspaces": ["workspaces/*"]},
            self.alpha: {"name": "alpha", "version": "1.0.0", "dependencies": {"beta": "^1", "tool": "1.0.0"}},
            self.beta: {"name": "beta", "version": "1.0.0", "dependencies": {"tool": "2.0.0"}},
            "node_modules/alpha": {"resolved": self.alpha, "link": True},
            "node_modules/beta": {"resolved": self.beta, "link": True},
            "node_modules/tool": package("tool", "1.0.0"),
            self.nested: package("tool", "2.0.0"),
        }}
        self.next = deepcopy(self.base)
        self.request = {"schemaVersion": 3, "goalKind": "TARGETED_UPGRADE", "responseMode": "EDITS",
                        "editsStrategy": "NATIVE_INTENT", "registry": REGISTRY, "scope": []}
        self.target(self.alpha, "1.0.1", "node_modules/tool")
        self.target(self.beta, "2.0.1", self.nested)
        self.enterContext(patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]))

    def target(self, owner, version, slot):
        self.request["scope"].append({"selector": {"owner": owner, "section": "dependencies", "name": "tool"},
                                      "exactTarget": version, "approvedLines": [int(version[0])]})
        self.next["packages"][owner]["dependencies"]["tool"] = version
        self.next["packages"][slot] = package("tool", version)

    def trial(self, *, live=False, **kwargs):
        def write(path, data):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(json.dumps(data).encode())

        for owner in ("", self.alpha, self.beta):
            write(self.project / owner / "package.json", self.base["packages"][owner])
        write(self.project / "package-lock.json", self.base)
        write(self.request_path, self.request)
        write(self.candidate_path, self.next)
        args = {"cache": self.cache} if live else {"candidate": self.candidate_path}
        return trial_lock(self.project, self.request_path, **args, **kwargs)

    def test_owner_specific_slots_are_kept_separate(self):
        result = self.trial()
        self.assertEqual(result["status"], "REVIEW_ONLY", result)
        self.assertEqual(result["lockCheck"]["code"], "LOCK_IMPACT_CLOSURE_MATCH")
        self.assertEqual([(t["owner"], t["candidateSlot"], t["toVersion"]) for t in result["targets"]],
                         [(self.alpha, "node_modules/tool", "1.0.1"), (self.beta, self.nested, "2.0.1")])
        self.assertFalse(result["applyAuthorized"] or result["executionReady"])

    def test_unselected_owner_is_not_released_by_same_package_target(self):
        self.request["scope"].pop()
        self.base["packages"][self.beta]["dependencies"]["tool"] = "^2"
        self.next["packages"][self.beta]["dependencies"]["tool"] = "^2"
        result = self.trial()
        self.assertEqual(result["lockCheck"]["code"], "HELD_LOCK_ARTIFACT_CHANGED", result)

    def test_retargeted_workspace_link_stops_before_verification(self):
        self.next["packages"]["node_modules/beta"]["resolved"] = self.alpha
        result = self.trial()
        self.assertEqual(result["reason"], "TRIAL_WORKSPACE_LINK_CHANGED", result)

    def test_missing_registry_integrity_stops_before_npm(self):
        self.base["packages"][self.nested].pop("integrity")
        with patch("deploom_mcp.workspace_joint_trial._stages") as resolve:
            result = self.trial(live=True)
        self.assertEqual(result["reason"], "NATIVE_INTENT_BASELINE_ARTIFACT_UNPROVEN", result)
        resolve.assert_not_called()

    def test_failed_effective_peer_blocks_clean_install(self):
        options = SimpleNamespace(install=True, approved_review="a" * 64, tsconfig=None, lint=None)
        observed = {"peerIssues": 1, "peers": 2, "dependencyIssues": 0}
        with patch("deploom_mcp.workspace_joint_trial._stages", return_value=(self.next, observed)), \
             patch("deploom_mcp.trial_verification._run_copy") as install:
            result = self.trial(live=True, verification=options)
        self.assertEqual(result["status"], "BLOCKED", result)
        self.assertEqual(result["reason"], "REVIEW_CANDIDATE_PEERS")
        install.assert_not_called()
