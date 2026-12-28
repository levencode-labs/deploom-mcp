"""Local planning rules from the React 19 and Vite 7 migration guides."""
from dataclasses import dataclass

from semantic_version import Version

from .goal_contract import GoalContractError
from .knowledge_contract_v2 import PKG, VERSION
from .workspace_inventory import _relative

REACT_GUIDE = "https://react.dev/blog/2024/04/25/react-19-upgrade-guide"
VITE_GUIDE = "https://v7.vite.dev/guide/migration"
MAX_REQUESTED_TRANSITIONS = 8


@dataclass(frozen=True)
class Change:
    id: str
    specifier: str | None
    symbols: tuple[str, ...]
    action: str
    check: str
    source: str
    codemod: str | None = None
    config: tuple[str, str] | None = None

    def matches(self, finding):
        if self.config:
            return self.config == (finding.get("form"), finding.get("value"))
        if finding.get("typeOnly") or finding.get("specifier") != self.specifier:
            return False
        return not self.symbols or any(symbol in self.symbols for symbol in finding.get("knownImportedSymbols", ()))


@dataclass(frozen=True)
class Profile:
    id: str
    majors: tuple[int, int]
    source: str
    prepare: str
    verify: str
    replan: str
    changes: tuple[Change, ...]


_REACT_PREPARE = (
    "Check the selected react and react-dom versions together for the owning workspace. If using TypeScript, "
    "include compatible @types/react and @types/react-dom. Use React 18.3 warnings as an intermediate check "
    "if the baseline is older."
)
_REACT_VERIFY = "Rerun the same typecheck, UI tests and production build used for the unchanged baseline."
_REACT_REPLAN = (
    "If the first new error comes from a peer or a declaration mismatch, review the whole React/widget/types set "
    "before editing callers. If a compatible set is unavailable, keep React 18 for that owner and stage the prerequisite."
)
_RENDER_CODEMOD = "react/19/replace-reactdom-render"
_PROFILES = {
    "react": Profile(
        "react-18-to-19", (18, 19), REACT_GUIDE,
        _REACT_PREPARE + " Confirm the modern JSX transform in the effective build configuration.",
        _REACT_VERIFY, _REACT_REPLAN, (
            Change("react-create-factory", "react", ("createFactory",),
                   "Replace each createFactory binding with JSX for the same element. Preserve its props and children.",
                   "Compare the rendered element, props and children in the affected component test.",
                   REACT_GUIDE + "#removed-reactcreatefactory"),
            Change("react-classic-jsx", None, (),
                   "If TypeScript emits JSX for this config, switch the classic JSX emit to the modern transform. "
                   "If another tool emits JSX, check that tool's effective transform configuration.",
                   "Check the emitted JSX runtime and run the existing component build.",
                   REACT_GUIDE + "#new-jsx-transform-is-now-required",
                   config=("REACT_JSX_MODE", "react")),
        ),
    ),
    "react-dom": Profile(
        "react-dom-18-to-19", (18, 19), REACT_GUIDE, _REACT_PREPARE, _REACT_VERIFY, _REACT_REPLAN, (
            Change("react-dom-render", "react-dom", ("render",),
                   "Use createRoot from react-dom/client once per client container and retain that root. "
                   "Replace repeat mounts with root.render. Review callbacks and consumers of the old return value.",
                   "Check initial mount, rerender and cleanup for the same container.",
                   REACT_GUIDE + "#removed-reactdomrender", _RENDER_CODEMOD),
            Change("react-dom-hydrate", "react-dom", ("hydrate",),
                   "Use hydrateRoot(container, element) from react-dom/client for server-rendered markup and retain the root.",
                   "Check hydration against equivalent server markup and the first interactive update.",
                   REACT_GUIDE + "#removed-reactdomhydrate", _RENDER_CODEMOD),
            Change("react-dom-unmount", "react-dom", ("unmountComponentAtNode",),
                   "Call unmount on the root retained by the code that mounted or hydrated the container. "
                   "Review callers that consume the old boolean result.",
                   "Check cleanup before removal and verify that a later mount creates a fresh root.",
                   REACT_GUIDE + "#removed-unmountcomponentatnode", _RENDER_CODEMOD),
            Change("react-dom-find-dom-node", "react-dom", ("findDOMNode",),
                   "Pass an explicit DOM ref to the intended node. If the call traverses a child component, "
                   "define how that component exposes the ref.",
                   "Check focus, measurement or cleanup behavior at the call site.",
                   REACT_GUIDE + "#removed-reactdomfinddomnode"),
            Change("react-dom-test-act", "react-dom/test-utils", ("act",),
                   "Import act from react and keep the existing asynchronous act boundary and assertions.",
                   "Run the affected tests and check for unflushed updates or new act warnings.",
                   REACT_GUIDE + "#removed-react-domtest-utils", "react/19/replace-act-import"),
            Change("react-dom-test-utils", "react-dom/test-utils", (),
                   "Review this import, require or re-export. Replace remaining test-utils APIs with public "
                   "test helpers that exercise equivalent behavior.",
                   "Run the affected tests and compare assertions against the baseline.",
                   REACT_GUIDE + "#removed-react-domtest-utils"),
        ),
    ),
    "vite": Profile(
        "vite-6-to-7", (6, 7), VITE_GUIDE,
        "Compare local and CI Node versions with the target engine range. Vite 7 requires Node 20.19+ or 22.12+ "
        "on the supported release lines. Check plugin peers and the required browser targets before updating.",
        "Rerun the existing build and compare generated chunks, stylesheet output and supported browser behavior.",
        "If the build uses an incompatible plugin or Node pin, stage the compatible prerequisite or keep Vite 6. "
        "If parity requires explicit browser targets or chunk rules, capture those baseline requirements before retrying.", (
            Change("vite-split-vendor-chunks", "vite", ("splitVendorChunkPlugin",),
                   "Remove splitVendorChunkPlugin. If the project needs the previous split, express it in "
                   "build.rollupOptions.output.manualChunks using the actual baseline chunk boundaries.",
                   "Compare production chunk boundaries and load a representative route with the owning project's checks.",
                   VITE_GUIDE + "#removed-deprecated-features"),
            Change("vite-sass-legacy-api", None, (),
                   "Remove the legacy Sass api setting, then review Sass importers and custom functions for modern API compatibility.",
                   "Build the same Sass entry points and compare the emitted CSS.",
                   VITE_GUIDE + "#removed-sass-legacy-api-support", config=("VITE_SASS_API_LITERAL", "legacy")),
        ),
    ),
}


def requested_transitions(transitions):
    """Validate explicit candidate identities without consulting or interpreting a lockfile."""
    if not isinstance(transitions, list) or not 1 <= len(transitions) <= MAX_REQUESTED_TRANSITIONS:
        raise GoalContractError("INVALID_MIGRATION_TRANSITIONS")
    seen = set()
    for row in transitions:
        if (not isinstance(row, dict) or set(row) - {"package", "from_version", "to_version", "owner"}
                or not {"package", "from_version", "to_version"} <= row.keys()
                or any(not isinstance(value, str) or not value.isprintable() or len(value) > 256
                       for value in row.values())):
            raise GoalContractError("INVALID_MIGRATION_TRANSITIONS")
        package, before, after = (row[key] for key in ("package", "from_version", "to_version"))
        owner = row.get("owner", ".")
        if (not PKG.fullmatch(package) or not VERSION.fullmatch(before) or not VERSION.fullmatch(after)
                or owner != "." and not _relative(owner) or (owner, package) in seen):
            raise GoalContractError("INVALID_MIGRATION_TRANSITIONS")
        try:
            if Version(before) >= Version(after):
                raise ValueError()
        except ValueError as error:
            raise GoalContractError("INVALID_MIGRATION_TRANSITIONS") from error
        seen.add((owner, package))
    return transitions


def profile_for(package, before, after):
    profile = _PROFILES.get(package)
    if (profile and (before.major, after.major) == profile.majors
            and not (before.prerelease or after.prerelease or before.build or after.build)):
        return profile
    return None


def build_profile_plan(profile, rows, coverage, omitted):
    repairs = []
    codemods = {}
    for change in profile.changes:
        matches = [index for index, row in enumerate(rows) if change.matches(row)]
        if not matches:
            continue
        if change.id == "react-dom-test-utils":
            # Imports with only act have their own repair. Unresolved loads still need review.
            matches = [index for index in matches if set(rows[index].get("knownImportedSymbols", ())) != {"act"}]
            if not matches:
                continue
        repair = {
            "id": change.id, "status": "REVIEW_REQUIRED", "matchedPatterns": matches,
            "instruction": change.action, "source": change.source,
            "check": {"status": "NOT_RUN", "instruction": change.check},
        }
        if change.codemod:
            repair["codemodId"] = change.codemod
            codemod = codemods.setdefault(change.codemod, {
                "id": change.codemod, "status": "REVIEW_REQUIRED", "source": change.source, "matchedPatterns": [],
                "verification": "Check the transform's supported syntax, review its diff and run the linked repair checks.",
            })
            codemod["matchedPatterns"] = sorted(set(codemod["matchedPatterns"] + matches))
        repairs.append(repair)
    complete = (coverage["status"] in {"OBSERVED_SYNTAX_ONLY", "NOT_OBSERVED_SCOPED"}
                and not (coverage.get("localCoverage") or {}).get("unresolvedAliases") and not omitted)
    plan = {
        "profile": profile.id, "status": "REVIEW_REQUIRED", "source": profile.source,
        "scope": ("INSPECTED_SYNTAX_ONLY" if complete else "PARTIAL_OR_UNAVAILABLE"),
        "prepare": profile.prepare, "repairs": repairs,
        "verification": {"status": "NOT_RUN", "instruction": profile.verify},
        "replan": {
            "when": "A new failure persists after the relevant repair or the target cannot be staged.",
            "instruction": profile.replan,
            "diagnosticInput": "Classify the earliest specific failure from the same check and compare it with the unchanged baseline.",
        },
    }
    if not complete or not repairs:
        plan["furtherReview"] = "Review unobserved, aliased or generated consumers with the owning project's existing checks."
    return plan, list(codemods.values())
