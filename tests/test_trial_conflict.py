"""Resolver messages are bounded diagnostics. Alternatives still need an independent trial."""
import json
from subprocess import CompletedProcess
from unittest import TestCase
from unittest.mock import patch

from deploom_mcp.trial_conflict import explain, missing_metadata
from deploom_mcp.workspace_replan import replan
from test_replan_discovery import packument, published
import test_workspace_trial as fixtures


def log(body):
    return "".join("npm error " + line + "\n" for line in body.splitlines())


PRIMARY = log("""code ERESOLVE
Found: other@1.0.0
node_modules/other
  other@"1.0.0" from the root project
Could not resolve dependency:
other@"^1.1.0" from plugin@1.0.0-beta.3
node_modules/plugin
  plugin@"1.0.0-beta.3" from the root project""")
BRANCH = log("""Conflicting peer dependency: lint@2.2.0
node_modules/lint
  peer lint@"^2.1.0" from @org/types@3.0.0
  node_modules/@org/types
    peerOptional @org/types@"^2 || ^3" from other@1.2.0
    node_modules/other
      other@"^1.1.0" from plugin@1.0.0-beta.3
      node_modules/plugin
        plugin@"1.0.0-beta.3" from the root project""")
MISS = log(f"""code ENOTCACHED
request to {fixtures.REGISTRY}/@org%2ftypes failed: cache mode is 'only-if-cached' but no cached response is available.""")


class ConflictTests(TestCase):
    def setUp(self):
        fx = self.fx = fixtures.TrialTests()
        self.addCleanup(fx.doCleanups)
        fx.setUp()
        fx.req["scope"] = fx.req["scope"][:1]
        fx.root["dependencies"]["plugin"] = "1.0.0-beta.3"
        rows = fx.base["packages"]
        del rows[fx.child]
        rows["node_modules/plugin"] = fixtures.package("plugin", "1.0.0-beta.3", dependencies={"other": "^1.1.0"})
        rows["node_modules/plugin/node_modules/other"] = fixtures.package("other", "1.2.0")
        self.manifest = {"dependencies": {**fx.root["dependencies"], "lint": "2.0.0"}}
        self.run = self.enterContext(patch("verification_process_supervisor.run_supervised"))
        self.run.return_value = CompletedProcess([], 1, stdout=PRIMARY + BRANCH + "private detail\n")

    def test_trial_links_the_rejected_branch_without_claiming_an_install(self):
        result = self.fx.review(True)
        self.assertEqual(result["reason"], "TRIAL_NPM_ERESOLVE", result)
        self.assertEqual(result["installation"], "NOT_RUN")
        self.assertFalse(result["applyAuthorized"] or result["executionReady"])
        self.assertNotIn("private detail", str(result))
        chain = result["conflictChain"]
        self.assertEqual(chain["authority"], "DIAGNOSTIC_ONLY")
        self.assertEqual(chain["requirements"][0]["kind"], "dependency")
        peer = chain["peerConflict"]
        self.assertEqual((peer["requested"], peer["npmCandidate"]), ("2.0.0", "2.2.0"))
        self.assertEqual([e["kind"] for e in peer["requirements"]], ["peerOptional", "peer"])

    def test_disconnected_stale_or_ambiguous_evidence_is_not_a_chain(self):
        for text in (PRIMARY * 2, PRIMARY + "x" * 65536, PRIMARY.replace("1.0.0-beta.3", "1.0.0"),
                     PRIMARY.replace("^1.1.0", "^1.0.0"), PRIMARY.replace("node_modules/plugin", "secret"),
                     PRIMARY.replace('other@"^', 'fake@"^'), PRIMARY.replace('^1.1.0', 'file:/secret')):
            self.assertIsNone(explain(text, self.manifest))
        for branch in (BRANCH * 2, BRANCH.replace("^2 || ^3", "^2"), BRANCH.replace("^2.1.0", "^2.0.0"),
                       BRANCH.replace("1.2.0", "1.0.0"), BRANCH.replace("1.1.0", "1.1.1"),
                       BRANCH.replace("plugin@", "different@")):
            self.assertNotIn("peerConflict", explain(PRIMARY + branch, self.manifest))

    def test_intermediate_dependency_rejoins_the_found_peer(self):
        text = log("""code ERESOLVE
Found: lint@2.0.0
node_modules/lint
  lint@"2.0.0" from the root project
Could not resolve dependency:
@org/adapter@"1.1.1" from other@1.0.0
node_modules/other
  other@"1.0.0" from the root project
Conflicting peer dependency: lint@1.9.0
node_modules/lint
  peer lint@"^1" from @org/adapter@1.1.1
  node_modules/@org/adapter
    @org/adapter@"1.1.1" from other@1.0.0
    node_modules/other
      other@"1.0.0" from the root project""")
        chain = explain(text, self.manifest)
        self.assertEqual([e["name"] for e in chain["requirements"]], ["@org/adapter", "lint"])
        self.assertNotIn("peerConflict", chain)
        for bad in (text.replace("^1", "^2"), text.replace("adapter@1.1.1", "adapter@1.1.2"),
                    text.replace('adapter@"1.1.1"', 'adapter@"^1"', 1),
                    text.replace("lint@1.9.0", "lint@2.1.0"), text.split("Conflicting peer")[0]):
            self.assertIsNone(explain(bad, self.manifest))

    def test_unknown_provider_is_not_a_proven_range_conflict(self):
        text = log("""code ERESOLVE
Found: renderer@undefined
node_modules/renderer
  renderer@"5.6.0" from other@1.0.0
  node_modules/other
    other@"1.0.0" from the root project
Could not resolve dependency:
peer renderer@"^5.2" from adapter@1.0.0
node_modules/adapter
  adapter@"1.0.0" from other@1.0.0
  node_modules/other
    other@"1.0.0" from the root project""")
        self.run.return_value = CompletedProcess([], 1, stdout=text)
        report = self.fx.review(True)
        self.assertEqual(report["nextAction"], "CHECK_PROVIDER_VERSION")
        chain = report["conflictChain"]
        self.assertIsNone(chain["found"]["version"])
        self.assertEqual(chain["status"], "PROVIDER_VERSION_UNKNOWN")
        self.assertEqual(len(chain["requirements"]), 2)
        self.assertNotIn("peerConflict", chain)
        self.assertIsNone(explain(text.replace('renderer@"5.6', 'different@"5.6'), self.manifest))

    def test_direct_peer_and_stale_request(self):
        text = PRIMARY.replace('other@"^', 'peer other@"^').replace("npm error ", "npm ERR! ")
        self.assertEqual(explain(text, self.manifest)["requirements"][0]["kind"], "peer")

        def change(*args, **kwargs):
            self.fx.request.write_text("{}")
            return CompletedProcess([], 1, stdout=text)

        self.run.side_effect = change
        result = self.fx.review(True)
        self.assertEqual(result["reason"], "TRIAL_INPUT_CHANGED")
        self.assertNotIn("conflictChain", result)

    def test_cache_error_only_names_a_packument_on_the_bound_registry(self):
        for bad in (MISS * 2, MISS + log("code ERESOLVE"), MISS.replace("org%2f", "org%2e"),
                    MISS.replace("types ", "types?secret "),
                    MISS.replace("types ", "types/-/types.tgz "), MISS.replace("npmjs", "secret")):
            self.assertIsNone(missing_metadata(bad, fixtures.REGISTRY + "/"))
        self.run.return_value = CompletedProcess([], 1, stdout=MISS)
        result = self.fx.review(True)
        self.assertEqual(result["reason"], "TRIAL_NPM_ENOTCACHED")
        self.assertEqual(result["cacheMiss"], {"name": "@org/types", "kind": "REGISTRY_METADATA"})
        self.assertNotIn(fixtures.REGISTRY, str(result))

    def test_related_follows_one_corroborated_provider_within_budget(self):
        fx = self.fx
        fx.review(True)
        provider = published("other", "1.2.0", peerDependencies={"@org/types": "^2 || ^3"},
                             peerDependenciesMeta={"@org/types": {"optional": True}})
        packument(fx.cache, "other", {"1.2.0": provider})
        types = published("@org/types", "3.0.0", peerDependencies={"lint": "^2.1.0"})
        types["dist"]["tarball"] = fixtures.REGISTRY + "/@org/types/-/types-3.0.0.tgz"
        packument(fx.cache, "@org/types", {"3.0.0": types})
        self.run.reset_mock()
        self.run.side_effect = [self.run.return_value, CompletedProcess([], 1, stdout=MISS)]
        result = replan(fx.project, fx.request, fx.cache, (), discover_related=True)
        self.assertEqual(self.run.call_count, 2, result)
        original, revised = result["attempts"]
        self.assertEqual(original["request"], fx.req)
        self.assertIn("peerConflict", original["conflictChain"])
        self.assertEqual(revised["additionalTargets"], ["other"])
        self.assertEqual(revised["cacheMiss"]["name"], "@org/types")
        self.assertEqual(result["discovery"]["options"][0]["kind"], "NPM_CONFLICT_PROVIDER")
        self.assertFalse(result["applyAuthorized"] or result["preferredRequestDigest"])
        self.run.side_effect = None
        for kwargs in ({"budget": 1, "discover_related": True}, {"discover_related": False},
                       {"exclude": [revised["requestDigest"]], "discover_related": True}):
            report = replan(fx.project, fx.request, fx.cache, (), **kwargs)
            self.assertEqual(len(report["attempts"]), 1)
            self.assertEqual(report["domainExhausted"], "budget" not in kwargs)
        packument(fx.cache, "other", {"1.2.0": published("other", "1.2.0")})
        self.assertEqual(len(replan(fx.project, fx.request, fx.cache, (), discover_related=True)["attempts"]), 1)
        packument(fx.cache, "other", {"1.2.0": {**provider, "peerDependenciesMeta": {}}})
        self.assertEqual(len(replan(fx.project, fx.request, fx.cache, (), discover_related=True)["attempts"]), 1)
        packument(fx.cache, "other", {"1.2.0": provider})
        from deploom_mcp.workspace_replan_discovery import RelatedDiscovery

        packages = fx.base["packages"]
        discovery = RelatedDiscovery(fx.cache, fixtures.REGISTRY, packages)
        self.assertIsNone(discovery.conflict_provider(original["conflictChain"], packages, {"widget": ["2.0.0"]},
                                                      {"widget": {"exactTarget": "2.0.0"}}, 0))
        fx.base["packages"]["node_modules/plugin"]["dependencies"]["other"] = "^1.0.0"
        (fx.project / "package-lock.json").write_text(json.dumps(fx.base))
        self.assertEqual(len(replan(fx.project, fx.request, fx.cache, (), discover_related=True)["attempts"]), 1)
