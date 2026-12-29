"""Bounded npm cache evidence for ranking separately reviewed replan requests."""
from __future__ import annotations

import base64
from collections import defaultdict, deque
import hashlib
import json
from pathlib import Path
import re

from semantic_version import Version

from deploom_mcp.goal_contract import GoalContractError
from deploom_mcp.workspace_inventory import _pairs, _read_bytes
from deploom_mcp.workspace_lock_drift import _registry_artifact
from deploom_mcp.workspace_native_intent import _PACKAGE_NAME


_STABLE = re.compile(r"(?:0|[1-9][0-9]{0,5})(?:[.](?:0|[1-9][0-9]{0,14})){2}")
_DIRECT = ("dependencies", "devDependencies")
_LIMITS = {"packuments": 16, "packumentBytes": 16 * 1024 * 1024, "versionsPerPackument": 8192,
           "depth": 2, "edges": 128, "eligibleVersionsPerEdge": 128, "choicesPerEdge": 2,
           "newChoices": 12, "diagnostics": 32, "candidateRisks": 256}


def _packument_bytes(cache, registry, name):
    url = registry + name.replace("/", "%2f")
    key = "make-fetch-happen:request-cache:" + url
    bucket = hashlib.sha256(key.encode()).hexdigest()
    root = Path(cache.anchor)
    index = _read_bytes(cache / "index-v5" / bucket[:2] / bucket[2:4] / bucket[4:], 128 * 1024, root=root)
    entries = set()
    for line in index.splitlines():
        if not line:
            continue
        checksum, _, raw = line.partition(b"\t")
        # This is npm cacache's journal checksum. The body is bound by SHA-512.
        if hashlib.sha1(raw, usedforsecurity=False).hexdigest().encode() != checksum:
            raise ValueError
        row = json.loads(raw, object_pairs_hook=_pairs)
        metadata = row.get("metadata") or {}
        headers = metadata.get("resHeaders") or {}
        if (row["key"] != key or metadata.get("url") != url or metadata.get("status", 200) != 200
                or headers.get("content-type", "").split(";", 1)[0].strip().lower()
                not in {"application/json", "application/vnd.npm.install-v1+json"}
                or headers.get("content-encoding") not in {"gzip", "br", "deflate", None}):
            raise ValueError
        sri, size = row.get("integrity"), row.get("size")
        if (not isinstance(sri, str) or not re.fullmatch(r"sha512-[A-Za-z0-9+/]{86}==", sri)
                or type(size) is not int or not 1 <= size <= _LIMITS["packumentBytes"]):
            raise ValueError
        entries.add((sri, size))
    if len(entries) != 1:
        raise ValueError
    sri, size = entries.pop()
    digest = base64.b64decode(sri[7:], validate=True)
    hex_digest = digest.hex()
    path = cache / "content-v2" / "sha512" / hex_digest[:2] / hex_digest[2:4] / hex_digest[4:]
    raw = _read_bytes(path, size, root=root)
    if len(raw) != size or hashlib.sha512(raw).digest() != digest:
        raise ValueError
    return hex_digest, raw


def _packument(cache, registry, name):
    digest, raw = _packument_bytes(cache, registry, name)
    data = json.loads(raw, object_pairs_hook=_pairs)
    versions = data.get("versions")
    if (data.get("name") != name or not isinstance(versions, dict)
            or len(versions) > _LIMITS["versionsPerPackument"]):
        raise ValueError
    stable = sorted((v for v in versions if _STABLE.fullmatch(v)), key=Version)
    fields = ("name", "version", "dist", "deprecated", "dependencies", "optionalDependencies", "peerDependencies",
              "peerDependenciesMeta")
    # Keep malformed stable entries visible so a scan cannot mistake them for absent releases.
    return digest, {v: {k: versions[v][k] for k in fields if k in versions[v]}
                    if isinstance(versions[v], dict) else None for v in stable}


def _direct_names(packages):
    direct = packages[""]
    names = direct.get("dependencies", {}).keys() | direct.get("devDependencies", {}).keys()
    for name in sorted(names):
        fields = [s for s in (*_DIRECT, "optionalDependencies") if name in direct.get(s, {})]
        row = packages.get("node_modules/" + name, {})
        version = row.get("version")
        if (len(fields) == 1 and fields[0] in _DIRECT and len(name) <= 214 and _PACKAGE_NAME.fullmatch(name)
                and isinstance(version, str) and _STABLE.fullmatch(version) and not row.get("link")
                and not row.get("optional") and row.get("name", name) == name):
            yield name, (Version(version), direct[fields[0]][name])


def _matches(spec, version):
    from workspace_npm_lock_delta import _peer_range_evidence

    status = _peer_range_evidence(spec, None, [version])["candidateCompatibility"][0]["status"]
    if status != "RANGE_UNKNOWN":
        return status == "RANGE_COMPATIBLE_BUT_HELD"
    return None


def _edge_matches(record, edge):
    name, kind = edge["name"], edge["kind"]
    if not record or name in record.get("optionalDependencies", {}):
        return False
    if kind == "dependency":
        return record.get("dependencies", {}).get(name) == edge["range"]
    meta = record.get("peerDependenciesMeta", {})
    return (name not in record.get("dependencies", {}) and record.get("peerDependencies", {}).get(name) == edge["range"]
            and isinstance(meta, dict) and isinstance(meta.get(name, {}), dict)
            and meta.get(name, {}).get("optional", False) is (kind == "peerOptional"))


class RelatedDiscovery:
    def __init__(self, cache, registry, packages):
        self.cache = cache / "_cacache"
        self.registry = registry.rstrip("/") + "/"
        self.direct = dict(_direct_names(packages))
        self.packuments = {}
        self.records = {}
        self.issues = []
        self.evidence = []
        self.parent_searches = {}
        self.limited = False

        from workspace_npm_lock_delta import _edges

        self.consumers = defaultdict(list)
        for slot, row in sorted(packages.items()):
            if not row.get("peerDependencies", {}).keys() & self.direct.keys():
                continue
            for (section, peer), (spec, provider) in _edges(packages, slot).items():
                if section == "peerDependencies" and peer in self.direct and provider and provider[0] == "node_modules/" + peer:
                    consumer = slot.removeprefix("node_modules/")
                    self.consumers[peer].append((consumer, spec, slot == "node_modules/" + consumer))

    def issue(self, code, name, **details):
        issue = {"code": code, "name": name, **details}
        if issue not in self.issues:
            if len(self.issues) >= _LIMITS["diagnostics"]:
                self.limited = True
            else:
                self.issues.append(issue)

    def versions(self, name):
        if name not in self.packuments:
            if len(self.packuments) >= _LIMITS["packuments"]:
                self.limited = True
                return {}
            try:
                entry = _packument(self.cache, self.registry, name)
            except FileNotFoundError:
                entry = (None, {})
                self.issue("PACKUMENT_NOT_CACHED", name)
            except (GoalContractError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                entry = (None, {})
                self.issue("PACKUMENT_UNUSABLE", name)
            self.packuments[name] = entry
        return self.packuments[name][1]

    def record(self, name, version):
        key = (name, version)
        if key not in self.records:
            row = self.versions(name).get(version)
            self.records[key] = None
            if (isinstance(row, dict) and row.get("name") == name and row.get("version") == version
                    and not row.get("deprecated") and isinstance(row.get("dist"), dict)):
                try:
                    _registry_artifact("node_modules/" + name, {
                        "version": version, "resolved": row["dist"]["tarball"], "integrity": row["dist"]["integrity"],
                    }, self.registry)
                except (GoalContractError, ValueError, KeyError):
                    return None
                sections = ("dependencies", "optionalDependencies", "peerDependencies")
                if all(isinstance(row.get(s, {}), dict) and len(row.get(s, {})) <= 512
                       and all(isinstance(spec, str) and 0 < len(spec) <= 2048 for spec in row.get(s, {}).values())
                       for s in sections):
                    self.records[key] = row
        return self.records[key]

    def discover(self, original, domains, choice_count):
        working = {k: list(v) for k, v in domains.items()}
        queued = deque((name, version, 0) for name, options in domains.items() for version in options if version)
        choices = []
        limit = min(_LIMITS["newChoices"], 32 - choice_count)

        def offer(name, accepts, reason, depth):
            baseline, declared = self.direct[name]
            existing = working.get(name, [None])
            for version in existing:
                if version is not None:
                    metadata = self.record(name, version)
                    if metadata is not None and accepts(version, metadata):
                        return
            added = scanned = 0
            for version in self.versions(name):
                proposed = Version(version)
                if (version in existing or version == declared or proposed <= baseline or
                        (name in original and proposed.major not in original[name]["approvedLines"])):
                    continue
                scanned += 1
                if scanned > _LIMITS["eligibleVersionsPerEdge"]:
                    self.limited = True
                    return
                metadata = self.record(name, version)
                if metadata is None or not accepts(version, metadata):
                    continue
                if (depth >= _LIMITS["depth"] or len(choices) >= limit or len(existing) >= 6
                        or len(working) >= 12 and name not in working or added >= _LIMITS["choicesPerEdge"]):
                    self.limited = True
                    return
                existing.append(version)
                working[name] = existing
                choices.append(name + "=" + version)
                self.evidence.append({"name": name, "version": version, "changesOriginalTarget": name in original, **reason})
                queued.append((name, version, depth + 1))
                added += 1
            if not added:
                self.issue("NO_COMPATIBLE_CACHED_OPTION", name, **reason)

        edges = 0
        while queued:
            name, version, depth = queued.popleft()
            row = self.record(name, version)
            published = list(_direct_edges(row, self.direct)) if row is not None else []
            installed = self.consumers.get(name, ())
            edges += len(published) + len(installed)
            if edges > _LIMITS["edges"]:
                self.limited = True
                break
            if row is None:
                self.issue("TARGET_METADATA_UNAVAILABLE", name, version=version)
            for section, peer, spec in published:
                if peer == name:
                    continue
                matches = _matches(spec, str(self.direct[peer][0]))
                if matches is False:
                    offer(peer, lambda v, _: _matches(spec, v) is True,
                          {"kind": "TARGET_PEER" if section == "peerDependencies" else "TARGET_DEPENDENCY",
                           "relatedName": name, "relatedVersion": version, "range": spec}, depth)
                elif matches is None:
                    self.issue("TARGET_RANGE_UNPROVEN", name, version=version, relatedName=peer)
            for consumer, spec, direct_slot in installed:
                matches = _matches(spec, version)
                if matches is None:
                    self.issue("LOCK_PEER_RANGE_UNPROVEN", name, version=version)
                if matches is not False:
                    continue
                if direct_slot and consumer in self.direct and consumer != name:
                    def consumer_matches(_, metadata):
                        updated = metadata.get("peerDependencies", {}).get(name)
                        return updated is None or _matches(updated, version) is True
                    offer(consumer, consumer_matches,
                          {"kind": "LOCK_PEER_CONSUMER", "relatedName": name, "relatedVersion": version, "range": spec}, depth)
                else:
                    self.issue("PEER_CONSUMER_OUTSIDE_DIRECT_SCOPE", name, version=version)
                if name in original:
                    offer(name, lambda v, _: _matches(spec, v) is True,
                          {"kind": "LOCK_PEER_PROVIDER", "relatedName": name, "relatedVersion": version, "range": spec,
                           **({"consumerName": consumer} if direct_slot and consumer in self.direct else {})}, depth)
        return choices

    def _confirms_edge(self, edge):
        kind = edge["kind"]
        if not _STABLE.fullmatch(edge["fromVersion"]) or kind not in ("dependency", "peer", "peerOptional"):
            return False
        record = self.record(edge["from"], edge["fromVersion"])
        return _edge_matches(record, edge)

    def conflict_provider(self, chain, packages, domains, original, choice_count):
        """One same-line direct provider, corroborated by the lock and cached metadata."""
        if not chain.get("peerConflict") or len(chain["requirements"]) != 1:
            return
        edge = chain["requirements"][0]
        name, parent = edge["name"], edge["from"]
        if edge["kind"] != "dependency" or name not in self.direct or name in domains or parent in domains:
            return
        row = packages.get("node_modules/" + parent, {})
        peer = chain["peerConflict"]
        if (peer["name"] not in original or original[peer["name"]]["exactTarget"] != peer["requested"]
                or peer["name"] not in self.direct or str(self.direct[peer["name"]][0]) == peer["requested"]):
            return
        version = peer["requirements"][0]["fromVersion"]
        baseline, declared = self.direct[name]
        if (row.get("name", parent) != parent or row.get("link") or row.get("version") != edge["fromVersion"]
                or row.get("dependencies", {}).get(name) != edge["range"] or name in row.get("optionalDependencies", {})
                or chain["found"]["version"] != declared or declared != str(baseline)
                or not _STABLE.fullmatch(version) or Version(version).major != baseline.major
                or Version(version) <= baseline or _matches(edge["range"], version) is not True):
            return
        if len(domains) >= 12 or choice_count >= 32 or len(self.evidence) >= _LIMITS["newChoices"]:
            self.limited = True
            return
        if not all(self._confirms_edge(item) for item in peer["requirements"]):
            self.issue("CONFLICT_PROVIDER_UNAVAILABLE", name, version=version)
            return
        self.evidence.append({"kind": "NPM_CONFLICT_PROVIDER", "name": name, "version": version,
                              "relatedName": parent, "relatedVersion": edge["fromVersion"],
                              "range": edge["range"], "changesOriginalTarget": False})
        return name, version

    def parent_options(self, chain, packages, original, domains, choice_count):
        """Trace one locked root -> adapter -> rejected goal. Only npm may validate a repair."""
        from workspace_npm_lock_delta import _edges

        path = chain.get("requirements", ())
        if len(path) != 2 or path[0]["kind"] != "dependency" or path[1]["kind"] not in ("peer", "peerOptional"):
            return ()
        edge, conflict = path
        parent, child, peer = edge["from"], edge["name"], conflict["name"]
        target = chain["found"]["version"]
        if (parent not in self.direct or parent in domains or child in self.direct or child in domains
                or peer not in original or peer not in self.direct or original[peer]["exactTarget"] != target
                or str(self.direct[peer][0]) == target or chain["found"]["name"] != peer
                or _matches(conflict["range"], target) is not False):
            return ()
        current, declaration = self.direct[parent]
        locked = conflict["fromVersion"]
        if (str(current) != declaration or declaration != edge["fromVersion"] or conflict["from"] != child
                or not _STABLE.fullmatch(locked)):
            return ()
        key = (parent, child, peer, target, locked, edge["range"], conflict["range"], conflict["kind"])
        if key in self.parent_searches:
            if len(domains) >= 12:
                self.limited = True
                return ()
            return self.parent_searches[key]["candidates"]

        for item, section, provider in ((edge, "dependencies", locked),
                                        (conflict, "peerDependencies", str(self.direct[peer][0]))):
            slot = "node_modules/" + item["from"]
            row = packages.get(slot, {})
            expected = (item["range"], ("node_modules/" + item["name"], provider))
            if (row.get("link") or row.get("optional") or row.get("name", item["from"]) != item["from"]
                    or row.get("version") != item["fromVersion"] or not _edge_matches(row, item)
                    or _edges(packages, slot).get((section, item["name"])) != expected):
                self.issue("PARENT_LOCK_UNCONFIRMED", parent, relatedName=child)
                return ()
            record = self.record(item["from"], item["fromVersion"])
            if (not record or not _edge_matches(record, item)
                    or row.get("integrity") != record["dist"]["integrity"]
                    or row.get("resolved") != record["dist"]["tarball"]):
                self.issue("PARENT_METADATA_UNCONFIRMED", parent, relatedName=item["from"])
                return ()

        def placement(row):
            meta = row.get("peerDependenciesMeta", {})
            return (row.get("peerDependencies", {}).get(peer),
                    meta.get(peer) if isinstance(meta, dict) else meta,
                    row.get("dependencies", {}).get(peer), row.get("optionalDependencies", {}).get(peer))

        current_binding = placement(self.record(parent, declaration))
        candidates = []
        scan = self.parent_searches[key] = {
            "parent": parent, "current": declaration, "dependency": child, "locked": locked,
            "peer": peer, "target": target, "rejectedRange": conflict["range"],
            "examined": 0, "retainedPin": 0, "incompatible": 0, "unknown": 0,
            "candidates": candidates, "limited": False,
        }
        for version in self.versions(parent):
            if Version(version) <= current:
                continue
            if (scan["examined"] >= _LIMITS["eligibleVersionsPerEdge"]
                    or len(candidates) >= _LIMITS["choicesPerEdge"]):
                self.limited = scan["limited"] = True
                break
            scan["examined"] += 1
            scan["lastExamined"] = version
            row = self.record(parent, version)
            if (not row or child in row.get("optionalDependencies", {}) or child in row.get("peerDependencies", {})):
                scan["unknown"] += 1
                continue
            pin = row.get("dependencies", {}).get(child)
            if pin == locked:
                scan["retainedPin"] += 1
                # npm can nest a second provider when the parent drops its own peer.
                if placement(row) != current_binding:
                    scan["unknown"] += 1
                continue
            direct_peer = row.get("peerDependencies", {}).get(peer)
            if direct_peer is not None and peer not in row.get("dependencies", {}):
                compatible = _matches(direct_peer, target)
                if compatible is not True:
                    scan["unknown" if compatible is None else "incompatible"] += 1
                    continue
            if pin is not None:
                adapter = self.record(child, pin) if _STABLE.fullmatch(pin) else None
                if (not adapter or peer in adapter.get("dependencies", {})
                        or peer in adapter.get("optionalDependencies", {})):
                    scan["unknown"] += 1
                    continue
                spec = adapter.get("peerDependencies", {}).get(peer)
                compatible = True if spec is None else _matches(spec, target)
                if compatible is not True:
                    scan["unknown" if compatible is None else "incompatible"] += 1
                    continue
            if (len(domains) >= 12 or choice_count + len(self.evidence) >= 32
                    or len(self.evidence) >= _LIMITS["newChoices"]):
                self.limited = scan["limited"] = True
                break
            candidates.append(version)
            self.evidence.append({"kind": "NPM_CONFLICT_PARENT", "name": parent, "version": version,
                                  "relatedName": child, "relatedVersion": locked, "replacementPin": pin,
                                  "peer": peer, "target": target, "changesOriginalTarget": False})
        if candidates:
            scan["status"] = "TRIAL_CANDIDATES"
        elif scan["unknown"] or scan["limited"]:
            scan["status"] = "INCOMPLETE"
        else:
            scan["status"] = "NO_CACHED_PIN_REPAIR"
        return candidates

    def peer_risks(self, domains):
        count = 0
        for consumer, versions in domains.items():
            if consumer not in self.direct:
                continue
            installed = str(self.direct[consumer][0])
            for i, version in enumerate(versions):
                if not version or version == installed:
                    continue
                row = self.record(consumer, version)
                if row is None:
                    continue
                for section, peer, spec in _direct_edges(row, self.direct):
                    if section != "peerDependencies" or peer == consumer:
                        continue
                    baseline = str(self.direct[peer][0])
                    for j, candidate in enumerate(domains.get(peer, [None])):
                        found = candidate or baseline
                        if _matches(spec, found) is False:
                            if count >= _LIMITS["candidateRisks"]:
                                self.limited = True
                                return
                            count += 1
                            yield consumer, i, peer if peer in domains else None, j, {
                                "consumer": consumer, "consumerVersion": version, "peer": peer,
                                "version": found, "range": spec, "status": "RANGE_INCOMPATIBLE",
                            }

    def check(self):
        for name, (expected, _) in self.packuments.items():
            if expected is None:
                continue
            try:
                actual, _ = _packument_bytes(self.cache, self.registry, name)
                if actual == expected:
                    continue
            except (GoalContractError, OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                pass
            raise GoalContractError("REPLAN_DISCOVERY_CACHE_CHANGED")

    def report(self):
        status = ("OPTIONS_FOUND" if self.evidence else
                  "INCOMPLETE" if self.issues or self.limited or self.parent_searches else "NO_RELATED_OPTIONS")
        return {"source": "LOCAL_NPM_CACHE", "status": status, "limits": dict(_LIMITS),
                "limited": self.limited, "options": self.evidence, "issues": self.issues,
                **({"parentSearches": list(self.parent_searches.values())} if self.parent_searches else {})}


def _direct_edges(row, direct):
    for section in ("peerDependencies", "dependencies"):
        for peer, spec in sorted(row.get(section, {}).items()):
            if (peer in direct and peer not in row.get("optionalDependencies", {})
                    and (section != "peerDependencies" or peer not in row.get("dependencies", {}))):
                yield section, peer, spec
