"""Failure diagnosis boundaries and locally signed migration pointers."""
import json
import unittest
from unittest.mock import patch

import test_shared_knowledge_batch as fixtures

from deploom_mcp.failure_diagnosis import diagnose_upgrade_failure
from deploom_mcp.shared_knowledge_evidence import lookup_evidence


class FailureDiagnosisTests(unittest.TestCase):
    def test_phase_specific_diagnostics_guide_checks_and_replanning(self):
        cases = (
            ("install", "npm ERR! code ERESOLVE", "ERESOLVE", "peer"),
            ("install", "ERR_PNPM_PEER_DEP_ISSUES", "ERR_PNPM_PEER_DEP_ISSUES", "peer"),
            ("install", "npm error code EBADENGINE", "EBADENGINE", "engine"),
            ("test", "Error [ERR_REQUIRE_ESM]: require() of ES Module <redacted>", "ERR_REQUIRE_ESM", "require"),
            ("build", "ERR_PACKAGE_PATH_NOT_EXPORTED", "ERR_PACKAGE_PATH_NOT_EXPORTED", "exports"),
            ("build", "Error: error:0308010C:digital envelope routines::unsupported", "ERROR:0308010C", "Webpack"),
            ("lint", "stylelint: Unknown rule color-hex-case.", "STYLELINT_UNKNOWN_RULE", "rule"),
            ("build", "webpack: Invalid configuration object.", "WEBPACK_INVALID_CONFIGURATION", "option"),
            ("build", "Invalid configuration object. Webpack has been initialized using a configuration object",
             "WEBPACK_INVALID_CONFIGURATION", "option"),
            ("typecheck", "error TS2307: Cannot find module <redacted>.", "TS2307", "resolution"),
            ("typecheck", "TS2322", "TS2322", "assignment"),
            ("typecheck", "TS7016", "TS7016", "declarations"),
        )
        for phase, symptom, signature, check in cases:
            with self.subTest(phase=phase, signature=signature):
                result = diagnose_upgrade_failure(None, phase, symptom)
                self.assertEqual(result["status"], "MATCHED")
                self.assertEqual(result["signature"], signature)
                self.assertEqual(result["evidenceBasis"], "HEURISTIC_SIGNATURE")
                self.assertEqual(result["authority"], "ADVISORY_ONLY")
                self.assertTrue(result["requiresProjectVerification"])
                self.assertIn(check, result["nextChecks"][0])
                self.assertTrue(result["conditions"])
                self.assertTrue(result["planAdjustments"])
                self.assertEqual(result["knowledge"]["status"], "not-requested")

    def test_unknown_gives_next_check_without_guessing_an_adjustment(self):
        for phase, symptom in (
            ("install", "exit code 1"),
            ("test", "ERESOLVE"),
            ("lint", "Unknown rule <redacted>."),
            ("build", "Invalid configuration object."),
            ("build", "ERR_REQUIRE_ESM.js"),
            ("build", "The check for ERR_REQUIRE_ESM passed."),
        ):
            with self.subTest(phase=phase, symptom=symptom):
                response = diagnose_upgrade_failure(None, phase, symptom)
                self.assertEqual(response["status"], "UNKNOWN")
                self.assertTrue(response["nextChecks"])
                self.assertNotIn("signature", response)
                self.assertNotIn("planAdjustments", response)

    def test_invalid_inputs_are_bounded_and_do_not_echo_data(self):
        sensitive = r"C:\projects\private\TOKEN=hidden"
        cases = (
            (sensitive, "ERESOLVE", None, "INVALID_PHASE"),
            ("install", f"ERESOLVE\n{sensitive}", None, "EXPECTED_SHORT_SANITIZED_LINE"),
            ("install", "ERESOLVE " + "x" * 240, None, "EXPECTED_SHORT_SANITIZED_LINE"),
            ("install", {"unexpected": sensitive}, None, "EXPECTED_SHORT_SANITIZED_LINE"),
            ("install", "ERESOLVE", [fixtures.query()] * 9, "INVALID_TRANSITIONS"),
            ("install", "ERESOLVE", [fixtures.query() | {"unexpected": sensitive}], "INVALID_TRANSITIONS"),
            ("install", "ERESOLVE", [fixtures.query(from_version="^18.2.0")], "INVALID_TRANSITIONS"),
            ("install", "ERESOLVE", [fixtures.query(name=sensitive)], "INVALID_TRANSITIONS"),
        )
        for phase, symptom, transitions, reason in cases:
            with self.subTest(reason=reason):
                result = diagnose_upgrade_failure(None, phase, symptom, transitions=transitions)
                self.assertFalse(result["ok"])
                self.assertEqual(result["status"], "INVALID_REQUEST")
                self.assertEqual(result["error"]["reason"], reason)
                self.assertNotIn("hidden", json.dumps(result))
        result = diagnose_upgrade_failure(None, "test", "Error [ERR_REQUIRE_ESM]: " + sensitive)
        self.assertEqual(result["status"], "MATCHED")
        self.assertNotIn("hidden", json.dumps(result))

    def test_signed_reader_preserves_pins_strength_and_offline_behavior(self):
        fixture = fixtures.SignedBatchKnowledgeTests()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        fixture.records[0]["summary"] += " Internal diagnostic context-local-only."
        unrelated = fixture._record()
        unrelated.update(id="a-renderer-transition-advice", title="Renderer baseline",
                         conditions=["Only if the recipient reports ERR_REQUIRE_ESM."],
                         actions=["Record the actual renderer version."],
                         negativeControls=[{"name": "unrelated-control", "expected": "reject",
                                            "fixtureAssertion": "Assert the renderer version."}])
        fixture.records.append(unrelated)
        fixture._publish()
        requests = [fixtures.query(), fixtures.query("react-dom", "18.1.0", "18.3.1"),
                    fixtures.query("missing"), fixtures.query()]
        before = {item.name: item.read_bytes() for item in fixture.root.iterdir() if item.is_file()}
        with patch("socket.getaddrinfo", side_effect=AssertionError("Must remain offline")):
            response = diagnose_upgrade_failure(fixture.root, "install", "ERESOLVE", transitions=requests)
            miss = diagnose_upgrade_failure(None, "install", "ERESOLVE", transitions=requests)
            unknown = diagnose_upgrade_failure(fixture.root, "install", "exit code 1", transitions=requests[:1])
            esm = diagnose_upgrade_failure(fixture.root, "test", "ERR_REQUIRE_ESM", transitions=requests[:1])
            self.assertEqual(esm["knowledge"]["results"][0]["records"][0]["relationship"], "CONDITION_MARKER")
            exact, candidate, missing, duplicate = response["knowledge"]["results"]
            reference = exact["records"][0]
            evidence = lookup_evidence(fixture.root, **requests[0], **exact["snapshotPin"],
                                       record_id=reference["recordId"])
        after = {item.name: item.read_bytes() for item in fixture.root.iterdir() if item.is_file()}

        self.assertEqual(before, after)
        self.assertEqual(response["knowledge"]["status"], "ready")
        self.assertEqual(miss["knowledge"]["status"], "snapshot-unavailable")
        self.assertEqual(miss["status"], "MATCHED")
        self.assertEqual(unknown["status"], "UNKNOWN")
        self.assertTrue(all(card["relationship"] == "TRANSITION_ONLY"
                            for card in unknown["knowledge"]["results"][0]["records"]))
        self.assertEqual(reference["matchStrength"], "verified-exact-transition")
        self.assertEqual(reference["relationship"], "CONTROL_MARKER")
        self.assertEqual(reference["recipientApplicability"], "UNKNOWN")
        self.assertEqual(exact["records"][1]["relationship"], "TRANSITION_ONLY")
        self.assertEqual(evidence["status"], "found")
        self.assertEqual(candidate["records"][0]["matchStrength"], "major-line-candidate")
        self.assertEqual(missing["status"], "no-matching-record")
        self.assertEqual(duplicate["duplicateOf"], 0)
        self.assertNotIn("context-local-only", json.dumps(response))
        self.assertNotIn("react-dom", json.dumps(response).replace(reference["recordId"], ""))


if __name__ == "__main__":
    unittest.main()
