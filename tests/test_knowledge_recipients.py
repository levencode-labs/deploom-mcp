"""Signed local controls. No project code, registry, credentials or network."""
import copy
import json
import unittest
from unittest.mock import patch

from deploom_mcp import shared_knowledge_batch as batch
from deploom_mcp import shared_knowledge_evidence as detail
from test_knowledge_predicates import SignedTypedKnowledgeTests as _Fixture
from test_knowledge_predicates import predicate, query, syntax

PROFILES = {
    "npm": ("npm", "11.19.0"),
    "pnpm": ("pnpm", "10.14.0"),
    "yarn-classic": ("yarn", "1.22.22"),
    "yarn-berry-node-modules": ("yarn", "4.12.0"),
    "yarn-berry-pnp": ("yarn", "4.12.0"),
}


def controls(mode):
    manager, version = PROFILES[mode]
    yield "positive", None, "APPLICABLE"
    # 22 independent counterexamples per profile, 110 total.
    for alternative in sorted(set(PROFILES) - {mode}):
        yield "mode-" + alternative, (0, {"modes": [alternative]}), "NOT_APPLICABLE"
    for name in sorted({"npm", "pnpm", "yarn"} - {manager}):
        yield "manager-" + name, (0, {"names": [name]}), "NOT_APPLICABLE"
    for index, constraint in enumerate(("<" + version, ">" + version, "0.0.1", "99.x")):
        yield f"manager-version-{index}", (0, {"range": constraint}), "NOT_APPLICABLE"
    for index, constraint in enumerate(("<18", ">=19", "18.3.0", "18.2.x")):
        yield f"peer-{index}", (1, {"range": constraint}), "NOT_APPLICABLE"
    for index, constraint in enumerate((">=25", "<20", "24.22.2", "22.x")):
        yield f"node-{index}", (2, {"range": constraint}), "NOT_APPLICABLE"
    for version in ("17.0.2", "18.1.0", "18.2.1", "19.0.0"):
        yield "source-" + version, version, "NOT_APPLICABLE"
    for missing in ("node", "peer", "source", "manager-version"):
        yield "missing-" + missing, None, "UNKNOWN"
    if mode.startswith("yarn-berry-"):
        yield "missing-linker", None, "UNKNOWN"


def recipient(project, mode, source="18.2.0", missing=None):
    manager, version = PROFILES[mode]
    dependencies = {"react-dom": source, "react": "18.3.1"}
    if missing == "missing-peer":
        dependencies.pop("react")
    if missing == "missing-source":
        dependencies.pop("react-dom")
    manifest = {"name": "recipient", "version": "1.0.0", "dependencies": dependencies}
    if missing != "missing-manager-version":
        manifest["packageManager"] = f"{manager}@{version}"
    for path in project.iterdir():
        path.unlink()
    (project / "package.json").write_text(json.dumps(manifest))
    if manager == "npm":
        packages = {"": manifest, **{"node_modules/" + name: {"version": v} for name, v in dependencies.items()}}
        (project / "package-lock.json").write_text(json.dumps({"lockfileVersion": 3, "packages": packages}))
    if manager == "pnpm":
        entries = {name: {"specifier": v, "version": v} for name, v in dependencies.items()}
        packages = {name + "@" + v: {} for name, v in dependencies.items()}
        (project / "pnpm-lock.yaml").write_text(json.dumps({
            "lockfileVersion": "9.0", "importers": {".": {"dependencies": entries}},
            "packages": packages, "snapshots": packages}))
    if mode == "yarn-classic":
        (project / "yarn.lock").write_text("# yarn lockfile v1\n\n" + "".join(
            f'{name}@{v}:\n  version "{v}"\n  resolved "https://registry.yarnpkg.com/{name}/-/{name}-{v}.tgz"\n\n'
            for name, v in dependencies.items()))
    if mode.startswith("yarn-berry-"):
        (project / "yarn.lock").write_text("__metadata:\n  version: 8\n\n" + "".join(
            f'"{name}@npm:{v}":\n  version: {v}\n  resolution: "{name}@npm:{v}"\n\n'
            for name, v in dependencies.items()))
        if missing != "missing-linker":
            linker = "pnp" if mode.endswith("-pnp") else "node-modules"
            (project / ".yarnrc.yml").write_text(f"nodeLinker: {linker}\n")


class SignedRecipientControls(unittest.TestCase):
    def setUp(self):
        self.fx = _Fixture()
        self.fx.setUp()
        self.addCleanup(self.fx.doCleanups)

    def run_control(self, mode, name, mutation):
        manager, version = PROFILES[mode]
        record = copy.deepcopy(self.fx.record)
        record["packageManagers"] = [manager]
        record["conditions"] = ["Selected manager profile", "Locked React peer", "Build Node version"]
        rules = record["applicability"]["predicates"] = [
            predicate("PACKAGE_MANAGER", names=[manager], modes=[mode], range=version),
            {**predicate("PEER_VERSION", package="react", state="ANY", range="18.3.1"),
             "id": "react-peer", "conditionIndex": 1},
            {**predicate("NODE_VERSION", range="24.22.3"), "id": "build-node", "conditionIndex": 2}]
        if isinstance(mutation, tuple):
            rules[mutation[0]].update(mutation[1])
        (self.fx.fx.root / batch.typed.DB).unlink(missing_ok=True)
        self.fx.publish([record])
        source = mutation if isinstance(mutation, str) else "18.2.0"
        recipient(self.fx.project, mode, source=source, missing=name)
        observed = syntax()
        if name == "missing-node":
            observed.pop("nodeVersion")
        with patch("socket.getaddrinfo", side_effect=AssertionError("Offline")):
            response = batch.lookup_batch(self.fx.fx.root, [query(manager=manager)],
                project_path=str(self.fx.project), _observed_syntax=observed)
        return response["results"][0]["knowledge"][0]["applicability"]

    def test_110_contradictions_and_22_missing_observations(self):
        counts = {"NOT_APPLICABLE": 0, "UNKNOWN": 0, "APPLICABLE": 0}
        for mode in PROFILES:
            for name, mutation, expected in controls(mode):
                counts[expected] += 1
                with self.subTest(mode=mode, case=name):
                    app = self.run_control(mode, name, mutation)
                    self.assertEqual(expected, app["status"])
                    self.assertTrue(app["nextProjectCheck"])
                    self.assertTrue(app["requiresProjectVerification"])
        self.assertEqual({"NOT_APPLICABLE": 110, "UNKNOWN": 22, "APPLICABLE": 5}, counts)


# Keep imported TestCase classes out of unittest discovery in this module.
def load_tests(loader, tests, pattern):
    return loader.loadTestsFromTestCase(SignedRecipientControls)
