"""A successful install is insufficient evidence of an advisory fix."""
from contextlib import closing
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

from deploom_mcp import trial_advisory as audit
from deploom_mcp.distribution import resolve_core_dir
import test_trial_verification as fixtures


class AdvisoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name).resolve()
        self.db = self.home / "db"
        self.db.mkdir()
        self.image = self.db / ("a" * 64 + ".sqlite")
        with closing(sqlite3.connect(self.image)) as conn:
            conn.execute("CREATE TABLE advisory(name, id, severity, versions, ranges)")
            conn.execute("INSERT INTO advisory VALUES (?,?,?,?,?)",
                         ("v", "TEST-1", "HIGH", "[]", json.dumps([
                             ["SEMVER", [{"introduced": "0"}, {"fixed": "2.0.0"}]]])))
            conn.commit()
        self.pointer = self.db / "active.json"
        self.meta = {"sha256": "a" * 64, "schema": 1, "ecosystem": "npm", "published": int(time.time()),
                     "databaseSha256": hashlib.sha256(self.image.read_bytes()).hexdigest(),
                     "unpacked": self.image.stat().st_size}
        self.pointer.write_text(json.dumps(self.meta))
        self.enterContext(patch.object(sys, "path", [str(resolve_core_dir()), *sys.path]))
        self.enterContext(patch("npm_platform_obligations.observe_node_host",
                                return_value={"platform": "win32", "arch": "x64"}))
        self.enterContext(patch("deploom_mcp.trial_verification._external_tools",
                                return_value=[Path(sys.executable)] * 2))
        self.old = self.tree("old", "1.0.0")
        self.new = self.tree("new", "2.0.0")

    def tree(self, name, version, extra="1.0.0"):
        root = self.home / name
        rows = {"node_modules/v": {"version": version}, "node_modules/a": {"version": version,
                "dependencies": {"v": version}}, "node_modules/b": {"version": extra}}
        manifest = {"name": "demo", "version": "1.0.0", "dependencies": {"a": version, "b": extra}}
        for slot, row in rows.items():
            package = root / slot
            package.mkdir(parents=True)
            (package / "package.json").write_text(json.dumps({"name": package.name, **row}))
        (root / "package.json").write_text(json.dumps(manifest))
        (root / "package-lock.json").write_text(json.dumps(
            {"lockfileVersion": 3, "packages": {"": manifest, **rows}}))
        (root / "node_modules/.package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": rows}))
        return root

    def compare(self, *trees):
        result = audit.compare_installed(self.old, list(trees) or [self.new], self.db, "v", "TEST-1")
        self.assertFalse(result["fullAcceptance"] or result["applyAuthorized"])
        return result

    def workspace(self, root, *, local=False, wrong=False, member_name="app", scoped=False):
        lock = root / "package-lock.json"
        doc = json.loads(lock.read_bytes())
        rows = doc["packages"]
        rows[""]["workspaces"] = ["packages/*/*" if scoped else "packages/*"]
        (root / "package.json").write_text(json.dumps(rows[""]))
        slot = "packages/@demo/app" if scoped else "packages/app"
        member = root / slot
        member.mkdir(parents=True)
        rows[slot] = {"name": member_name, "devDependencies": {"v": "*"}}
        (member / "package.json").write_text(json.dumps(rows[slot]))
        if member_name == "app" or scoped:
            del rows[slot]["name"]  # npm omits the name when it matches the directory.
        name = "node_modules/" + member_name
        rows[name] = {"link": True, "resolved": slot}
        (root / name).parent.mkdir(exist_ok=True)
        target = self.home if wrong else member
        if os.name == "nt":
            import _winapi
            _winapi.CreateJunction(str(target), str(root / name))
        else:
            (root / name).symlink_to(target, target_is_directory=True)
        if local:
            key = slot + "/node_modules/v"
            (root / key).mkdir(parents=True)
            rows[key] = {"version": "1.1.0"}
            (root / key / "package.json").write_text(json.dumps({"name": "v", **rows[key]}))
        lock.write_text(json.dumps(doc))
        del rows[""]
        (root / "node_modules/.package-lock.json").write_text(json.dumps(doc))

    def test_workspace_hoisting_and_new_vulnerable_member_copy(self):
        partial = self.tree("partial", "2.0.0")
        self.workspace(self.old)
        self.workspace(partial, local=True)
        self.workspace(self.new)
        report = self.compare(partial, self.new)
        self.assertEqual(report["status"], "COMPARED", report)
        self.assertNotIn("fewestDirectChangesAmongVerifiedCandidates", report)
        first, second = [entry["assessment"] for entry in report["comparisons"]]
        self.assertEqual([first["status"], second["status"]], ["REMAINING", "REMOVED"])
        self.assertEqual(len(first["before"]["instances"][0]["rootOwners"]), 2)
        self.assertEqual(len(first["paths"]["removed"]), 2)
        self.assertEqual([s["slot"] for s in first["paths"]["new"][0]["steps"]],
                         ["packages/app", "packages/app/node_modules/v"])

    def test_workspace_requires_direct_link_and_stable_membership(self):
        self.workspace(self.old)
        self.workspace(self.new, wrong=True)
        self.assertEqual(self.compare()["reason"], "TRIAL_LINK_MISMATCH")
        other = self.tree("other", "2.0.0")
        self.workspace(other, member_name="other")
        self.assertEqual(self.compare(other)["reason"], "ADVISORY_WORKSPACE_SET_CHANGED")

    def test_versionless_member_is_also_reachable_by_optional_edge(self):
        for tree in (self.old, self.new):
            self.workspace(tree)
            lock = tree / "package-lock.json"
            doc = json.loads(lock.read_bytes())
            root = doc["packages"][""]
            root["optionalDependencies"] = {"app": "*"}
            (tree / "package.json").write_text(json.dumps(root))
            consumer = doc["packages"]["node_modules/b"]
            consumer["optionalDependencies"] = {"app": "*"}
            (tree / "node_modules/b/package.json").write_text(json.dumps({"name": "b", **consumer}))
            lock.write_text(json.dumps(doc))
            del doc["packages"][""]
            (tree / "node_modules/.package-lock.json").write_text(json.dumps(doc))
        result = self.compare()
        self.assertEqual(result["status"], "COMPARED", result)
        owners = result["comparisons"][0]["assessment"]["before"]["instances"][0]["rootOwners"]
        self.assertEqual({(r["section"], r["dependency"]) for r in owners},
                         {("workspaces", "app"), ("dependencies", "b"), ("dependencies", "a")})
        paths = result["comparisons"][0]["assessment"]["paths"]["removed"]
        self.assertTrue(any(("optionalDependencies", "app") in
                            [(step["section"], step["dependency"]) for step in route["steps"]] for route in paths))

    def test_local_registry_metadata_uses_the_package_slot(self):
        self.workspace(self.old)
        self.workspace(self.new, local=True)
        for host, expected in (("registry.npmjs.org", "COMPARED"), ("example.invalid", "UNPROVEN")):
            for path in (self.new / "package-lock.json", self.new / "node_modules/.package-lock.json"):
                doc = json.loads(path.read_bytes())
                doc["packages"]["packages/app/node_modules/v"].update(
                    workspaces=["packages/*"], resolved=f"https://{host}/v/-/v-1.1.0.tgz",
                    integrity="sha512-" + "A" * 86 + "==")
                path.write_text(json.dumps(doc))
            self.assertEqual(self.compare()["status"], expected)

    def test_scoped_name_inference_requires_the_scope(self):
        for tree in (self.old, self.new):
            self.workspace(tree, member_name="@demo/app", scoped=True)
        self.assertEqual(self.compare()["status"], "COMPARED")
        wrong = self.tree("wrong", "2.0.0")
        self.workspace(wrong, scoped=True)
        self.assertEqual(self.compare(wrong)["reason"], "ADVISORY_MEMBER_IDENTITY_UNPROVEN")

    def test_explicit_member_name_must_match(self):
        self.workspace(self.old)
        self.workspace(self.new)
        for path in (self.new / "package-lock.json", self.new / "node_modules/.package-lock.json"):
            doc = json.loads(path.read_bytes())
            doc["packages"]["packages/app"]["name"] = "different"
            path.write_text(json.dumps(doc))
        self.assertEqual(self.compare()["reason"], "ADVISORY_MEMBER_IDENTITY_UNPROVEN")

    def test_workspace_rejects_shadow_and_unsynchronized_member(self):
        self.workspace(self.old)
        self.workspace(self.new)
        (self.new / "packages/node_modules").mkdir()
        self.assertEqual(self.compare()["reason"], "TRIAL_WORKSPACE_SHADOW")
        (self.old / "packages/app/package.json").write_text('{"name":"app"}')
        self.assertEqual(self.compare()["reason"], "ADVISORY_UNSYNCHRONIZED_ROOT")

    def test_rank_only_verified_fixes_of_identical_baseline(self):
        more = self.tree("more", "2.0.0", "2.0.0")
        still = self.tree("still", "1.1.0")
        result = self.compare(still, more, self.new)
        self.assertEqual(result["status"], "COMPARED", result)
        self.assertEqual(result["fewestDirectChangesAmongVerifiedCandidates"], 2)
        self.assertEqual([r["assessment"]["status"] for r in result["comparisons"]],
                         ["REMAINING", "REMOVED", "REMOVED"])

    def test_lock_only_removal_requires_zero_direct_edits(self):
        lock_only = self.tree("lock-only", "2.0.0")
        # A floating direct range stays fixed in the manifest while npm resolves a newer version.
        for folder in (self.old, lock_only):
            manifest = folder / "package.json"
            meta = json.loads(manifest.read_bytes())
            meta["dependencies"]["a"] = "*"
            manifest.write_text(json.dumps(meta))
            lock = folder / "package-lock.json"
            records = json.loads(lock.read_bytes())
            records["packages"][""] = meta
            lock.write_text(json.dumps(records))
        result = self.compare(self.new, lock_only)
        self.assertEqual(result["fewestDirectChangesAmongVerifiedCandidates"], 1)
        self.assertEqual(result["comparisons"][1]["directChanges"], [])

    def test_unrelated_direct_edit_is_not_a_recommended_group(self):
        result = self.compare(self.tree("mixed", "2.0.0", "2.0.0"))
        self.assertEqual(result["comparisons"][0]["assessment"]["status"], "REMOVED")
        self.assertNotIn("fewestDirectChangesAmongVerifiedCandidates", result)

    def test_inert_workspace_list_requires_a_registry_tarball_in_both_locks(self):
        url = "https://registry.npmjs.org/v/-/v-2.0.0.tgz"
        sri = "sha512-" + "A" * 86 + "=="
        for resolved, integrity, expected in ((url, sri, "COMPARED"), (url, "sha512-", "UNPROVEN"),
                                               ("https://example.invalid/v.tgz", sri, "UNPROVEN")):
            for path in (self.new / "package-lock.json", self.new / "node_modules/.package-lock.json"):
                doc = json.loads(path.read_bytes())
                doc["packages"]["node_modules/v"].update(
                    workspaces=["packages/*"], resolved=resolved, integrity=integrity)
                path.write_text(json.dumps(doc))
            self.assertEqual(self.compare()["status"], expected)

    def test_root_cannot_silently_make_a_peer_optional(self):
        lock = self.new / "package-lock.json"
        content = json.loads(lock.read_bytes())
        content["packages"][""]["peerDependenciesMeta"] = {"absent": {"optional": True}}
        lock.write_text(json.dumps(content))
        result = self.compare()
        self.assertEqual(result["reason"], "ADVISORY_UNSYNCHRONIZED_ROOT")
        self.assertEqual(result["comparisons"], [])

    def test_unknown_stale_and_wrong_digest_do_not_clear_anything(self):
        for key, value in (("published", 1), ("databaseSha256", "0" * 64)):
            self.pointer.write_text(json.dumps({**self.meta, key: value}))
            result = self.compare()
            self.assertEqual((result["status"], result["comparisons"]), ("UNPROVEN", []))
        self.pointer.write_text(json.dumps(self.meta))
        result = audit.compare_installed(self.old, [self.new], self.db, "v", "ANOTHER")
        self.assertEqual(result["reason"], "ADVISORY_NOT_FOUND_FOR_PACKAGE")

    def test_extra_physical_copy_and_changed_manifest_block_comparison(self):
        extra = self.new / "node_modules/a/node_modules/v"
        extra.mkdir(parents=True)
        self.assertEqual(self.compare()["reason"], "TRIAL_UNEXPECTED_INSTALLED_SLOT")
        other = self.tree("different", "2.0.0")
        (other / "node_modules/v/package.json").write_text('{"name":"v","version":"1.0.0"}')
        self.assertEqual(self.compare(other)["reason"], "TRIAL_INSTALLED_MANIFEST_MISMATCH")

    def test_replacement_during_comparison_invalidates_every_result(self):
        original = audit._assessment

        def change(*args):
            result = original(*args)
            self.pointer.write_text(json.dumps({**self.meta, "published": self.meta["published"] - 30}))
            return result

        with patch.object(audit, "_assessment", side_effect=change):
            result = self.compare()
        self.assertEqual(result["reason"], "ADVISORY_EDITION_CHANGED")
        self.assertEqual(result["comparisons"], [])

    def approved(self):
        harness = fixtures.ApprovalTests()
        self.addCleanup(harness.doCleanups)
        harness.setUp()
        harness.options.package = "v"
        harness.options.advisory = "TEST-1"
        harness.options.osv_dir = self.db
        proposal = harness.approve()
        self.assertEqual(proposal["review"]["cleanInstalls"], 2)
        return harness

    def test_selection_is_bound_to_approval(self):
        harness = self.approved()
        self.pointer.write_text(json.dumps({**self.meta, "published": self.meta["published"] - 15}))
        self.assertEqual(harness.review()["reason"], "TRIAL_STALE_OR_PARTIAL_APPROVAL")
        harness.run_copy.assert_not_called()

    def test_only_a_proven_removal_can_pass(self):
        harness = self.approved()
        for state in ("NOT_OBSERVED", "UNPROVEN", "REMAINING", "REMOVED"):
            with patch.object(audit, "review_result", return_value={"status": state}):
                result = harness.review()
            self.assertEqual(result["security"], "SINGLE_ADVISORY_" + state)
            self.assertEqual(result["status"] == "REQUESTED_CHECKS_PASSED", state == "REMOVED")
