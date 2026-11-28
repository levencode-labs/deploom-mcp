"""The installed-user-path guard must not block stdlib Windows loop setup."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


SCRIPT = Path(__file__).resolve().parents[1] / "scripts/check_knowledge_user_path.py"
spec = importlib.util.spec_from_file_location("knowledge_user_path_harness", SCRIPT)
harness = importlib.util.module_from_spec(spec)
spec.loader.exec_module(harness)


class InstalledUserPathBootstrapTests(unittest.TestCase):
    def test_real_anyio_runner_consumes_loop_once_and_keeps_network_forbidden(self):
        # Isolate socket/policy patches in a fresh interpreter. The same setup
        # string is used by the real installed MCP child, before product import.
        program = harness.TEST_LOOP_SETUP + """
import anyio
assert not any(name == 'deploom_mcp' or name.startswith('deploom_mcp.') for name in sys.modules)
def denied(call):
    try:
        call()
    except AssertionError as exc:
        assert 'Network forbidden' in str(exc)
    else:
        raise AssertionError('An outbound entry point escaped the guard')
async def exercise():
    receipt = _running_loop_receipt()
    denied(lambda: socket.getaddrinfo('example.invalid', 443))
    denied(lambda: socket.create_connection(('127.0.0.1', 1)))
    with socket.socket() as sock:
        denied(lambda: sock.connect(('203.0.113.1', 443)))
        denied(lambda: sock.connect(('127.0.0.1', 1)))
    return receipt
receipt = anyio.run(exercise)
assert _prepared_loop.is_closed()
assert _policy.new_event_loop == _normal_loop_factory
try:
    _take_prepared_loop_once()
except AssertionError as exc:
    assert 'only once' in str(exc)
else:
    raise AssertionError('The prepared loop was reusable')
# Reproduce the relevant Windows constructor operation on every test host.
# A later loop must use the restored ordinary factory and remain guarded;
# there is no ongoing loopback allowance or reusable prebuilt loop.
def later_constructor():
    with socket.socket() as sock:
        sock.connect(('127.0.0.1', 1))
_policy._loop_factory = later_constructor
denied(asyncio.new_event_loop)
print(json.dumps({'status': 'PASS', 'loopSetup': receipt,
                  'preparedLoopClosedByRunner': True, 'secondConsumptionRejected': True,
                  'dnsExternalAndLoopbackDenied': True, 'laterFactoryStillGuarded': True}))
"""
        with tempfile.TemporaryDirectory() as directory:
            result = subprocess.run([sys.executable, "-I", "-B", "-c", program],
                cwd=directory, capture_output=True, text=True, timeout=20)
        self.assertEqual(0, result.returncode, result.stderr)
        receipt = json.loads(result.stdout)
        self.assertEqual("PASS", receipt["status"])
        self.assertTrue(receipt["loopSetup"]["runnerConsumedPreparedLoop"])
        self.assertTrue(receipt["preparedLoopClosedByRunner"])
        self.assertTrue(receipt["secondConsumptionRejected"])
        self.assertTrue(receipt["dnsExternalAndLoopbackDenied"])
        self.assertTrue(receipt["laterFactoryStillGuarded"])


if __name__ == "__main__":
    unittest.main()
