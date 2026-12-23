#!/usr/bin/env bash
set -euo pipefail

version=$1
venv="$RUNNER_TEMP/ownership-$version"
"python$version" -m venv "$venv"
source "$venv/bin/activate"
python -VV
python -c 'import platform, sys; assert platform.machine() == "arm64" and platform.python_version_tuple()[:2] == tuple(sys.argv[1].split("."))' "$version"
python -m pip install -e .
python -m unittest discover -s tests -p test_process_runner.py -v
python -c 'from deploom_mcp.process_runner import supports_owned_process_tree; assert not supports_owned_process_tree()'
PYTHONPATH=tests python -m unittest test_goal_current_proof_process.SupervisorTests.test_unavailable_tree_ownership_rejects_before_spawn_or_grant_consumption -v
