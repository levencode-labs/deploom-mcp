"""Process runner lifecycle tests (tree-kill, cancellation, bounded output).

These exercise `deploom_mcp.process_runner` on controlled child processes
(never a live npm registry): a slow sleeper is spawned, and the tests assert
that on timeout, cooperative cancellation (`cancel_event`) or asyncio task
cancellation the WHOLE process tree is killed and no orphan survives, and that
a noisy child cannot exhaust memory (bounded output).
"""
from __future__ import annotations

import asyncio
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from deploom_mcp.process_runner import (  # noqa: E402
    _stop_tree,
    run_process,
    run_process_async,
)

from process_witness import TreeWitness, WitnessUnknown

SLEEP_CODE = "import time; time.sleep(120)"
LONG_LINE_CODE = "import sys; sys.stdout.write('x' * 1_000_000)"
GRANDCHILD_CODE = (
    "import subprocess, sys, time, os, json\n"
    "me = sys.executable\n"
    "p = subprocess.Popen([me, '-c', 'import time; time.sleep(120)'])\n"
    "from pathlib import Path\n"
    "f = Path(sys.argv[1])\n"
    "nonce = f.with_suffix('.nonce').read_text(encoding='ascii')\n"
    "meta = {'parent': os.getpid(), 'child': p.pid, 'nonce': nonce}\n"
    "temp = f.with_suffix('.tree.tmp')\n"
    "temp.write_text(json.dumps(meta), encoding='ascii')\n"
    "os.replace(temp, f.with_suffix('.tree.json'))\n"
    "f.write_text(str(p.pid), encoding='ascii')\n"
    "time.sleep(120)\n"
)
EXITING_PARENT = GRANDCHILD_CODE.rsplit("time.sleep(120)", 1)[0] + (
    "deadline = time.monotonic() + 10\n"
    "while not f.with_suffix('.exit').exists() and time.monotonic() < deadline:\n"
    "    time.sleep(.01)\n"
)


def _watch_tree(test, pidfile):
    # The fixture handshake exists on every OS; native pinned handles replace
    # only the Windows tasklist witness. POSIX keeps its original kill(0) check.
    if os.name != "nt":
        pidfile.with_suffix(".nonce").write_text("posix-fixture", encoding="ascii")
        return None
    witness = TreeWitness(pidfile)
    test.addCleanup(witness.close)
    return witness


async def _await_tree_ready(pidfile, witness, *, timeout=5.0):
    """Await the fixture precondition, never interpret unavailable evidence as dead."""
    if type(timeout) not in (int, float) or not 0 < timeout <= 10:
        raise ValueError('invalid bounded fixture readiness timeout')
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if witness is not None:
            if witness.error is not None:
                witness.require_bound()
            if witness.bound_at is None:
                await asyncio.sleep(.005)
                continue
            witness.require_bound()
        try:
            raw = pidfile.read_text(encoding='ascii').strip()
            metadata = json.loads(pidfile.with_suffix('.tree.json').read_text(encoding='ascii'))
            nonce = pidfile.with_suffix('.nonce').read_text(encoding='ascii')
        except (FileNotFoundError, json.JSONDecodeError):
            await asyncio.sleep(.005)
            continue
        if not raw:
            await asyncio.sleep(.005)
            continue
        if not raw.isdigit() or metadata.get('child') != int(raw) or metadata.get('nonce') != nonce:
            raise WitnessUnknown('fixture PID/nonce readiness mismatch')
        if witness is not None:
            if witness.handles['child'].pid != int(raw) or not all(h.alive() for h in witness.handles.values()):
                raise WitnessUnknown('known fixture objects not alive before cancellation')
        else:
            # POSIX retains its separate native PID liveness semantics.
            os.kill(metadata['parent'], 0)
            os.kill(int(raw), 0)
        if witness is not None and time.monotonic() <= witness.bound_at:
            # Windows monotonic observations can share one clock quantum.
            # Establish strict recorded ordering; never relax the assertion.
            await asyncio.sleep(.001)
            continue
        return
    raise WitnessUnknown('known fixture objects not ready before bounded cancellation test')


async def _close_fixture_task(task):
    if not task.done():
        task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass


def _pid_alive(pid: int, witness=None) -> bool:
    if os.name == "nt":
        if witness is None:
            raise WitnessUnknown("missing prebound fixture witness")
        witness.require_bound()
        if witness.handles["child"].pid != pid:
            raise WitnessUnknown("pid does not match bound fixture child")
        return witness.any_alive()
    try:
        os.kill(pid, 0)
        # A Linux zombie has exited; kill(pid, 0) only sees its unreaped PID.
        stat_path=Path(f"/proc/{pid}/stat")
        if stat_path.exists():
            fields=stat_path.read_text().rsplit(")",1)[-1].split()
            if fields and fields[0]=="Z":return False
        return True
    except ProcessLookupError:
        return False
    except OSError:  # pragma: no cover
        return False


class ProcessRunnerSyncTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="pr-sync-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self._tmp)]) if os.name != "nt" else None)
        import shutil
        self.addCleanup(lambda: shutil.rmtree(self._tmp, True))

    def _run(self, code: str, *, timeout: float = 10, max_output_bytes: int = 65536, args: tuple = ()):
        return run_process(
            [sys.executable, "-c", code, *args],
            cwd=str(self._tmp),
            env=dict(os.environ),
            timeout=timeout,
            max_output_bytes=max_output_bytes,
        )

    def test_success_captures_output(self) -> None:
        result = self._run("print('hello'); import sys; print('err', file=sys.stderr)")
        self.assertEqual(result.returncode, 0)
        self.assertIn("hello", result.stdout)
        self.assertIn("err", result.stderr)
        self.assertFalse(result.timed_out)

    def test_nonzero_returncode_is_visible(self) -> None:
        result = self._run("raise SystemExit(7)")
        self.assertEqual(result.returncode, 7)
        self.assertFalse(result.timed_out)

    def test_timeout_kills_process_and_is_reported(self) -> None:
        start = time.monotonic()
        result = self._run(SLEEP_CODE, timeout=2)
        elapsed = time.monotonic() - start
        self.assertTrue(result.timed_out)
        self.assertLess(elapsed, 20, "timeout must return promptly after tree-kill")
        self.assertNotEqual(result.returncode, 0)

    def test_timeout_kills_whole_child_tree(self) -> None:
        pidfile = self._tmp / "child.pid"
        witness = _watch_tree(self, pidfile)
        started = time.monotonic()
        result = self._run(GRANDCHILD_CODE, timeout=2, args=(str(pidfile),))
        if witness is not None:
            witness.require_bound(before=started + 2)
        self.assertTrue(result.timed_out)
        pid = pidfile.read_text().strip()
        self.assertTrue(pid.isdigit())
        # Give POSIX a moment to reap after the group signal.
        for _ in range(50):
            if not _pid_alive(int(pid), witness):
                break
            time.sleep(0.1)
        self.assertFalse(_pid_alive(int(pid), witness), "grandchild must not outlive the killed tree")

    @unittest.skipUnless(os.name == "nt", "requires native Windows Job Object")
    def test_job_assignment_failure_prevents_child_execution(self) -> None:
        marker = self._tmp / "executed"
        with patch("deploom_mcp._windows_job.WindowsJob.attach_and_resume", side_effect=OSError("fixture")):
            with self.assertRaisesRegex(OSError, "fixture"):
                self._run("from pathlib import Path; Path('executed').touch()")
        self.assertFalse(marker.exists())

    def test_output_is_bounded_tail(self) -> None:
        result = self._run(LONG_LINE_CODE, max_output_bytes=4096)
        self.assertEqual(result.returncode, 0)
        self.assertLessEqual(len(result.stdout), 4096)
        self.assertEqual(result.stdout, "x" * len(result.stdout))


class ProcessRunnerAsyncTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self._tmp = Path(tempfile.mkdtemp(prefix="pr-async-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(self._tmp, True))

    async def _run(self, code: str, *, timeout: float = 30, cancel_event=None, args: tuple = ()):
        return await run_process_async(
            [sys.executable, "-c", code, *args],
            cwd=str(self._tmp),
            env=dict(os.environ),
            timeout=timeout,
            cancel_event=cancel_event,
        )

    async def test_success_async(self) -> None:
        result = await self._run("print('ok')")
        self.assertEqual(result.returncode, 0)
        self.assertIn("ok", result.stdout)

    async def test_timeout_async_kills_and_reports(self) -> None:
        start = time.monotonic()
        result = await self._run(SLEEP_CODE, timeout=2)
        self.assertLess(time.monotonic() - start, 20)
        self.assertTrue(result.timed_out)

    async def test_cancel_event_kills_process_and_returns(self) -> None:
        pidfile = self._tmp / "child.pid"
        witness = _watch_tree(self, pidfile)
        cancel = asyncio.Event()
        start = time.monotonic()
        task = asyncio.create_task(self._run(GRANDCHILD_CODE, cancel_event=cancel, args=(str(pidfile),)))
        try:
            await _await_tree_ready(pidfile, witness)
            cancelled_at = time.monotonic()
            cancel.set()
            result = await task
        finally:
            await _close_fixture_task(task)
        self.assertLess(time.monotonic() - start, 20)
        if witness is not None:
            self.assertLess(witness.bound_at, cancelled_at)
            witness.require_bound(before=cancelled_at)
        self.assertFalse(result.timed_out, "a requested cancel is not a timeout")
        self.assertNotEqual(result.returncode, 0)
        pid = pidfile.read_text().strip()
        self.assertTrue(pid.isdigit())
        for _ in range(50):
            if not _pid_alive(int(pid), witness):
                break
            await asyncio.sleep(0.1)
        self.assertFalse(_pid_alive(int(pid), witness), "cooperative cancel must kill the whole tree")

    async def test_task_cancellation_kills_process_whole_tree(self) -> None:
        pidfile = self._tmp / "child.pid"
        witness = _watch_tree(self, pidfile)
        task = asyncio.create_task(self._run(GRANDCHILD_CODE, args=(str(pidfile),)))
        try:
            await _await_tree_ready(pidfile, witness)
            cancelled_at = time.monotonic()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        finally:
            await _close_fixture_task(task)
        if witness is not None:
            self.assertLess(witness.bound_at, cancelled_at)
            witness.require_bound(before=cancelled_at)
        for _ in range(50):
            if pidfile.exists() and pidfile.read_text().strip().isdigit():
                break
            await asyncio.sleep(0.1)
        pid = pidfile.read_text().strip()
        self.assertTrue(pid.isdigit())
        for _ in range(50):
            if not _pid_alive(int(pid), witness):
                break
            await asyncio.sleep(0.1)
        self.assertFalse(_pid_alive(int(pid), witness), "task cancellation must kill the whole tree")

    async def test_cancel_after_parent_exit_during_cleanup(self) -> None:
        for cooperative in (False, True):
            with self.subTest(cooperative=cooperative):
                await self._cancel_after_parent_exit(cooperative)

    async def _cancel_after_parent_exit(self, cooperative):
        pidfile = self._tmp / f"exiting-{cooperative}.pid"
        witness = _watch_tree(self, pidfile)
        cleanup_entered = asyncio.Event()
        release_cleanup = threading.Event()
        cancel = asyncio.Event() if cooperative else None
        loop = asyncio.get_running_loop()

        def wait_for_cancellation():
            loop.call_soon_threadsafe(cleanup_entered.set)
            if not release_cleanup.wait(3):
                raise AssertionError("test did not release cleanup")

        def stop_tree(proc, job, deadline, **kwargs):
            try:
                wait_for_cancellation()
            finally:
                _stop_tree(proc, job, deadline, **kwargs)

        with subprocess.Popen([sys.executable, "-c", SLEEP_CODE]) as control:
            try:
                with ExitStack() as stack:
                    linux = sys.platform == "linux"
                    if linux:
                        from deploom_mcp._linux_owned_process import LinuxOwnedProcess
                        finish = LinuxOwnedProcess.finish

                        def finish_tree(owner, proc, deadline):
                            wait_for_cancellation()
                            return finish(owner, proc, deadline)

                        stack.enter_context(patch.object(LinuxOwnedProcess, "finish", finish_tree))
                    else:
                        stack.enter_context(patch("deploom_mcp.process_runner._stop_tree", side_effect=stop_tree))
                    task = asyncio.create_task(self._run(EXITING_PARENT, cancel_event=cancel, args=(str(pidfile),)))
                    try:
                        await _await_tree_ready(pidfile, witness)
                        pid = int(pidfile.read_text(encoding="ascii"))
                        if linux:
                            metadata = json.loads(pidfile.with_suffix(".tree.json").read_text(encoding="ascii"))
                            parent_fd, child_fd = (os.pidfd_open(p) for p in (metadata["parent"], pid))
                            stack.callback(os.close, parent_fd)
                            stack.callback(os.close, child_fd)
                            parent_watch = select.poll()
                            parent_watch.register(parent_fd, select.POLLIN)
                            child_watch = select.poll()
                            child_watch.register(child_fd, select.POLLIN)
                            self.assertFalse(parent_watch.poll(0))
                            self.assertFalse(child_watch.poll(0))
                        pidfile.with_suffix(".exit").touch()
                        await asyncio.wait_for(cleanup_entered.wait(), timeout=5)
                        if witness is not None:
                            self.assertFalse(witness.handles["parent"].alive())
                            self.assertTrue(witness.handles["child"].alive())
                        elif linux:
                            self.assertTrue(parent_watch.poll(0))
                        else:
                            metadata = json.loads(pidfile.with_suffix(".tree.json").read_text(encoding="ascii"))
                            if hasattr(os, "waitid"):
                                self.assertIsNotNone(os.waitid(
                                    os.P_PID, metadata["parent"], os.WEXITED | os.WNOHANG | os.WNOWAIT,
                                ))
                            self.assertTrue(_pid_alive(pid))
                        if cancel is not None:
                            cancel.set()
                        else:
                            task.cancel()
                            await asyncio.sleep(0)
                            task.cancel()
                        await asyncio.sleep(0)
                        self.assertFalse(task.done(), "ownership must survive cancellation")
                        release_cleanup.set()
                        if cancel is not None:
                            result = await asyncio.wait_for(task, timeout=10)
                            self.assertNotEqual(result.returncode, 0)
                            self.assertFalse(result.timed_out)
                        else:
                            with self.assertRaises(asyncio.CancelledError):
                                await asyncio.wait_for(task, timeout=10)
                        if linux:
                            self.assertTrue(child_watch.poll(0))
                        else:
                            reaped = time.monotonic() + 3
                            while witness is None and _pid_alive(pid) and time.monotonic() < reaped:
                                await asyncio.sleep(.05)
                            self.assertFalse(_pid_alive(pid, witness))
                        self.assertIsNone(control.poll(), "unrelated child must stay alive")
                    finally:
                        release_cleanup.set()
                        await _close_fixture_task(task)
            finally:
                control.kill()

    @unittest.skipUnless(sys.platform == "linux" and hasattr(os, "pidfd_open"), "requires Linux pidfds")
    async def test_nested_worker_probe_stays_owned_on_outer_cancellation(self) -> None:
        pidfile = self._tmp / "nested.pid"
        nested_worker = (
            "import os, sys\n"
            "sys.path.insert(0, sys.argv[1])\n"
            "from deploom_mcp.process_runner import run_process\n"
            "probe = run_process([sys.executable, '-c', sys.argv[2], sys.argv[3]], "
            "cwd=os.getcwd(), env=dict(os.environ), timeout=float(sys.argv[4]), inherit_worker_group=True)\n"
            "assert probe.timed_out and probe.returncode != 0\n"
            "print('worker still running')\n"
        )
        leaf = (
            "import os, sys, time; from pathlib import Path; "
            "ready = Path(sys.argv[1]); pending = ready.with_suffix('.tmp'); "
            "pending.write_text(f'{os.getpid()} {os.getppid()}'); pending.replace(ready); time.sleep(8)"
        )
        args = (str(ROOT / "src"), leaf, str(pidfile))
        task = asyncio.create_task(self._run(nested_worker, args=(*args, "7")))
        pidfd = None
        try:
            deadline = time.monotonic() + 5
            while not pidfile.is_file():
                self.assertLess(time.monotonic(), deadline, "nested probe failed to start")
                await asyncio.sleep(.01)
            child, worker = (int(value) for value in pidfile.read_text().split())
            pidfd = os.pidfd_open(child)
            watcher = select.poll()
            watcher.register(pidfd, select.POLLIN)
            self.assertFalse(watcher.poll(0), "nested child must be live before cancellation")
            self.assertEqual(os.getpgid(child), worker)
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertTrue(watcher.poll(0), "nested child must exit before cancellation returns")
        finally:
            if pidfd is not None:
                if not watcher.poll(0):
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                os.close(pidfd)
            await _close_fixture_task(task)

        result = await self._run(nested_worker, args=(*args, ".3"))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("worker still running", result.stdout)

    @unittest.skipUnless(sys.platform == "linux" and hasattr(os, "pidfd_open"), "requires Linux pidfds")
    async def test_independent_session_is_reaped_after_parent_exit(self) -> None:
        pidfile = self._tmp / "detached.pid"
        code = EXITING_PARENT.replace(
            "p = subprocess.Popen([me, '-c', 'import time; time.sleep(120)'])",
            "p = subprocess.Popen([me, '-c', 'import time; time.sleep(8)'], "
            "start_new_session=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)",
        )
        _watch_tree(self, pidfile)
        task = asyncio.create_task(self._run(code, args=(str(pidfile),)))
        pidfd = None
        try:
            await _await_tree_ready(pidfile, None)
            metadata = json.loads(pidfile.with_suffix(".tree.json").read_text(encoding="ascii"))
            child, parent = metadata["child"], metadata["parent"]
            pidfd = os.pidfd_open(child)
            watcher = select.poll()
            watcher.register(pidfd, select.POLLIN)
            self.assertFalse(watcher.poll(0))
            self.assertEqual(os.getsid(child), child)
            self.assertNotEqual(os.getsid(parent), child)
            pidfile.with_suffix(".exit").touch()
            result = await asyncio.wait_for(task, timeout=8)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue(watcher.poll(0), "successful return requires the detached child to exit")
        finally:
            if pidfd is not None:
                if not watcher.poll(0):
                    signal.pidfd_send_signal(pidfd, signal.SIGKILL)
                os.close(pidfd)
            await _close_fixture_task(task)

    async def test_task_cancellation_while_worker_is_queued_does_not_spawn(self) -> None:
        queued = asyncio.Event()

        async def wait_for_executor(*args, **kwargs):
            queued.set()
            await asyncio.Future()

        with patch("deploom_mcp.process_runner.asyncio.to_thread", side_effect=wait_for_executor), \
             patch("deploom_mcp.process_runner.subprocess.Popen") as spawn:
            task = asyncio.create_task(self._run(SLEEP_CODE))
            try:
                await asyncio.wait_for(queued.wait(), timeout=5)
                task.cancel()
                await asyncio.sleep(0)
                self.assertTrue(task.done(), "cancellation must not await an executor slot")
                with self.assertRaises(asyncio.CancelledError):
                    await task
            finally:
                await _close_fixture_task(task)
        spawn.assert_not_called()

    async def test_timeout_while_executor_slot_is_held_does_not_spawn(self) -> None:
        loop = asyncio.get_running_loop()
        worker_ready = asyncio.Event()
        release_worker = threading.Event()

        def occupy_executor():
            loop.call_soon_threadsafe(worker_ready.set)
            release_worker.wait(5)

        with ThreadPoolExecutor(max_workers=1) as executor:
            loop.set_default_executor(executor)
            occupied = loop.run_in_executor(None, occupy_executor)
            try:
                await asyncio.wait_for(worker_ready.wait(), timeout=2)
                with patch("deploom_mcp.process_runner.subprocess.Popen") as spawn:
                    result = await asyncio.wait_for(self._run(SLEEP_CODE, timeout=.1), timeout=2)
                    self.assertTrue(result.timed_out)
                    self.assertFalse(occupied.done(), "result must arrive while the only slot is occupied")
                    release_worker.set()
                    await occupied
                    await loop.run_in_executor(None, lambda: None)
                    spawn.assert_not_called()
            finally:
                release_worker.set()
                await occupied

    async def test_pre_cancelled_event_does_not_spawn(self) -> None:
        cancel = asyncio.Event()
        cancel.set()
        with patch("deploom_mcp.process_runner.subprocess.Popen") as spawn:
            result = await self._run(SLEEP_CODE, cancel_event=cancel)
        spawn.assert_not_called()
        self.assertNotEqual(result.returncode, 0)

    def test_lost_process_identity_never_signals_group(self) -> None:
        for error in (ProcessLookupError, ChildProcessError):
            with self.subTest(error=error):
                proc = Mock(pid=42)
                with patch("deploom_mcp.process_runner.os.name", "posix"), \
                     patch("deploom_mcp._posix_wait.waitable_child_exited", side_effect=error), \
                     patch("deploom_mcp.process_runner.os.killpg", create=True) as kill:
                    with self.assertRaisesRegex(RuntimeError, "PROCESS_TREE_STOP_UNCONFIRMED"):
                        _stop_tree(proc, None, time.monotonic() + 2)
                kill.assert_not_called()
                proc.wait.assert_called_once()

    def test_darwin_denied_group_signal_requires_no_live_members(self) -> None:
        for member_state in ("Z+", "S"):
            with self.subTest(member_state=member_state):
                proc = Mock(pid=42)
                observed = subprocess.CompletedProcess([], 0, stdout=f"42 {member_state}\n43 S\n")
                with patch("deploom_mcp.process_runner.sys.platform", "darwin"), \
                     patch("deploom_mcp.process_runner._parent_exited", return_value=True), \
                     patch("deploom_mcp.process_runner.signal.SIGKILL", 9, create=True), \
                     patch("deploom_mcp.process_runner.os.killpg", side_effect=PermissionError, create=True), \
                     patch("deploom_mcp.process_runner.subprocess.run", return_value=observed):
                    if member_state == "S":
                        with self.assertRaisesRegex(RuntimeError, "PROCESS_TREE_STOP_UNCONFIRMED"):
                            _stop_tree(proc, None, time.monotonic() + 2)
                    else:
                        _stop_tree(proc, None, time.monotonic() + 2)
                proc.wait.assert_called_once()

    def test_unconfirmed_stop_has_explicit_error(self) -> None:
        proc = Mock()
        proc.wait.side_effect = subprocess.TimeoutExpired("fixture", 1)
        job = Mock(attached=True)
        with self.assertRaisesRegex(RuntimeError, "PROCESS_TREE_STOP_UNCONFIRMED"):
            _stop_tree(proc, job, time.monotonic() + 1)

    @unittest.skipUnless(sys.platform == "linux", "requires Linux subreaper")
    async def test_unavailable_linux_backend_rejects_before_spawn(self) -> None:
        with patch("deploom_mcp._linux_owned_process.os.memfd_create", side_effect=OSError), \
             patch("deploom_mcp.process_runner.subprocess.Popen") as spawn:
            with self.assertRaisesRegex(RuntimeError, "PROCESS_TREE_OWNERSHIP_UNAVAILABLE"):
                await self._run(SLEEP_CODE)
        spawn.assert_not_called()

    @unittest.skipUnless(sys.platform == "linux", "requires Linux subreaper")
    def test_exit_without_an_ownership_receipt_is_not_success(self) -> None:
        from deploom_mcp._linux_owned_process import LinuxOwnedProcess

        owner = LinuxOwnedProcess([sys.executable])
        self.addCleanup(owner.close)
        owner.launch({"env": dict(os.environ)})
        owner.attach()
        helper = Mock(returncode=0)
        with self.assertRaisesRegex(RuntimeError, "PROCESS_TREE_STOP_UNCONFIRMED"):
            owner.finish(helper, time.monotonic() + 1)
        helper.wait.assert_called_once()

    async def test_many_calls_succeed_after_previous_cancellation(self) -> None:
        cancel = asyncio.Event()
        asyncio.get_event_loop().call_later(0.2, cancel.set)
        await self._run(SLEEP_CODE, timeout=30, cancel_event=cancel)
        result = await self._run("print('after')")
        self.assertEqual(result.returncode, 0)
        self.assertIn("after", result.stdout)


if __name__ == "__main__":
    unittest.main()
