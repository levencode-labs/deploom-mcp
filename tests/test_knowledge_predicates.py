"""Typed signed conditions: three-valued results, provenance and normal-plan use."""
import copy
import hashlib
import json
import os
import sqlite3
import subprocess
import tempfile
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from deploom_mcp import knowledge_predicates as predicates
from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp import shared_knowledge_evidence as evidence
from deploom_mcp import shared_records_v4 as typed
from deploom_mcp.knowledge_contract_v3 import validate_record
from deploom_mcp.knowledge_recommendations import applicability, recommendation_id
import test_shared_knowledge_batch as fixture
from test_shared_knowledge_batch import compact, query


def predicate(kind, **fields):
    return {"id": "test-condition", "conditionIndex": 0, "kind": kind, **fields}


def syntax(rows=(), status="OBSERVED_SYNTAX_ONLY"):
    return {"status": status, "reason": "DECLARED_JS_TS_SYNTAX_SCOPE_ONLY",
            "observations": list(rows), "localCoverage": {"scanned": 1}, "nodeVersion": "24.22.3",
            "configSelectors": {"typescript": ["compilerOptions.baseUrl"]}}


def observation(**fields):
    return {"status": "OBSERVED", "manager": "npm", "managerMode": "npm", "inputDigest": "b" * 64, **fields}


class PredicateMatrixTests(unittest.TestCase):
    def test_missing_manager_points_to_the_owning_lock_without_assuming_a_manager(self):
        for manager, lock in (("npm", "package-lock.json or npm-shrinkwrap.json"), ("pnpm", "pnpm-lock.yaml")):
            with self.subTest(manager=manager):
                rule = predicate("PACKAGE_MANAGER", names=[manager])
                result = predicates.evaluate(rule, {"status": "NOT_REQUESTED"}, "react-dom")
                self.assertEqual("UNKNOWN", result["status"])
                self.assertEqual("PROJECT_OBSERVATION_UNAVAILABLE", result["reason"])
                self.assertIn(lock, result["nextCheck"])
                self.assertNotIn("nodeLinker", result["nextCheck"])

    def test_manager_absence_is_unknown_but_explicit_mismatch_is_negative(self):
        rule = predicate("PACKAGE_MANAGER", names=["npm"])
        card = {"package": "react-dom", "packageManagers": ["npm"], "conditions": ["Use npm"],
                "predicateContract": {"schema": 1, "predicates": [rule]}, "verification": ["Check the lockfile"],
                "matchStrength": "verified-exact-transition", "testedTransition": {"from": "18.2.0", "to": "18.3.1"}}
        for context, expected in (({}, "UNKNOWN"), ({"status": "OBSERVED"}, "UNKNOWN"),
                                  (observation(manager=None), "UNKNOWN"), (observation(manager=""), "UNKNOWN"),
                                  (observation(manager="pnpm", managerMode="pnpm"), "NOT_APPLICABLE"),
                                  (observation(), "APPLICABLE")):
            with self.subTest(context=context):
                result = predicates.evaluate(rule, context, "react-dom")
                self.assertEqual(expected, result["status"])
                combined = applicability(card, query(), context)
                self.assertEqual(expected, combined["status"])
                self.assertEqual([result], combined["predicateResults"])
                if expected == "UNKNOWN":
                    self.assertEqual([], result["observations"])
                    self.assertEqual([], combined["contradictedConditions"])
                    self.assertTrue(combined["nextProjectCheck"])
                    if context.get("status") == "OBSERVED":
                        self.assertEqual("PROJECT_MANAGER_NOT_OBSERVED", result["reason"])
                else:
                    self.assertEqual(context["manager"], result["observations"][0]["name"])

    def test_every_kind_has_positive_negative_unknown_and_a_next_check(self):
        imported = {"package": "react-dom", "form": "MODULE_IMPORT", "specifier": "react-dom",
                    "knownImportedSymbols": ["render"], "path": "src/main.tsx", "beforeSha256": "a" * 64}
        called = dict(imported, form="API_CALL")
        config = {"package": "typescript", "form": "CONFIG_KEY", "key": "compilerOptions.baseUrl",
                  "configShape": "DIRECT_OBJECT", "path": "tsconfig.json"}
        config_file = {"package": "typescript", "form": "CONFIG_FILE", "path": "tsconfig.json"}
        cases = [
            (predicate("IMPORT_EXPORT", forms=["MODULE_IMPORT"], specifiers=["react-dom"], symbols=["render"]),
             observation(syntax=syntax([imported])), observation(syntax=syntax([])), observation(syntax=syntax([], "UNKNOWN"))),
            (predicate("API_USAGE", specifiers=["react-dom"], symbols=["render"]),
             observation(syntax=syntax([called])), observation(syntax=syntax([imported])), observation(syntax=syntax([], "UNKNOWN"))),
            (predicate("MODULE_LOADING", forms=["REQUIRE_LITERAL"]),
             observation(syntax=syntax([dict(imported, form="REQUIRE_LITERAL")])), observation(syntax=syntax([imported])), observation()),
            (predicate("CONFIG_USAGE", package="typescript", key="compilerOptions.baseUrl", shape="DIRECT_OBJECT"),
             observation(syntax=syntax([config_file, config])), observation(syntax=syntax([config_file])),
             observation(syntax=syntax([config_file, config], "UNKNOWN"))),
            (predicate("NODE_VERSION", range=">=24 <25"), observation(nodeVersion="24.22.3"), observation(nodeVersion="20.0.0"), observation()),
            (predicate("TOOLCHAIN_VERSION", package="typescript", range=">=6", state="ANY"),
             observation(dependencies={"typescript": [{"version": "6.0.3"}]}), observation(dependencies={"typescript": [{"version": "5.9.2"}]}), observation()),
            (predicate("PEER_VERSION", package="react", range="18.3.1", state="HELD"),
             observation(dependencies={"react": [{"version": "18.3.1"}]}, selectedPackages=["react-dom"]),
             observation(dependencies={"react": [{"version": "18.3.1"}]}, selectedPackages=["react", "react-dom"]),
             observation(dependencies={"react": [{"version": "18.3.1"}]})),
            (predicate("WORKSPACE", mode="WORKSPACE"), observation(workspaceMode="WORKSPACE"), observation(workspaceMode="STANDALONE"), observation()),
            (predicate("PACKAGE_MANAGER", names=["yarn"], modes=["yarn-berry-pnp"], range=">=4"),
             observation(manager="yarn", managerMode="yarn-berry-pnp", managerVersion="4.15.0"),
             observation(), observation(manager="yarn", managerMode="yarn-berry-pnp")),
            (predicate("PLATFORM", os=["linux"], architectures=["arm64"]),
             observation(platform={"os": "linux", "arch": "arm64"}), observation(platform={"os": "linux", "arch": "x64"}), observation()),
            (predicate("BROWSER", engines=["firefox"]), observation(browser="firefox"), observation(browser="chromium"), observation()),
        ]
        self.assertEqual(set(predicates.KINDS), {case[0]["kind"] for case in cases})
        for rule, *contexts in cases:
            predicates.validate({"schema": 1, "predicates": [rule]}, 1)
            for expected, context in zip(("APPLICABLE", "NOT_APPLICABLE", "UNKNOWN"), contexts, strict=True):
                with self.subTest(kind=rule["kind"], expected=expected):
                    result = predicates.evaluate(rule, context, "react-dom")
                    self.assertEqual(expected, result["status"], result)
                    self.assertTrue(result["reason"] and result["nextCheck"])

    def test_aliases_missing_files_and_dynamic_configs_never_become_absence(self):
        rule = predicate("IMPORT_EXPORT", forms=["MODULE_IMPORT"], specifiers=["react-dom"])
        for context in (observation(syntax=syntax([]), unresolvedAliases=True),
                        observation(syntax={**syntax([]), "localCoverage": {"scanned": 0}}),
                        observation(syntax=syntax([], "UNKNOWN"))):
            self.assertEqual("UNKNOWN", predicates.evaluate(rule, context, "react-dom")["status"])

    def test_aliases_cannot_confirm_even_a_lexical_match(self):
        row = {"package": "react-dom", "form": "MODULE_IMPORT", "specifier": "react-dom", "path": "main.ts"}
        rule = predicate("IMPORT_EXPORT", forms=["MODULE_IMPORT"], specifiers=["react-dom"])
        result = predicates.evaluate(rule, observation(syntax=syntax([row]), unresolvedAliases=True), "react-dom")
        self.assertEqual("UNKNOWN", result["status"])
        self.assertEqual("PROJECT_ALIAS_RESOLUTION_UNESTABLISHED", result["reason"])

    def test_unscanned_config_selector_is_unknown_in_reused_plan_ast(self):
        rule = predicate("CONFIG_USAGE", package="typescript", key="compilerOptions.rootDir", shape="DIRECT_OBJECT")
        result = predicates.evaluate(rule, observation(syntax=syntax([])), "typescript")
        self.assertEqual("UNKNOWN", result["status"])
        self.assertEqual("CONFIG_SELECTOR_NOT_INSPECTED", result["reason"])

    def test_unrelated_js_scan_cannot_prove_an_owning_configuration_absent(self):
        rule = predicate("CONFIG_USAGE", package="typescript", key="compilerOptions.baseUrl", shape="DIRECT_OBJECT")
        other = {"package": "jest", "form": "CONFIG_FILE", "path": "jest.config.js"}
        missing = predicates.evaluate(rule, observation(syntax=syntax([other])), "typescript")
        self.assertEqual(("UNKNOWN", "CONFIG_FILE_UNOBSERVED"), (missing["status"], missing["reason"]))
        inspected = {"package": "typescript", "form": "CONFIG_FILE", "path": "tsconfig.json"}
        absent = predicates.evaluate(rule, observation(syntax=syntax([other, inspected])), "typescript")
        self.assertEqual("NOT_APPLICABLE", absent["status"])
        self.assertIn({"path": "tsconfig.json"}, absent["observations"])

    def test_literal_alias_configuration_key_remains_observable(self):
        row = {"package": "typescript", "form": "CONFIG_KEY", "key": "compilerOptions.baseUrl",
               "configShape": "DIRECT_OBJECT", "path": "tsconfig.json"}
        rule = predicate("CONFIG_USAGE", package="typescript", key="compilerOptions.baseUrl", shape="DIRECT_OBJECT")
        observed = observation(syntax=syntax([row]), unresolvedAliases=True)
        self.assertEqual("APPLICABLE", predicates.evaluate(rule, observed, "typescript")["status"])

    def test_unobserved_pnpm_workspace_mode_cannot_be_inferred_from_package_json(self):
        from deploom_mcp.knowledge_observations import enrich
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp)
            (project / "package.json").write_text('{"name":"pnpm-example","packageManager":"pnpm@10.0.0"}')
            (project / "pnpm-workspace.yaml").write_text("packages:\n  - packages/*\n")
            base = observation(manager="pnpm", managerMode="pnpm", workspaceKind="STANDALONE")
            rule = predicate("WORKSPACE", mode="STANDALONE")
            observed = enrich(base, str(project), [rule])
            self.assertEqual("UNKNOWN", predicates.evaluate(rule, observed, "react-dom")["status"])

    def test_closed_schema_rejects_code_unknown_kinds_and_unmapped_indexes(self):
        good = predicate("WORKSPACE", mode="WORKSPACE")
        for bad in (dict(good, expression="__import__('os')"), dict(good, kind="PYTHON"), dict(good, conditionIndex=1),
                    dict(good, conditionIndex=True), dict(good, mode=[]), dict(good, coverage="FULL"),
                    dict(good, coverage=True), predicate("NODE_VERSION", range="javascript:eval()")):
            with self.subTest(bad=bad), self.assertRaises((ValueError, TypeError)):
                predicates.validate({"schema": 1, "predicates": [bad]}, 1)


class SignedTypedKnowledgeTests(unittest.TestCase):
    def setUp(self):
        self.fx = fixture.SignedBatchKnowledgeTests()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)
        self.record = self.fx._record()
        self.record.update(schema=3, evidenceScope={"schema": 1, "level": "typecheck", "retainedInputSha256": "c" * 64,
                           "archiveStatus": "UNKNOWN", "archiveReason": "MISSING_ARCHIVE_EVIDENCE",
                           "projectStatus": "UNKNOWN", "conditionsRequired": True},
                           applicability={"schema": 1, "predicates": [predicate("WORKSPACE", mode="STANDALONE")]})
        self.project = self.fx.root.resolve() / "project"
        self.project.mkdir()
        manifest = {"name": "recipient", "version": "1.0.0", "packageManager": "npm@11.19.0",
                    "dependencies": {"react-dom": "18.2.0"}}
        (self.project / "package.json").write_text(json.dumps(manifest))
        (self.project / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": {
            "": manifest, "node_modules/react-dom": {"version": "18.2.0"}}}))

    def publish(self, records=None, *, issued=None):
        records = records or [self.record]
        for row in records:
            validate_record(row)
        prefix = hashlib.sha256(self.record["package"].encode()).hexdigest()[:2]
        raw = compact({"schema": 3, "records": records})
        sha = hashlib.sha256(raw).hexdigest()
        name = f"shards/{prefix}/{sha}.json"
        descriptor = {"path": name, "sha256": sha, "bytes": len(raw), "records": len(records)}
        index = compact({"schema": 4, "revision": 30, "sourceSha256": "f" * 64,
                         "recordCount": len(records), "buckets": {prefix: [descriptor]}})
        resources = {typed.BASE + "index.json": index,
                     typed.BASE + "index.sig": self.fx.key.sign(typed.DOMAIN + hashlib.sha256(index).digest()),
                     typed.BASE + name: raw}
        if issued is not None:
            from test_knowledge_freshness import publish
            publish(resources, typed.BASE, self.fx.key, issue=issued)
        def fetch(url, limit, etag=None):
            if url not in resources:
                raise FileNotFoundError(url)
            self.assertLessEqual(len(resources[url]), limit)
            return resources[url], None
        self.assertTrue(typed.refresh(self.fx.root, fetch))
        return descriptor, raw, prefix

    def lookup(self):
        return batch.lookup_batch(self.fx.root, [query()], project_path=str(self.project))

    def test_unavailable_project_keeps_the_manager_check_in_batch_summary_and_detail(self):
        self.record["packageManagers"] = ["yarn"]
        self.record["applicability"]["predicates"].append(
            predicate("PACKAGE_MANAGER", id="manager", names=["yarn"], modes=["yarn-berry-pnp"]))
        self.publish()
        path = str(self.project / "missing")
        response = batch.lookup_batch(self.fx.root, [query(manager="yarn")], project_path=path)
        self.assertEqual("UNAVAILABLE", response["projectObservation"]["status"])
        row = response["results"][0]
        card = row["knowledge"][0]
        app = card["applicability"]
        self.assertEqual("UNKNOWN", app["status"])
        manager = app["predicateResults"][1]
        self.assertEqual("PROJECT_OBSERVATION_UNAVAILABLE", manager["reason"])
        check = manager["nextCheck"]
        for term in ("project_path", "package.json", "packageManager", "yarn.lock", "Classic", "Berry",
                     ".yarnrc.yml", "nodeLinker", "node-modules", "pnp"):
            self.assertIn(term, check)
        self.assertEqual(check, app["nextProjectCheck"])
        self.assertEqual(check, batch._summary(card)["applicability"]["nextProjectCheck"])
        detail = evidence.lookup_evidence(self.fx.root, **row["evidenceRequest"], project_path=path)
        self.assertEqual(check, detail["knowledge"][0]["nextProjectCheck"])

    def test_new_reader_prefers_typed_and_legacy_reader_keeps_original_bytes(self):
        before = (self.fx.root / batch.signed.DB).read_bytes()
        self.publish()
        with patch("socket.getaddrinfo", side_effect=AssertionError("Offline")):
            response = self.lookup()
            old = batch.signed.lookup(self.fx.root, "react-dom", "18.2.0", "18.3.1")
        self.assertEqual(4, response["snapshotSchema"])
        self.assertEqual("APPLICABLE", response["results"][0]["knowledge"][0]["applicability"]["status"])
        self.assertEqual(before, (self.fx.root / batch.signed.DB).read_bytes())
        self.assertTrue(old)
        self.assertNotIn("predicateContract", old["knowledge"][0])
        self.assertNotIn("_projectPath", response["projectObservation"])

    def test_pnpm_manager_declaration_is_observed_only_for_typed_advisory_applicability(self):
        from deploom_mcp.project_capabilities import get_project_capabilities

        request = query(manager="pnpm")
        lock = self.project / "pnpm-lock.yaml"
        lock.write_text("lockfileVersion: '9.0'\nimporters:\n  .: {}\n")
        rival = self.project / "package-lock.json"
        rival.unlink()
        manifest = self.project / "package.json"
        manifest.write_text('{"packageManager":"pnpm@10.14.0"}')
        legacy = batch.lookup_batch(self.fx.root, [request], project_path=str(self.project))
        self.assertEqual(2, legacy["snapshotSchema"])
        self.assertEqual("unsupported-manager", legacy["projectObservation"]["reason"])
        self.record["packageManagers"] = ["pnpm"]
        self.record["applicability"]["predicates"] = [
            predicate("PACKAGE_MANAGER", names=["pnpm"], modes=["pnpm"], range="10.14.0", coverage="PARTIAL"),
            {**predicate("WORKSPACE", mode="STANDALONE"), "id": "workspace-context"},
            {**predicate("PEER_VERSION", package="react", range="18.3.1", state="ANY"), "id": "locked-peer"},
        ]
        self.publish()
        cases = (("pnpm@10.14.0", False, "APPLICABLE", "UNKNOWN"),
                 ("pnpm@10.0.0", False, "NOT_APPLICABLE", "NOT_APPLICABLE"),
                 (None, False, "UNKNOWN", "UNKNOWN"),
                 ("npm@11.19.0", False, "UNKNOWN", "UNKNOWN"),
                 ("pnpm@10.14.0", True, "UNKNOWN", "UNKNOWN"))
        for declared, ambiguous, expected_rule, expected_card in cases:
            with self.subTest(declared=declared, ambiguous=ambiguous):
                inputs = {"name": "recipient", "dependencies": {"react": "18.3.1"},
                          "scripts": {"preinstall": "node local-canary.cjs"}}
                if declared:
                    inputs["packageManager"] = declared
                manifest.write_text(json.dumps(inputs))
                if ambiguous:
                    rival.write_text('{"lockfileVersion":3}')
                before = {p.name: p.read_bytes() for p in self.project.iterdir()}
                with (patch("subprocess.Popen", side_effect=AssertionError("No project code")),
                      patch("socket.getaddrinfo", side_effect=AssertionError("No network")),
                      patch("deploom_mcp.migration_usage.inspect_usage", side_effect=AssertionError("No syntax scan"))):
                    result = batch.lookup_batch(self.fx.root, [request], project_path=str(self.project))
                    row = result["results"][0]
                    detail = evidence.lookup_evidence(self.fx.root, **row["evidenceRequest"],
                        record_id=self.record["id"], project_path=str(self.project))
                app = row["knowledge"][0]["applicability"]
                self.assertEqual(app, detail["knowledge"][0]["applicability"])
                self.assertEqual(result["projectObservation"], detail["projectObservation"])
                self.assertEqual("ADVISORY_ONLY", result["authority"])
                self.assertEqual(expected_card, app["status"])
                self.assertEqual([expected_rule, "UNKNOWN", "UNKNOWN"],
                                 [rule["status"] for rule in app["predicateResults"]])
                self.assertTrue(app["requiresProjectVerification"])
                self.assertIn("PARTIAL_NARRATIVE_COVERAGE", {row.get("reason") for row in app["unknownConditions"]})
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.project.iterdir()})
                capabilities = get_project_capabilities(str(self.project))
                self.assertEqual("unsupported-manager", capabilities["error"]["code"])
                self.assertFalse(capabilities["executionReady"])
                if expected_rule != "UNKNOWN":
                    observed = result["projectObservation"]
                    self.assertEqual("LOCAL_PNPM_DECLARATION", observed["managerBasis"])
                    self.assertEqual(declared.split("@")[1], observed["managerVersion"])
                    self.assertNotIn("workspaceMode", observed)
                    self.assertNotIn("local-canary.cjs", json.dumps(result))

    def test_pnpm_declaration_rejects_external_workspace_links_and_stale_bytes(self):
        from deploom_mcp import knowledge_observations as observed, workspace_inventory
        from deploom_mcp.knowledge_recommendations import project_observation

        (self.project / "package-lock.json").unlink()
        (self.project / "package.json").write_text('{"packageManager":"pnpm@10.14.0"}')
        lock = self.project / "pnpm-lock.yaml"
        valid = "lockfileVersion: '9.0'\nimporters:\n  .: {}\n"
        lock.write_text(valid)
        rule = predicate("PACKAGE_MANAGER", names=["pnpm"], range="10.14.0")
        outside = self.project.parent / "outside"
        outside.mkdir()
        outside_lock = outside / "pnpm-lock.yaml"
        outside_lock.write_text(valid)
        base = project_observation(str(self.project))
        actual_open = workspace_inventory.open_bound_file

        def open_only_selected(path, parent):
            self.assertEqual(self.project, path.parent)
            self.assertEqual(self.project, parent.path)
            self.assertFalse(path.is_symlink())
            return actual_open(path, parent)

        with (patch.object(workspace_inventory, "open_bound_file", side_effect=open_only_selected),
              patch.object(os, "system", side_effect=AssertionError("No executable YAML tags"))):
            config = self.project / "pnpm-workspace.yaml"
            config.write_text("packages: ['../outside']\n")
            self.assertEqual(base, observed.enrich(base, str(self.project), [rule]))
            config.unlink()
            for suspicious in (valid + "  ../outside: {}\n", valid + "  .: {}\n",
                               "lockfileVersion: '9.0'\nimporters: !!python/object/apply:os.system ['external-canary']\n"):
                lock.write_text(suspicious)
                self.assertEqual(base, observed.enrich(base, str(self.project), [rule]))
            lock.write_text(valid)
            read_bytes = observed._read_bytes
            lock_reads = 0

            def change_after_first_read(path, *args, **kwargs):
                nonlocal lock_reads
                if path == lock:
                    lock_reads += 1
                    if lock_reads == 2:
                        lock.write_text(valid.replace("9.0", "8.0"))
                return read_bytes(path, *args, **kwargs)

            with patch.object(observed, "_read_bytes", side_effect=change_after_first_read):
                self.assertEqual(base, observed.enrich(base, str(self.project), [rule]))
            self.assertEqual(2, lock_reads)
            lock.unlink()
            try:
                lock.symlink_to(outside_lock)
            except OSError:
                # Windows hosts without link creation privilege still exercise reparse rejection.
                from types import SimpleNamespace
                stat_path = Path.lstat
                attributes = SimpleNamespace(st_mode=0o100644, st_file_attributes=0x400)
                with patch.object(Path, "lstat", lambda path: attributes if path == lock else stat_path(path)):
                    self.assertEqual(base, observed.enrich(base, str(self.project), [rule]))
            else:
                self.assertEqual(base, observed.enrich(base, str(self.project), [rule]))
        self.assertEqual(valid, outside_lock.read_text())

    def test_peer_predicate_abstains_when_nested_lock_slots_leave_owner_unbound(self):
        peer = "react-transition-group"
        self.record["applicability"]["predicates"] = [
            predicate("PEER_VERSION", package=peer, range="4.4.5", state="HELD", coverage="PARTIAL"),
            {**predicate("PEER_VERSION", package=peer, range="4.4.5", state="SELECTED"), "id": "selected-peer"},
            {**predicate("TOOLCHAIN_VERSION", package=peer, range="4.4.5", state="ANY"), "id": "any-version"},
        ]
        self.publish()
        manifest = {"name": "fixture", "version": "1.0.0", "dependencies": {peer: "4.4.5"}}
        (self.project / "package.json").write_text(json.dumps(manifest))
        cases = (
            ("2.9.0", "4.4.5", ["react-dom"], ["UNKNOWN"] * 3, "LOCKED_DEPENDENCY_OWNER_AMBIGUOUS"),
            ("4.4.5", "2.9.0", ["react-dom"], ["UNKNOWN"] * 3, "LOCKED_DEPENDENCY_OWNER_AMBIGUOUS"),
            ("4.4.5", "4.4.5", ["react-dom"], ["APPLICABLE", "NOT_APPLICABLE", "APPLICABLE"], None),
            ("4.4.5", "4.4.5", [peer, "react-dom"], ["UNKNOWN", "UNKNOWN", "APPLICABLE"],
             "DEPENDENCY_SELECTION_OWNER_UNOBSERVED"),
            ("4.4.5", None, [peer, "react-dom"], ["NOT_APPLICABLE", "APPLICABLE", "APPLICABLE"], None),
            ("2.9.0", None, ["react-dom"], ["NOT_APPLICABLE"] * 3, None),
            ("4.4.5", "2.9.0", None, ["UNKNOWN"] * 3, "SELECTION_CONTEXT_UNAVAILABLE"),
        )
        for direct, nested, selected, expected, reason in cases:
            with self.subTest(direct=direct, nested=nested, selected=selected):
                entries = {"": manifest, f"node_modules/{peer}": {"version": direct}}
                if nested is not None:
                    entries["node_modules/consumer"] = {"version": "1.0.0", "dependencies": {peer: nested}}
                    entries[f"node_modules/consumer/node_modules/{peer}"] = {"version": nested}
                (self.project / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": entries}))
                answer = batch.lookup_batch(self.fx.root, [query()], project_path=str(self.project), _selected_packages=selected)
                self.assertNotIn("_ambiguousDependencySelections", answer["projectObservation"])
                card = answer["results"][0]["knowledge"][0]
                app = card["applicability"]
                checks = app["predicateResults"]
                self.assertEqual(expected, [check["status"] for check in checks])
                self.assertTrue(app["requiresProjectVerification"])
                if reason is not None:
                    self.assertEqual(reason, checks[0]["reason"])
                    self.assertEqual([], checks[0]["observations"])
                    self.assertEqual("UNKNOWN", app["status"])

    def test_workspace_owner_ambiguity_even_with_shared_hoisted_slot(self):
        from deploom_mcp.knowledge_observations import enrich
        from deploom_mcp.knowledge_recommendations import project_observation

        peer = "@fixture/provider"
        root = {"name": "root", "version": "1.0.0", "workspaces": ["packages/*"], "dependencies": {peer: "^4.4.5"}}
        member = {"name": "@fixture/consumer", "version": "1.0.0", "dependencies": {peer: "^4.4.5"}}
        (self.project / "package.json").write_text(json.dumps(root))
        (self.project / "packages/consumer").mkdir(parents=True)
        (self.project / "packages/consumer/package.json").write_text(json.dumps(member))
        entries = {"": root, "packages/consumer": member, "node_modules/@fixture/consumer":
                   {"link": True, "resolved": "packages/consumer"}, f"node_modules/{peer}": {"version": "4.4.5"}}
        rule = predicate("PEER_VERSION", package=peer, range="^4.4.5", state="HELD")
        selected = [peer, "react-dom"]
        for local, status, reason in ((None, "UNKNOWN", "DEPENDENCY_SELECTION_OWNER_UNOBSERVED"),
                                      ("4.4.6", "UNKNOWN", "LOCKED_DEPENDENCY_OWNER_AMBIGUOUS")):
            with self.subTest(member_version=local):
                if local is not None:
                    entries[f"packages/consumer/node_modules/{peer}"] = {"version": local}
                (self.project / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": entries}))
                base = project_observation(str(self.project))
                self.assertEqual("NPM_WORKSPACES", base["workspaceKind"])
                observed = enrich(base, str(self.project), [rule], selected_packages=selected)
                received = predicates.evaluate(rule, observed, "react-dom")
                self.assertEqual((status, reason, []), (received["status"], received["reason"], received["observations"]))
                if local is None:
                    received = predicates.evaluate(dict(rule, state="ANY"), observed, "react-dom")
                    self.assertEqual("APPLICABLE", received["status"])
                    self.assertEqual({".", "packages/consumer"}, {row["workspace"] for row in received["observations"]})

    def test_signed_predicates_cannot_be_substituted_and_legacy_rejects_new_schema(self):
        desc, raw, prefix = self.publish()
        with self.assertRaises(ValueError):
            batch.signed.verified_shard(raw, desc, prefix)
        with closing(sqlite3.connect(self.fx.root / typed.DB)) as db, db:
            db.execute("UPDATE shard SET data=?", (raw.replace(b'STANDALONE', b'WORKSPACE'),))
        response = self.lookup()
        self.assertTrue(all(not card.get("predicateContract") for row in response["results"] for card in row["knowledge"]))

    def test_unobserved_recipient_retains_typed_edition_and_manager_uncertainty(self):
        self.publish()
        for path in (None, {"invalid": "path"}, str(self.project / "absent")):
            with self.subTest(path_requested=bool(path)):
                response = batch.lookup_batch(self.fx.root, [query()], project_path=path)
                self.assertEqual(4, response["snapshotSchema"])
                row = response["results"][0]
                card = row["knowledge"][0]
                self.assertEqual("UNKNOWN", card["applicability"]["status"])
                self.assertIn("PROJECT_MANAGER_NOT_OBSERVED",
                              {item.get("reason") for item in card["applicability"]["unknownConditions"]})
                detailed = evidence.lookup_evidence(self.fx.root, **row["evidenceRequest"], project_path=path)
                self.assertEqual(card["applicability"], detailed["knowledge"][0]["applicability"])

    def test_different_predicates_do_not_group_and_unknown_survives_summary(self):
        unknown = copy.deepcopy(self.record)
        unknown["id"] += "-browser"
        unknown["applicability"]["predicates"] = [predicate("BROWSER", engines=["firefox"])]
        negative = copy.deepcopy(self.record)
        negative["id"] += "-workspace"
        negative["applicability"]["predicates"] = [predicate("WORKSPACE", mode="WORKSPACE")]
        negative["evidenceScope"]["level"] = "fixture-behavior"
        self.assertEqual(3, len({recommendation_id(row) for row in (self.record, unknown, negative)}))
        self.publish([self.record, unknown, negative])
        response = self.lookup()
        cards = response["results"][0]["knowledge"]
        self.assertEqual(["APPLICABLE", "NOT_APPLICABLE", "UNKNOWN"],
                         [card["applicability"]["status"] for card in cards])
        for card in cards:
            summary = batch._summary(card)
            self.assertEqual(card["applicability"]["status"], summary["applicability"]["status"])
            if card["applicability"]["status"] == "UNKNOWN":
                self.assertIn("BROWSER_UNOBSERVED", summary["applicability"]["unknownReasons"])
                self.assertTrue(summary["applicability"]["nextProjectCheck"])
        pin = response["results"][0]["evidenceRequest"]
        details = evidence.lookup_evidence(self.fx.root, **pin, project_path=str(self.project))
        self.assertEqual([card["applicability"] for card in cards], [card["applicability"] for card in details["knowledge"]])
        rejected_only = evidence.lookup_evidence(self.fx.root, **pin, project_path=str(self.project),
                                                 record_id=negative["id"])
        self.assertEqual(details["diagnostic"], rejected_only["diagnostic"])
        response_for_compaction = copy.deepcopy(response)
        response_for_compaction["results"][0]["knowledge"] = [
            card for card in cards if card["applicability"]["status"] == "UNKNOWN"]
        compressed = batch.compact_tool_payload(response_for_compaction,
            lambda value: all("predicateContract" not in card for row in value.get("results", [])
                              for card in row["knowledge"]))
        card = next(card for card in compressed["results"][0]["knowledge"]
                    if card["applicability"]["status"] == "UNKNOWN")
        unknown = compressed["unknownConditions"][card["applicability"]["unknownSet"]]
        self.assertIn("BROWSER_UNOBSERVED", unknown["reasons"])
        self.assertTrue(unknown["nextProjectCheck"])

    def test_expired_typed_window_cannot_fall_back_to_timeless_legacy_or_old_pin(self):
        from deploom_mcp import knowledge_freshness as lifetime
        now = 1_795_000_000
        old_pin = self.lookup()["results"][0]["evidenceRequest"]
        with patch("deploom_mcp.shared_records_v2.time.time", return_value=now) as clock:
            self.publish(issued=now)
            current = self.lookup()
            self.assertEqual((4, "FRESH"), (current["snapshotSchema"], current["freshness"]))
            new_pin = current["results"][0]["evidenceRequest"]
            clock.return_value = now + lifetime.AGE
            response = self.lookup()
            self.assertEqual(lifetime.EXPIRED, response["reason"])
            self.assertEqual([], response["results"][0]["knowledge"])
            for pin in (old_pin, new_pin):
                refused = evidence.lookup_evidence(self.fx.root, **pin, project_path=str(self.project))
                self.assertEqual(lifetime.EXPIRED, refused["reason"])
                self.assertEqual([], refused["knowledge"])

    def test_typed_condition_indices_preserve_narrative_order_in_identity(self):
        self.record["conditions"] = ["Requires a workspace", "Requires a standalone project"]
        second = copy.deepcopy(self.record)
        second["conditions"].reverse()
        self.assertNotEqual(recommendation_id(self.record), recommendation_id(second))

    def test_partial_static_match_retains_unknown_remainder_in_plan_group_and_compact_output(self):
        from deploom_mcp.workspace_impact import build_project_impact
        original = recommendation_id(self.record)
        self.record["applicability"]["predicates"][0]["coverage"] = "PARTIAL"
        self.assertNotEqual(original, recommendation_id(self.record))
        duplicate = copy.deepcopy(self.record)
        duplicate["id"] += "-second"
        self.publish([self.record, duplicate])
        response = self.lookup()
        row = response["results"][0]
        self.assertEqual((1, 2), (row["matchingCount"], row["matchingRecordCount"]))
        card = row["knowledge"][0]
        evaluation = card["applicability"]
        self.assertEqual("APPLICABLE", evaluation["predicateResults"][0]["status"])
        self.assertEqual("UNKNOWN", evaluation["status"])
        self.assertEqual("PARTIAL_NARRATIVE_COVERAGE", evaluation["unknownConditions"][0]["reason"])
        self.assertIn("condition 1", evaluation["nextProjectCheck"])
        compacted = batch.compact_tool_payload(response,
            lambda value: all("predicateContract" not in item for r in value["results"] for item in r["knowledge"]))
        self.assertIn("PARTIAL_NARRATIVE_COVERAGE", compacted["unknownConditions"][0]["reasons"])
        target = {"declaration": [".", "dependencies", "react-dom"],
                  "baselineLock": ["unused", "18.2.0"], "selectedVersion": "18.3.1"}
        with patch("deploom_mcp.workspace_impact.knowledge_directory", return_value=self.fx.root):
            result = build_project_impact(self.project, [target], ["."], "a" * 64)
        planned = result["transitions"][0]["evidence"]["signedKnowledge"]["records"][0]
        self.assertEqual("UNKNOWN", planned["recipientApplicability"])
        self.assertEqual(evaluation["unknownConditions"], planned["applicability"]["unknownConditions"])

    def test_real_plan_preserves_positive_negative_and_explicit_unknown(self):
        from deploom_mcp.workspace_impact import build_project_impact
        target = {"declaration": [".", "dependencies", "react-dom"],
                  "baselineLock": ["unused", "18.2.0"], "selectedVersion": "18.3.1"}
        cases = (("APPLICABLE", predicate("WORKSPACE", mode="STANDALONE")),
                 ("NOT_APPLICABLE", predicate("WORKSPACE", mode="WORKSPACE")),
                 ("UNKNOWN", predicate("BROWSER", engines=["firefox"])))
        for expected, rule in cases:
            with self.subTest(expected=expected):
                # Each separate signed fixture has independent rollback history.
                (self.fx.root / typed.DB).unlink(missing_ok=True)
                self.record["applicability"]["predicates"] = [rule]
                self.publish()
                with patch("deploom_mcp.workspace_impact.knowledge_directory", return_value=self.fx.root):
                    result = build_project_impact(self.project, [target], ["."], "a" * 64)
                card = result["transitions"][0]["evidence"]["signedKnowledge"]["records"][0]
                self.assertEqual(expected, card["recipientApplicability"])
                if expected == "UNKNOWN":
                    self.assertEqual("BROWSER_UNOBSERVED", card["applicability"]["predicateResults"][0]["reason"])


HOST_PARSER = Path(os.environ.get("DEPLOOM_MCP_TYPESCRIPT_PATH", "/parser-unconfigured"))


@unittest.skipUnless(HOST_PARSER.is_file(), "requires configured pinned TypeScript 6.0.3")
class PinnedAPICallTests(unittest.TestCase):
    def parse(self, source, extras=()):
        from deploom_mcp import migration_usage
        with tempfile.TemporaryDirectory() as temp:
            payload = Path(temp) / "input.json"
            payload.write_text(json.dumps({"packages": ["react-dom"], "files": [
                {"path": "src/main.ts", "text": source, "configKeys": {}}, *extras]}))
            raw = subprocess.check_output(["node", str(Path(migration_usage.__file__).with_suffix(".cjs")),
                                           str(HOST_PARSER), str(payload)], timeout=15)
        return json.loads(raw)

    def test_calls_are_bound_to_imports_not_same_named_shadowed_functions(self):
        positive = self.parse("import {render as mount} from 'react-dom'; mount(null); function f(mount: any){mount(null)}")
        calls = [row for row in positive["observations"] if row["form"] == "API_CALL"]
        self.assertEqual(1, len(calls))
        self.assertEqual(["render"], calls[0]["knownImportedSymbols"])
        self.assertFalse(calls[0]["executionOrUseProven"])
        self.assertFalse(self.parse("import {render} from 'react-dom'; const other=1;")["observations"][-1]["form"] == "API_CALL")
        mutated = self.parse("import {render} from 'react-dom'; render = other; render(null);")
        self.assertFalse(any(row["form"] == "API_CALL" for row in mutated["observations"]))

    def test_unresolved_alias_and_dynamic_load_coverage_is_explicit(self):
        result = self.parse("import(target);", [{"path": "tsconfig.json", "text": '{"compilerOptions":{"paths":{"alias":["src/*"]}}}', "configKeys": {}}])
        self.assertEqual(1, result["unresolvedAliases"])
        self.assertEqual(1, result["dynamicLoads"])
