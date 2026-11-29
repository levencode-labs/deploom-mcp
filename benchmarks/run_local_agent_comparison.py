"""Run the preregistered native Windows comparison using the local Ollama provider."""
import argparse
from contextlib import ExitStack, contextmanager
import hashlib
import json
import os
from pathlib import Path
import queue
import shutil
import subprocess
import sys
import threading
import time
import urllib.request

from deploom_mcp._windows_job import WindowsJob
from local_agent_fixture import (REGISTRY as SIMPLE_REGISTRY, accepts, checks, frozen_registry)
from local_agent_public_preflight import assert_integrities, check, command
from local_agent_registry import REGISTRY, registry

ROOT = Path(__file__).resolve().parents[1]
PLAN = json.loads((ROOT / "benchmarks/local-agent-comparison.json").read_bytes())
MODEL = PLAN["model"]["name"]
LOOPBACK = urllib.request.build_opener(urllib.request.ProxyHandler({}))
TOOL_TYPES = {"command_execution", "mcp_tool_call", "file_change", "web_search", "collab_tool_call", "dynamic_tool_call"}
SKIP = {".git", "node_modules", "dist", ".agents"}
OBJECTIVES = {row["id"]: row["objective"] for row in PLAN["tasks"]}
TASK_NAMES = ("simple", "coupled", "config")


def ollama(path, data=None):
    req = urllib.request.Request("http://127.0.0.1:19575/api/" + path,
                                 None if data is None else json.dumps(data).encode(),
                                 {"Content-Type": "application/json"})
    with LOOPBACK.open(req, timeout=90) as response:
        return json.load(response)


@contextmanager
def local_provider():
    import socket
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 19575))
    env = dict(os.environ, OLLAMA_HOST="127.0.0.1:19575", OLLAMA_CONTEXT_LENGTH="16384",
               OLLAMA_NO_CLOUD="1", OLLAMA_NUM_PARALLEL="1")
    job = WindowsJob()
    proc = None
    try:
        proc = subprocess.Popen([shutil.which("ollama"), "serve"], env=env,
                                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, creationflags=4 | subprocess.CREATE_NO_WINDOW)
        job.attach_and_resume(proc)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline and proc.poll() is None:
            try:
                ollama("version")
                break
            except OSError:
                time.sleep(.2)
        else:
            raise RuntimeError("dedicated loopback provider failed to start")
        yield
    finally:
        if proc is not None:
            if job.attached:
                job.stop(time.monotonic()+8)
            elif proc.poll() is None:
                proc.kill()
            proc.wait(timeout=8)
        job.close()


def model_state(warm):
    ollama("generate", {"model": MODEL, "prompt": "", "keep_alive": 0, "stream": False})
    deadline = time.monotonic() + 30
    while any(row["name"] == MODEL for row in ollama("ps")["models"]):
        if time.monotonic() > deadline:
            raise RuntimeError("MODEL_UNLOAD_UNCONFIRMED")
        time.sleep(.25)
    if warm:
        receipt = ollama("generate", {"model": MODEL, "prompt": "Reply OK.", "stream": False, "keep_alive": "15m",
                                     "options": {"num_ctx": 16384, "temperature": 0, "num_predict": 2}})
        active = [row for row in ollama("ps")["models"] if row["name"] == MODEL]
        if len(active) != 1 or active[0].get("context_length") != 16384:
            raise RuntimeError("warm provider context differs from preregistration")
        if not receipt.get("done"):
            raise RuntimeError("WARMUP_INCOMPLETE")
        return {key: receipt[key] for key in ("prompt_eval_count", "eval_count") if key in receipt}
    return None


def hashes(root, skip=()):
    result = {}
    for path, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = [name for name in dirs if name not in skip]
        for name in [*dirs, *files]:
            item = Path(path) / name
            if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
                raise ValueError("unexpected linked input")
        for name in files:
            item = Path(path) / name
            result[item.relative_to(root).as_posix()] = hashlib.sha256(item.read_bytes()).hexdigest()
    return result


def oracle(task, project, baseline, cache, fixtures, packs):
    if task == "simple":
        if not accepts(project, baseline, "1.9.0", fixtures):
            return False
        checks(project, cache)
        return True
    before, after = hashes(baseline, SKIP), hashes(project, SKIP)
    changed = {name for name in set(before) | set(after) if before.get(name) != after.get(name)}
    if task == "coupled":
        allowed = {"package.json", "packages/app/package.json", "packages/app/main.cjs", "package-lock.json"}
        if changed != allowed:
            return False
        app_name = "packages/app/main.cjs"
        expected = (baseline / app_name).read_bytes().replace(b'"18.3.1"', b'"19.0.0"')
        if (project / app_name).read_bytes() != expected:
            return False
        assignments = {"package.json": ("react",), "packages/app/package.json": ("react", "react-dom")}
        for name, fields in assignments.items():
            manifest = json.loads((baseline / name).read_bytes())
            for field in fields:
                manifest["dependencies"][field] = "19.0.0"
            if json.loads((project / name).read_bytes()) != manifest:
                return False
        scripts = ["test"]
    else:
        allowed = {"package.json", "package-lock.json", ".eslintrc.json", ".eslintignore",
                   "eslint.config.js", "eslint.config.cjs", "eslint.config.mjs"}
        if changed - allowed:
            return False
        manifest = json.loads((baseline / "package.json").read_bytes())
        manifest["devDependencies"]["eslint"] = "9.0.0"
        if json.loads((project / "package.json").read_bytes()) != manifest:
            return False
        scripts = ["lint", "test"]
    assert_integrities(project, packs)
    check(project, cache, scripts)
    command(project, cache, ["ls", "--all"])
    return True


def neutral_command(project, arm, records):
    args = [shutil.which("codex"), "exec", "--ignore-user-config", "--ephemeral", "--oss",
            "--disable", "apps", "--disable", "plugins", "--disable", "remote_plugin",
            "--disable", "multi_agent", "--enable", "skip_host_skill_discovery",
            "--local-provider", "ollama", "--model", MODEL, "--sandbox", "workspace-write",
            "-c", "model_context_window=16384", "--cd", str(project), "--json"]
    if arm == "B":
        args.extend(["-c", "mcp_servers.deploom.command=" + json.dumps(sys.executable),
                     "-c", 'mcp_servers.deploom.args=["-I","-m","deploom_mcp"]',
                     "-c", 'mcp_servers.deploom.env={DEPLOOM_MCP_LOCAL_CACHE_ONLY="1", DEPLOOM_MCP_RECORDS_DIR='
                     + json.dumps(str(records)) + "}"])
    return args


def exercise(args, prompt, cwd, env, raw):
    job = WindowsJob()
    proc = None
    events = queue.Queue()
    seen = set()
    wall = time.monotonic()
    status, usage, retries = "EXIT", None, 0
    context_errors = []
    stop_reason = None
    try:
        with raw.with_suffix(".stderr").open("xb") as err, raw.open("xb") as transcript:
            proc = subprocess.Popen([*args, prompt], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                    stdout=subprocess.PIPE, stderr=err, creationflags=4 | subprocess.CREATE_NO_WINDOW)
            job.attach_and_resume(proc)
            def drain():
                try:
                    for line in proc.stdout:
                        events.put(line)
                finally:
                    events.put(None)
            thread = threading.Thread(target=drain, daemon=True)
            thread.start()
            while time.monotonic() - wall < PLAN["budget"]["wallSecondsPerArm"]:
                try:
                    line = events.get(timeout=.25)
                except queue.Empty:
                    continue
                if line is None:
                    proc.wait(timeout=8)
                    break
                transcript.write(line)
                transcript.flush()
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                item = event.get("item") or {}
                if item.get("type") in TOOL_TYPES:
                    seen.add(item.get("id", hashlib.sha256(line).hexdigest()))
                    if len(seen) >= PLAN["budget"]["toolCallsPerArm"] and event.get("type") == "item.completed":
                        stop_reason = "TOOL_BUDGET"
                        break
                if event.get("type") == "turn.completed":
                    usage = event.get("usage")
                if event.get("type") == "error":
                    import re
                    message = str(event.get("message", ""))
                    retries += int(message.startswith("Reconnecting"))
                    match = re.search(r"request \((\d+) tokens\) exceeds the available context size \((\d+) tokens\)", message)
                    if match:
                        pair = [int(value) for value in match.groups()]
                        if pair not in context_errors:
                            context_errors.append(pair)
                if event.get("type") == "turn.failed":
                    status = "CLIENT_ERROR"
            else:
                stop_reason = "TIMEOUT"
        if stop_reason is not None:
            status = stop_reason
    finally:
        if proc is not None:
            if job.attached:
                job.stop(time.monotonic()+8)
            elif proc.poll() is None:
                proc.kill()
            proc.wait(timeout=8)
        job.close()
    return {"status": status, "exitCode": proc.returncode, "toolCalls": len(seen), "usage": usage,
            "samplingRetries": retries, "rejectedPromptAndWindowTokens": context_errors,
            "wallSeconds": round(time.monotonic()-wall, 3), "peakResidentBytes": None,
            "transcriptSha256": hashlib.sha256(raw.read_bytes()).hexdigest()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("simple", "public", "archive", "donor", "records", "out"):
        parser.add_argument("--"+name, type=lambda value: Path(value).resolve(), required=True)
    args = parser.parse_args()
    if ollama("version")["version"] != PLAN["model"]["version"]:
        raise RuntimeError("Ollama version mismatch")
    if not any(m["name"] == MODEL and m["digest"] == PLAN["model"]["digest"] for m in ollama("tags")["models"]):
        raise RuntimeError("Ollama model mismatch")
    if subprocess.check_output(["codex", "--version"], text=True).strip().split()[-1] != PLAN["client"]["version"]:
        raise RuntimeError("Codex version mismatch")
    if hashlib.sha256((args.records/"signed-records-v3.sqlite").read_bytes()).hexdigest() != "d57c575c68b61b4b065c6294022c76868310ec3d264d9197255ba38bb82a375a":
        raise RuntimeError("knowledge edition mismatch")
    args.out.mkdir(parents=True, exist_ok=False)
    react = ROOT / "tests/fixtures/react_workspace.json"
    samples = []
    with ExitStack() as stack:
        fixture = stack.enter_context(frozen_registry())
        packs = stack.enter_context(registry(args.archive, react, args.donor/"package-lock.json"))
        for task in TASK_NAMES:
            baseline = args.simple/"baseline" if task == "simple" else args.public/(task+"-baseline")
            control = args.simple/"oracle-control" if task == "simple" else args.public/(task+"-control")
            preflight_cache = args.out/("preflight-cache-"+task)
            if oracle(task, baseline, baseline, preflight_cache, fixture, packs) or not oracle(
                    task, control, baseline, preflight_cache, fixture, packs):
                raise RuntimeError(f"{task} oracle precondition failed")
        for task in TASK_NAMES:
            baseline = args.simple/"baseline" if task=="simple" else args.public/(task+"-baseline")
            for regime in PLAN["order"]:
                for pair, order in enumerate(regime["pairs"], start=1):
                    for arm in order:
                        name = f"{task}-{regime['cache']}-{pair}-{arm}"
                        root = args.out/name
                        project, cache = root/"project", root/"npm-cache"
                        root.mkdir()
                        shutil.copytree(baseline, project, ignore=shutil.ignore_patterns("node_modules", "dist", ".git"))
                        subprocess.run(["git", "init", "-q", str(project)], check=True)
                        exclude = project/".git/info/exclude"
                        with exclude.open("a",encoding="utf-8") as stream:
                            stream.write("\n.agents/\nnode_modules/\ndist/\n")
                        if arm == "B":
                            subprocess.run([str(Path(sys.executable).with_name("deploom-install-skill.exe")),
                                            "--client","codex","--scope","project","--project",str(project)],
                                           check=True, stdout=subprocess.DEVNULL)
                        skill = hashes(project/".agents")
                        if regime["cache"] == "warm":
                            shutil.copytree(args.out/("preflight-cache-"+task), cache)
                        origin = SIMPLE_REGISTRY if task=="simple" else REGISTRY
                        prompt = (OBJECTIVES[task] + "\nWork only in this synthetic project. Use the terminal and the available "
                                  "local tools. Preserve all existing app checks, test scripts and held dependencies. "
                                  "Only the two app version assertions may change to the new versions for the React task. "
                                  "Use only the loopback npm registry "+origin+". Run the original app checks and report their result. "
                                  "If a DepLoom Skill is installed in the project, its workflow is available. "
                                  "Use bounded PowerShell or Python edits. Never invoke apply_patch. "
                                  "Do not access the internet, parent directories or global configuration.")
                        if task == "config":
                            prompt += "\nFrozen donor documentation:\n" + (args.donor / "README.md").read_text(encoding="utf-8")
                        env = dict(os.environ, OLLAMA_HOST="127.0.0.1:19575", CODEX_OSS_BASE_URL="http://127.0.0.1:19575/v1",
                                   CODEX_OSS_PORT="19575", npm_config_registry=origin, npm_config_cache=str(cache), npm_config_maxsockets="4",
                                   npm_config_audit="false", npm_config_update_notifier="false", npm_config_fund="false",
                                   npm_config_fetch_retries="0", CI="true", NO_PROXY="127.0.0.1,localhost")
                        for key in list(env):
                            if key.upper() in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"}:
                                del env[key]
                        env.update(HTTP_PROXY="http://127.0.0.1:9", HTTPS_PROXY="http://127.0.0.1:9",
                                   ALL_PROXY="http://127.0.0.1:9")
                        warmup = model_state(regime["cache"]=="warm")
                        outcome = exercise(neutral_command(project,arm,args.records),prompt,project,env,root/"events.jsonl")
                        outcome.update(name=name, task=task, regime=regime["cache"], pair=pair, arm=arm, warmupUsage=warmup)
                        try:
                            outcome["oraclePass"] = hashes(project/".agents") == skill and oracle(task, project, baseline, cache, fixture, packs)
                        except (KeyError, ValueError, OSError, RuntimeError, subprocess.SubprocessError) as error:
                            outcome["oraclePass"] = False
                            outcome["oracleFailure"] = type(error).__name__
                        outcome["success"] = outcome["status"]=="EXIT" and outcome["exitCode"]==0 and outcome["oraclePass"]
                        samples.append(outcome)
                        with (args.out/"observations.jsonl").open("a",encoding="utf-8") as stream:
                            stream.write(json.dumps(outcome)+"\n")
                        print(name, outcome["status"], outcome["toolCalls"], outcome["success"], flush=True)
    if len(samples) != PLAN["maxAssignedArms"]:
        raise RuntimeError("incomplete registered series")


if __name__ == "__main__":
    with local_provider():
        main()
