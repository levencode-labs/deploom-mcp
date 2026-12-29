"""Cached metadata can propose exact npm trials without granting approval."""
import base64
import hashlib
import json
from unittest import TestCase
from unittest.mock import patch

from deploom_mcp.goal_contract import canonical_digest
from deploom_mcp.workspace_replan import replan
import test_workspace_trial as fixtures


def published(name, version, **metadata):
    lock = fixtures.package(name, version)
    return {"name": name, "version": version, "dist": {"tarball": lock["resolved"], "integrity": lock["integrity"]},
            **metadata}


def packument(cache, name, versions, *, url=None, body_name=None):
    urls = fixtures.REGISTRY + "/" + name.replace("/", "%2f")
    cache = cache / "_cacache"
    raw = json.dumps({"name": body_name or name, "versions": versions}).encode()
    digest = hashlib.sha512(raw)
    hex_digest = digest.hexdigest()
    body = cache / "content-v2" / "sha512" / hex_digest[:2] / hex_digest[2:4] / hex_digest[4:]
    body.parent.mkdir(parents=True, exist_ok=True)
    body.write_bytes(raw)

    key = "make-fetch-happen:request-cache:" + urls
    row = {"key": key, "integrity": "sha512-" + base64.b64encode(digest.digest()).decode(),
           "size": len(raw), "metadata": {"url": url or urls, "resHeaders": {"content-type": "application/json"}}}
    entry = json.dumps(row).encode()
    key_id = hashlib.sha256(key.encode()).hexdigest()
    index = cache / "index-v5" / key_id[:2] / key_id[2:4] / key_id[4:]
    index.parent.mkdir(parents=True, exist_ok=True)
    index.write_bytes(b"\n" + hashlib.sha1(entry, usedforsecurity=False).hexdigest().encode() + b"\t" + entry + b"\n")
    return index, body


class DiscoveryTests(TestCase):
    def setUp(self):
        fx = self.fx = fixtures.TrialTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.req["scope"] = fx.req["scope"][:1]
        fx.base["packages"]["node_modules/plugin"].pop("dependencies")
        del fx.base["packages"][fx.child]
        self.proposals = []

    def search(self, outcome=None, **options):
        fx = self.fx
        fx.request.write_text(json.dumps(fx.req), encoding="utf-8")
        (fx.project / "package.json").write_text(json.dumps(fx.root), encoding="utf-8")
        (fx.project / "package-lock.json").write_text(json.dumps(fx.base), encoding="utf-8")

        def trial(project, request_path, *, cache, verification):
            request = json.loads(request_path.read_bytes())
            self.proposals.append(request)
            self.assertFalse(verification.install)
            self.assertIsNone(verification.approved_review)
            return outcome() if outcome else {"status": "UNPROVEN", "reason": "TRIAL_NPM_ERESOLVE",
                                             "requestDigest": canonical_digest(request)}

        with patch("deploom_mcp.workspace_replan.trial_lock", side_effect=trial):
            report = replan(fx.project, fx.request, fx.cache, (), **{"discover_related": True, **options})
        self.assertFalse(report["applyAuthorized"] or report["executionReady"] or report["fullAcceptance"])
        self.assertEqual(report["installation"], "NOT_RUN")
        return report

    def test_target_peer_queues_a_stable_provider_with_original_first(self):
        packument(self.fx.cache, "lint", {"2.0.0": published("lint", "2.0.0", peerDependencies={"other": "^2"})})
        packument(self.fx.cache, "other", {v: published("other", v)
                                         for v in ("1.0.0", "2.0.0-rc.0", "2.1.0", "3.0.0")})
        report = self.search(budget=2)
        original, alternative = report["attempts"]
        self.assertTrue(original["originalGoal"])
        self.assertEqual(original["request"], self.fx.req)
        self.assertEqual(original["candidatePeerRisks"][0]["peer"], "other")
        self.assertEqual(alternative["additionalTargets"], ["other"])
        self.assertFalse(alternative["changedTargets"] or alternative["candidatePeerRisks"])
        self.assertEqual(alternative["request"]["scope"][1]["exactTarget"], "2.1.0")
        self.assertIsNone(report["preferredRequestDigest"])
        option, = report["discovery"]["options"]
        self.assertEqual((option["kind"], option["range"]), ("TARGET_PEER", "^2"))

    def test_existing_consumer_has_an_update_and_same_approved_line_fallback(self):
        self.fx.base["packages"]["node_modules/other"]["peerDependencies"] = {"lint": "^1 || >=2.1 <4"}
        packument(self.fx.cache, "lint", {v: published("lint", v) for v in ("2.0.0", "2.1.0", "3.0.0")})
        packument(self.fx.cache, "other", {"2.0.0": published("other", "2.0.0", peerDependencies={"lint": "^2"})})
        report = self.search()
        attempts = report["attempts"]
        self.assertTrue(attempts[0]["originalGoal"])
        self.assertEqual(attempts[1]["additionalTargets"], ["other"])
        self.assertFalse(attempts[1]["changedTargets"])
        changed = [a for a in attempts if a["changedTargets"]]
        self.assertTrue(changed)
        for attempt in changed:
            target = attempt["request"]["scope"][0]
            self.assertEqual((target["exactTarget"], target["approvedLines"]), ("2.1.0", [2]))
        self.assertEqual({(item["name"], item["kind"]) for item in report["discovery"]["options"]},
                         {("other", "LOCK_PEER_CONSUMER"), ("lint", "LOCK_PEER_PROVIDER")})

    def test_read_only_cache_discovery_abstains_when_data_is_missing_or_not_bound(self):
        cache = self.fx.cache
        lint = {"2.0.0": published("lint", "2.0.0", peerDependencies={"other": "^2"})}
        other = {"2.0.0": published("other", "2.0.0")}
        for mode in ("missing", "foreign", "identity", "digest", "version", "tarball"):
            with self.subTest(mode=mode):
                packument(cache, "lint", lint)
                if mode == "foreign":
                    packument(cache, "other", other, url="https://elsewhere.invalid/value?token=redacted-data")
                elif mode == "identity":
                    packument(cache, "other", other, body_name="different-package")
                elif mode == "digest":
                    _, body = packument(cache, "other", other)
                    body.write_bytes(body.read_bytes().replace(b"other", b"noncy"))
                elif mode == "version":
                    packument(cache, "other", {"2.0.0": published("other", "2.0.1")})
                elif mode == "tarball":
                    dist = {**other["2.0.0"]["dist"], "tarball": "https://elsewhere.invalid/secret"}
                    packument(cache, "other", {"2.0.0": published("other", "2.0.0", dist=dist)})
                report = self.search()
                self.assertEqual(report["attempts"][0]["request"], self.fx.req)
                self.assertEqual(len(report["attempts"]), 1)
                self.assertEqual(report["discovery"]["status"], "INCOMPLETE")
                expected = "PACKUMENT_NOT_CACHED" if mode == "missing" else (
                    "NO_COMPATIBLE_CACHED_OPTION" if mode in {"version", "tarball"} else "PACKUMENT_UNUSABLE")
                self.assertIn(expected, [issue["code"] for issue in report["discovery"]["issues"]])
                self.assertNotIn("elsewhere", json.dumps(report))

    def test_only_the_authorized_registry_can_supply_relationships(self):
        (self.fx.project / ".npmrc").write_text("registry=https://elsewhere.invalid\n", encoding="utf-8")
        with patch("deploom_mcp.workspace_replan.RelatedDiscovery") as discover:
            report = self.search()
        discover.assert_not_called()
        self.assertEqual(report["reason"], "WORKSPACE_PREFLIGHT_PROJECT_REGISTRY_MISMATCH")
        self.assertNotIn("attempts", report)

    def test_substituted_packument_discards_trials(self):
        packument(self.fx.cache, "lint", {"2.0.0": published("lint", "2.0.0", peerDependencies={"other": "^2"})})
        packument(self.fx.cache, "other", {"2.0.0": published("other", "2.0.0")})

        def substitute():
            packument(self.fx.cache, "other", {"2.1.0": published("other", "2.1.0")})
            return {"status": "UNPROVEN", "reason": "TRIAL_NPM_ERESOLVE"}

        report = self.search(outcome=substitute)
        self.assertEqual(report["reason"], "REPLAN_DISCOVERY_CACHE_CHANGED")
        self.assertNotIn("attempts", report)

    def parent_fixture(self, parent="plugin", child="adapter", newer=None):
        rows = self.fx.base["packages"]
        rows["node_modules/" + parent] = fixtures.package(parent, "1.0.0", dependencies={child: "1.0.0"})
        rows["node_modules/" + child] = fixtures.package(child, "1.0.0", peerDependencies={"lint": "^1"})
        packument(self.fx.cache, child, {
            v: published(child, v, peerDependencies={"lint": spec})
            for v, spec in [("1.0.0", "^1"), ("1.1.0", "^1"), ("1.2.0", "^1 || ^2")]})
        packument(self.fx.cache, parent, {
            "1.0.0": published(parent, "1.0.0", dependencies={child: "1.0.0"}),
            **(newer if newer is not None else {
                "1.0.1": published(parent, "1.0.1", dependencies={child: "1.0.0"}),
                "1.0.2": published(parent, "1.0.2", dependencies={child: "1.1.0"}),
                "1.0.3": published(parent, "1.0.3", dependencies={child: "1.2.0"}),
                "2.0.0": published(parent, "2.0.0")})})
        return {"status": "UNPROVEN", "reason": "TRIAL_NPM_ERESOLVE",
                "conflictChain": {"source": "NPM_ERESOLVE", "authority": "DIAGNOSTIC_ONLY",
                                  "found": {"name": "lint", "version": "2.0.0"},
                                  "requirements": [
                                      {"from": parent, "fromVersion": "1.0.0", "kind": "dependency",
                                       "name": child, "range": "1.0.0"},
                                      {"from": child, "fromVersion": "1.0.0", "kind": "peer",
                                       "name": "lint", "range": "^1"}]}}

    def test_parent_repairs_are_offline_trials_preserving_exact_goals(self):
        conflict = self.parent_fixture()
        report = self.search(lambda: conflict)
        initial, patch_trial, major_trial = report["attempts"]
        self.assertTrue(initial["originalGoal"])
        self.assertEqual(patch_trial["additionalTargets"], ["plugin"])
        self.assertEqual(major_trial["majorChanges"], patch_trial["majorChanges"] + 1)
        self.assertTrue(all(not a["changedTargets"] for a in report["attempts"]))
        self.assertIsNone(report["preferredRequestDigest"])
        scan, = report["discovery"]["parentSearches"]
        self.assertEqual((scan["examined"], scan["retainedPin"], scan["incompatible"]), (4, 1, 1))
        self.assertEqual(scan["candidates"], ["1.0.3", "2.0.0"])
        self.assertEqual([a["replacementPin"] for a in report["discovery"]["options"]], ["1.2.0", None])
        limited = self.search(lambda: conflict, budget=1)
        self.assertFalse(limited["domainExhausted"])
        self.assertEqual(len(limited["attempts"]), 1)
        excluded = self.search(lambda: conflict, exclude=[patch_trial["requestDigest"]])
        self.assertEqual(excluded["attempts"], [initial, major_trial])

    def test_reviewable_patch_beats_a_major_with_a_smaller_lock_diff(self):
        conflict = self.parent_fixture()

        def evaluate(project, cache, path, request, inventory, options):
            self.proposals.append(request)
            if len(self.proposals) == 1:
                return conflict
            return {"status": "REVIEW_REQUIRED", "reason": None,
                    "changedSlots": 8 if len(self.proposals) == 2 else 1}

        with patch("deploom_mcp.workspace_replan._evaluate", side_effect=evaluate):
            report = self.search()
        initial, patch_trial, major_trial = report["attempts"]
        self.assertEqual(patch_trial["requestDigest"], report["preferredRequestDigest"])
        self.assertLess(major_trial["changedSlots"], patch_trial["changedSlots"])
        self.assertEqual(initial["majorChanges"], patch_trial["majorChanges"])

    def test_incompatible_parent_replacing_an_adapter_is_not_a_repair(self):
        conflict = self.parent_fixture(newer={
            "1.1.0": published("plugin", "1.1.0", peerDependencies={"lint": "^1"}),
            "1.2.0": published("plugin", "1.2.0", optionalDependencies={"adapter": "1.2.0"})})
        report = self.search(lambda: conflict)
        scan, = report["discovery"]["parentSearches"]
        self.assertEqual((scan["incompatible"], scan["unknown"], scan["status"]), (1, 1, "INCOMPLETE"))
        self.assertEqual(len(report["attempts"]), 1)

    def test_follow_the_next_parent_without_forgetting_the_first(self):
        first = self.parent_fixture(newer={"1.0.1": published("plugin", "1.0.1")})
        second = self.parent_fixture("other", "secondary", {"1.0.1": published("other", "1.0.1")})
        report = self.search(lambda: first if len(self.proposals) == 1 else second)
        self.assertEqual([a["additionalTargets"] for a in report["attempts"]], [[], ["plugin"], ["other", "plugin"]])
        self.assertEqual(len(report["discovery"]["parentSearches"]), 2)

    def test_retained_pin_and_unknown_metadata_are_distinct(self):
        held = published("plugin", "1.0.1", dependencies={"adapter": "1.0.0"})
        conflict = self.parent_fixture(newer={"1.0.1": held})
        result = self.search(lambda: conflict)
        scan, = result["discovery"]["parentSearches"]
        self.assertEqual(scan["status"], "NO_CACHED_PIN_REPAIR")
        self.assertEqual(scan["retainedPin"], 1)
        self.assertEqual(len(result["attempts"]), 1)
        for pin in ("^2", "3.0.0", "file:local"):
            conflict = self.parent_fixture(newer={"1.1.0": published("plugin", "1.1.0", dependencies={"adapter": pin})})
            result = self.search(lambda: conflict)
            scan, = result["discovery"]["parentSearches"]
            self.assertEqual((scan["status"], scan["unknown"]), ("INCOMPLETE", 1))
            self.assertEqual(len(result["attempts"]), 1)

    def test_same_pin_can_move_when_the_parent_drops_a_peer(self):
        conflict = self.parent_fixture()
        self.fx.base["packages"]["node_modules/plugin"]["peerDependencies"] = {"lint": ">=1"}
        packument(self.fx.cache, "plugin", {
            "1.0.0": published("plugin", "1.0.0", dependencies={"adapter": "1.0.0"}, peerDependencies={"lint": ">=1"}),
            "1.0.1": published("plugin", "1.0.1", dependencies={"adapter": "1.0.0"}),
            "1.0.2": None})
        result = self.search(lambda: conflict)
        scan, = result["discovery"]["parentSearches"]
        self.assertEqual((scan["status"], scan["examined"], scan["retainedPin"], scan["unknown"]),
                         ("INCOMPLETE", 2, 1, 2))
        self.assertEqual(len(result["attempts"]), 1)

    def test_parent_needs_matching_lock_and_cached_edges(self):
        for fault in ("link", "shadow", "integrity", "optional", "metadata", "goal"):
            with self.subTest(fault=fault):
                conflict = self.parent_fixture()
                rows = self.fx.base["packages"]
                if fault == "link":
                    rows["node_modules/adapter"]["link"] = True
                if fault == "shadow":
                    rows[self.fx.child.replace("utils", "adapter")] = fixtures.package("adapter", "1.0.0")
                if fault == "integrity":
                    rows["node_modules/adapter"]["integrity"] = "sha512-" + base64.b64encode(b"x" * 64).decode()
                if fault == "optional":
                    rows["node_modules/adapter"]["peerDependenciesMeta"] = {"lint": {"optional": True}}
                if fault == "metadata":
                    packument(self.fx.cache, "adapter", {"1.0.0": published("adapter", "1.0.0")})
                if fault == "goal":
                    conflict["conflictChain"]["found"]["version"] = "3.0.0"
                result = self.search(lambda: conflict)
                rows.pop(self.fx.child.replace("utils", "adapter"), None)
                if fault == "link":
                    self.assertEqual(result["reason"], "WORKSPACE_LINK_TARGET_UNSUPPORTED")
                    self.assertNotIn("attempts", result)
                    continue
                self.assertEqual(len(result["attempts"]), 1)
                self.assertNotIn("parentSearches", result["discovery"])

    def test_original_manual_contract_with_no_discovery(self):
        with patch("deploom_mcp.workspace_replan.RelatedDiscovery") as discover:
            report = self.search(discover_related=False)
        discover.assert_not_called()
        self.assertEqual(report["attempts"][0]["request"], self.fx.req)
        self.assertNotIn("discovery", report)
