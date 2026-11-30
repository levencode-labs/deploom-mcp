#!/usr/bin/env python3
"""Shared subprocess runner for the planner process with hardening.

Both the synchronous CLI/unit path and the asynchronous MCP path run the
planner through this module so every caller gets the same guarantees:

* Windows Jobs and Linux subreapers confirm descendant cleanup before returning;
* stdout/stderr are captured with a hard memory budget (tail kept, overflow
  discarded) so a noisy child can never exhaust the host;
* a timeout is reported explicitly (``timed_out``) and never surfaces as a
  generic failure.
"""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, replace
from typing import Dict, List, Optional
from deploom_mcp.process_errors import ProcessRunnerError

_DEFAULT_MAX_OUTPUT_BYTES = 256 * 1024


def supports_owned_process_tree() -> bool:
    return os.name == "nt" or sys.platform == "linux"


@dataclass(frozen=True)
class ProcessRun:
    """Outcome of one child invocation."""

    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = False


class _TailBuffer:
    """Bounded byte buffer that keeps only the tail of a stream."""

    __slots__ = ("_tail", "_cap", "_overflow")

    def __init__(self, cap: int) -> None:
        self._tail = bytearray()
        self._cap = max(1, int(cap))
        self._overflow = 0

    def append(self, chunk: bytes) -> None:
        if not chunk:
            return
        self._tail.extend(chunk)
        excess = len(self._tail) - self._cap
        if excess > 0:
            del self._tail[:excess]
            self._overflow += excess

    def total(self) -> int:
        return self._overflow + len(self._tail)

    def text(self, max_chars: Optional[int] = None) -> str:
        text = bytes(self._tail).decode("utf-8", errors="replace")
        if max_chars is not None and len(text) > max_chars:
            text = text[-max_chars:]
        return text


def _parent_exited(proc) -> bool:
    if os.name == "nt":
        return proc.poll() is not None
    from ._posix_wait import waitable_child_exited

    return waitable_child_exited(proc.pid)


def _drain_available(streams) -> bool:
    activity = False
    for stream, buffer in streams:
        if stream.closed:
            continue
        chunk = stream.read(65536)
        if chunk is None:
            continue
        activity = True
        if chunk:
            buffer.append(chunk)
        else:
            stream.close()
    return activity


def _darwin_group_is_quiet(pgid: int) -> bool:
    """Distinguish a zombie-only group from a denied signal to a live group."""
    try:
        snapshot = subprocess.run(
            ["/bin/ps", "-A", "-o", "pgid=", "-o", "stat="],
            env={"LC_ALL": "C"}, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, encoding="ascii", timeout=1, check=True,
        )
        rows = [line.split() for line in snapshot.stdout.splitlines() if line.strip()]
        return bool(rows) and all(len(row) == 2 and row[0].isdigit() for row in rows) and all(
            int(group) != pgid or state.startswith("Z") for group, state in rows
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return False


def _stop_tree(proc, job, deadline, *, owns_posix_group=True) -> None:
    try:
        if job is None and owns_posix_group:
            try:
                parent_exited = _parent_exited(proc)
            except (ChildProcessError, ProcessLookupError) as exc:
                raise ProcessRunnerError("PROCESS_TREE_STOP_UNCONFIRMED") from exc
            except OSError as exc:
                raise ProcessRunnerError("PROCESS_TREE_STOP_UNCONFIRMED") from exc
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            except PermissionError as exc:
                if not (sys.platform == "darwin" and parent_exited and _darwin_group_is_quiet(proc.pid)):
                    raise ProcessRunnerError("PROCESS_TREE_STOP_UNCONFIRMED") from exc
            except OSError as exc:
                raise ProcessRunnerError("PROCESS_TREE_STOP_UNCONFIRMED") from exc
        elif job is not None and job.attached:
            try:
                job.stop(deadline)
            except OSError as exc:
                raise ProcessRunnerError("PROCESS_TREE_STOP_UNCONFIRMED") from exc
        else:
            # A nested probe owns only its direct child. On Windows this branch
            # means Job assignment failed before any child code executed.
            proc.kill()
    finally:
        try:
            proc.wait(timeout=max(0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired as exc:
            raise ProcessRunnerError("PROCESS_TREE_STOP_UNCONFIRMED") from exc


def _run_owned_process(argv, *, cwd, env, deadline, max_output_bytes, stop=None,
                 inherit_worker_group=False) -> ProcessRun:
    out = _TailBuffer(max_output_bytes)
    err = _TailBuffer(max_output_bytes)
    if stop is not None and stop.is_set():
        return ProcessRun(-1, "", "")

    proc = None
    job = None
    linux_owner = None
    returncode = None
    streams = []
    ready_to_drain = False
    owns_posix_group = True
    try:
        launch_argv = argv
        if sys.platform == "linux":
            from ._linux_owned_process import LinuxOwnedProcess

            linux_owner = LinuxOwnedProcess(argv)
            kwargs = {"start_new_session": True, "env": env}
            launch_argv = linux_owner.launch(kwargs)
        elif os.name == "nt":
            from ._windows_job import WindowsJob

            job = WindowsJob()
            kwargs = {"creationflags": subprocess.CREATE_NO_WINDOW | 0x00000004, "env": env}  # CREATE_SUSPENDED
        else:
            # Probes launched by a private worker session leader stay within
            # that session's group so the worker's supervisor can stop them.
            owns_posix_group = not (inherit_worker_group and os.getpid() == os.getsid(0))
            kwargs = {"start_new_session": owns_posix_group, "env": env}
        if deadline is not None and time.monotonic() >= deadline:
            return ProcessRun(-1, "", "", timed_out=True)
        if stop is not None and stop.is_set():
            return ProcessRun(-1, "", "")
        proc = subprocess.Popen(
            launch_argv, cwd=cwd, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0, **kwargs,
        )
        if linux_owner is not None:
            linux_owner.attach()
        elif job is not None:
            job.attach_and_resume(proc)
        streams = [(proc.stdout, out), (proc.stderr, err)]
        for stream, _ in streams:
            os.set_blocking(stream.fileno(), False)
        ready_to_drain = True
        while not _parent_exited(proc):
            delay = .05 if deadline is None else min(.05, deadline - time.monotonic())
            if delay <= 0 or (stop is not None and stop.is_set()):
                break
            if not _drain_available(streams):
                if stop is None:
                    time.sleep(delay)
                elif stop.wait(delay):
                    break
    finally:
        try:
            if proc is not None:
                cleanup_deadline = time.monotonic() + 5
                if linux_owner is not None:
                    returncode = linux_owner.finish(proc, cleanup_deadline)
                else:
                    _stop_tree(proc, job, cleanup_deadline, owns_posix_group=owns_posix_group)
                    returncode = proc.returncode
                if ready_to_drain:
                    while not all(stream.closed for stream, _ in streams):
                        remaining = cleanup_deadline - time.monotonic()
                        if remaining <= 0:
                            raise ProcessRunnerError("PROCESS_TREE_STOP_UNCONFIRMED")
                        if not _drain_available(streams):
                            time.sleep(min(.05, remaining))
        finally:
            if linux_owner is not None:
                linux_owner.close()
            if job is not None:
                job.close()
            if proc is not None:
                proc.stdout.close()
                proc.stderr.close()

    timed_out = deadline is not None and time.monotonic() >= deadline
    return ProcessRun(returncode, out.text(), err.text(), timed_out=timed_out)


def _run_process(argv, **kwargs) -> ProcessRun:
    # The Linux supervisor also runs as an isolated stdlib-only script. Keep its
    # receipt exception local there and translate only at the owning parent.
    from deploom_mcp._linux_owned_process import LinuxOwnedProcessError

    try:
        return _run_owned_process(argv, **kwargs)
    except LinuxOwnedProcessError as exc:
        raise ProcessRunnerError(str(exc)) from exc


def run_process(
    argv: List[str],
    *,
    cwd: str,
    env: Dict[str, str],
    timeout: Optional[float] = None,
    max_output_bytes: int = _DEFAULT_MAX_OUTPUT_BYTES,
    inherit_worker_group: bool = False,
) -> ProcessRun:
    """Run a child, optionally keeping a leaf probe in its POSIX worker group."""
    deadline = None if timeout is None else time.monotonic() + timeout
    return _run_process(
        argv, cwd=cwd, env=env, deadline=deadline, max_output_bytes=max_output_bytes,
        inherit_worker_group=inherit_worker_group,
    )


async def run_process_async(
    argv: List[str],
    *,
    cwd: str,
    env: Dict[str, str],
    timeout: Optional[float] = None,
    max_output_bytes: int = _DEFAULT_MAX_OUTPUT_BYTES,
    cancel_event: Optional[asyncio.Event] = None,
) -> ProcessRun:
    """Include executor queue time in the timeout and retain ownership through cleanup."""
    deadline = None if timeout is None else time.monotonic() + timeout

    def remaining_time():
        return None if deadline is None else max(0, deadline - time.monotonic())

    if cancel_event is not None and cancel_event.is_set():
        return ProcessRun(-1, "", "")
    stop = threading.Event()
    launch_lock = threading.Lock()
    started = False

    def execute():
        nonlocal started
        with launch_lock:
            remaining = remaining_time()
            if remaining == 0:
                return ProcessRun(-1, "", "", timed_out=True)
            if stop.is_set():
                return ProcessRun(-1, "", "")
            started = True
        return _run_process(
            argv, cwd=cwd, env=env, deadline=deadline, max_output_bytes=max_output_bytes, stop=stop,
        )

    def request_stop() -> bool:
        with launch_lock:
            stop.set()
            return started

    worker = asyncio.create_task(asyncio.to_thread(execute))
    cancel_wait = None
    try:
        pending = [worker]
        if cancel_event is not None:
            cancel_wait = asyncio.create_task(cancel_event.wait())
            pending.append(cancel_wait)
        done, _ = await asyncio.wait(
            pending, timeout=remaining_time(), return_when=asyncio.FIRST_COMPLETED,
        )
        timed_out = not done
        if (timed_out or (cancel_event is not None and cancel_event.is_set())) and not request_stop():
            worker.cancel()
            return ProcessRun(-1, "", "", timed_out=timed_out)
        result = await asyncio.shield(worker)
        if timed_out:
            return replace(result, timed_out=True)
        if cancel_event is not None and cancel_event.is_set() and result.returncode == 0:
            return ProcessRun(-1, result.stdout, result.stderr, result.timed_out)
        return result
    except asyncio.CancelledError:
        if not request_stop():
            worker.cancel()
            raise
        while not worker.done():
            try:
                await asyncio.shield(worker)
            except asyncio.CancelledError:
                # Repeated cancellation still cannot release ownership early.
                pass
        worker.result()  # A cleanup failure is surfaced independently of cancellation.
        raise
    finally:
        if cancel_wait is not None:
            cancel_wait.cancel()
