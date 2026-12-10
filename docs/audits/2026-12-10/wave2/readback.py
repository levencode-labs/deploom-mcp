"""Read back a candidate sdist, local wheel, installation and separately installed Skill.

Run with the isolated candidate Python and -I outside the checkout. No requests.
"""
from argparse import ArgumentParser
from hashlib import sha256
from importlib.metadata import distribution
import json
from pathlib import Path
import sys
import tarfile
from tempfile import TemporaryDirectory
import zipfile

from deploom_mcp.distribution import release_manifest_path, resolve_core_dir, skill_root
from deploom_mcp.installed_diagnostics import get_installed_state


def digest(b):
    return sha256(b).hexdigest()


def evidence(root, installed):
    manifest_bytes = (root / "release-manifest.json").read_bytes()
    release = json.loads(manifest_bytes)
    dist = distribution("deploom-mcp")
    assert sys.flags.isolated and __debug__ and not Path.cwd().is_relative_to(root)
    assert release["mcpVersion"] == dist.version == "0.2.36"
    revision = "d9f6e149994c9587fe4c375d9e801008bf93e69d"
    assert release["core"]["revision"] == revision
    wheel = root / "dist" / "deploom_mcp-0.2.36-py3-none-any.whl"
    source = root / "dist" / "deploom_mcp-0.2.36.tar.gz"
    package = Path(dist.locate_file("deploom_mcp")).resolve()
    assert package.parent.name == "site-packages" and not package.is_relative_to(root)
    assert resolve_core_dir().resolve() == package / "_core"
    assert skill_root().resolve() == package / "resources/skills/deploom-upgrade"
    assert release_manifest_path().read_bytes() == manifest_bytes
    assert json.loads(dist.read_text("direct_url.json"))["archive_info"]["hashes"]["sha256"] == digest(wheel.read_bytes())
    skills = "skills/deploom-upgrade/"
    contract = json.loads((root / skills / "contract.json").read_bytes())
    receipt = json.loads((installed / ".deploom-skill-install.json").read_bytes())
    assert receipt["installedVerification"] == "BYTE_IDENTICAL"
    assert receipt["loadedVerification"] == "NOT_OBSERVED"
    assert receipt["contractVersion"] == contract["contractVersion"] == release["skill"]["contractVersion"] == "2.0.34"
    assert receipt["bundleSha256"] == contract["bundleSha256"] == release["skill"]["bundleSha256"]
    with zipfile.ZipFile(wheel) as archive, tarfile.open(source) as sdist:
        prefix = "deploom_mcp-0.2.36/"
        payload = [name for name in archive.namelist() if name.startswith("deploom_mcp/") and not name.endswith("/")]
        assert len(set(payload)) == len(payload) > 0
        for name in payload:
            assert Path(dist.locate_file(name)).read_bytes() == archive.read(name)
        def same(src, dst, expected):
            data = (root / src).read_bytes()
            assert digest(data) == expected
            assert sdist.extractfile(prefix + src).read() == data
            assert archive.read("deploom_mcp/" + dst) == data
        same("release-manifest.json", "resources/release-manifest.json", digest(manifest_bytes))
        assert sdist.extractfile(prefix + "scripts/smoke_wheel.py").read() == (root / "scripts/smoke_wheel.py").read_bytes()
        core = release["core"]["files"]
        assert set(name.removeprefix("deploom_mcp/_core/") for name in payload if name.startswith("deploom_mcp/_core/")) == set(core)
        for name, expected in core.items():
            same("upstream/deploom/" + name, "_core/" + name, expected)
        skill_files = {**contract["files"], "contract.json": release["skillManifestSha256"]}
        for name, expected in skill_files.items():
            same(skills + name, "resources/" + skills + name, expected)
            assert digest((installed / name).read_bytes()) == expected
    with TemporaryDirectory() as folder:
        state = Path(folder)
        runtime = get_installed_state(osv_root=state / "osv", records_root=state / "records",
                                      expected_mcp_version=dist.version, expected_core_revision=revision)["runtime"]
        assert runtime["expectedPins"] == {"mcp": "MATCH", "core": "MATCH"}
        assert runtime["status"] == "READY" and runtime["loadingSource"] == "INSTALLED_WHEEL"
        assert runtime["coreIntegrity"] == runtime["skill"]["status"] == "MATCHES_RELEASE_INVENTORY"
        assert runtime["skill"]["loadedByClient"] == "NOT_OBSERVED"
        assert runtime["sourceIdentity"]["publication"] == "NOT_CHECKED"
        assert runtime["sourceIdentity"]["archiveSha256"] == digest(wheel.read_bytes())
        assert list(state.iterdir()) == []
    return {"scope": "LOCAL_CANDIDATE_READBACK", "result": "PASS", "python": sys.version.split()[0],
            "mcp": dist.version, "coreRevision": revision, "coreInventorySha256": release["core"]["contentSha256"],
            "verifiedCoreFiles": len(core), "skill": runtime["skill"], "verifiedInstalledSkillFilesIncludingManifest": len(skill_files),
            "verifiedPackageFiles": len(payload), "diagnostics": runtime["status"], "sourceIdentity": runtime["sourceIdentity"],
            "assets": {p.name: {"sha256": digest(p.read_bytes()), "bytes": p.stat().st_size} for p in (source, wheel)}}


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("installed_skill", type=Path)
    a = parser.parse_args()
    print(json.dumps(evidence(a.checkout.resolve(), a.installed_skill.resolve()), indent=2, sort_keys=True))
