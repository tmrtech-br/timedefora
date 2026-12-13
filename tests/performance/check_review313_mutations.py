"""Check #313 mutations in disposable copies; no real backend or DB.

Usage: python tests/performance/check_review313_mutations.py [--playwright]
For --playwright start this worktree's frontend at 127.0.0.1:55494.
CT-01 mocks every API call; existing frontend/node_modules is required.
"""
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[2]
PERF = ROOT / "tests/performance"
SCRATCH = PERF / ".scratch313/mutations"
BASE = "eabf8e97100d967991c80ceb23b6fcd78b617ae0"


def original(relative):
    return subprocess.check_output(["git", "show", f"{BASE}:{relative}"], cwd=ROOT).decode("utf-8")


def run_case(name, command, cwd, env=None):
    result = subprocess.run(command, cwd=cwd, env=env, capture_output=True,
                            text=True, encoding="utf-8", errors="replace")
    log = SCRATCH / f"{name}.log"
    log.write_text(result.stdout + result.stderr, encoding="utf-8")
    # A broken harness does not count as a detected mutant.
    killed = (result.returncode == 1
              and ("FAILED" in result.stdout or "1 failed" in result.stdout)
              and any(marker in result.stdout for marker in
                      ("AssertionError", "Error: expect", "DID NOT RAISE"))
              and "Error during collection" not in result.stdout)
    if not killed:
        raise RuntimeError(f"{name}: survivor or harness failure; inspect {log}")
    print(f"{name}: mutant detected (exit 1)", flush=True)


def main():
    SCRATCH.mkdir(parents=True, exist_ok=True)
    cases = [
        ("F1", "load/k6_load.js", "test_review_313.py", "k6_no_unattested"),
        ("F2", "helpers/safety.py", "test_review_313.py", "pid_"),
        ("F3-python", "helpers/safety.py", "test_review_313.py", "reserved_port"),
        ("F4", "helpers/metrics.py", "test_review_313.py", "incompatible_role or role_cli"),
        ("F7", "helpers/agent_bench.py", "test_agent_capacity_benchmark.py",
         "fps_denominator_uses_effective_duration_not_configured"),
    ]
    for name, relative, test, selection in cases:
        copy = SCRATCH / name
        shutil.copytree(PERF, copy, dirs_exist_ok=True,
                        ignore=shutil.ignore_patterns(".scratch313", "__pycache__", ".pytest_cache"))
        source = copy / relative
        if name == "F7":
            text = source.read_text(encoding="utf-8").replace(
                "eff_s = max(float(c.effective_duration_s), 1e-6)",
                "eff_s = max(float(c.configured_duration_s), 1e-6)")
        else:
            text = original(f"tests/performance/{relative}")
        source.write_text(text, encoding="utf-8")
        run_case(name, [sys.executable, "-B", "-m", "pytest", test, "-k", selection,
                        "-q", "-p", "no:cacheprovider"], copy)
    if "--playwright" in sys.argv:
        cli = ROOT / "frontend/node_modules/@playwright/test/cli.js"
        for name, file, selection in [
            ("F3-ts", "helpers/env.ts", "313"),
            ("F5", "helpers/qa_db_helper.py", "CT-06"),
            ("F6", "ps5/mel0012-bug0056-session-media.spec.ts", "CT-01"),
        ]:
            copy = SCRATCH / name
            shutil.copytree(ROOT / "frontend/e2e", copy / "e2e", dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("__pycache__"))
            source = copy / "e2e" / file
            text = source.read_text(encoding="utf-8")
            if name == "F3-ts":
                text = original("frontend/e2e/helpers/env.ts")
            elif name == "F5":
                start = text.index('    for env_key in ("PGSERVICE", "PGSERVICEFILE"):')
                end = text.index('    candidate = db_url.strip()', start)
                text = text[:start] + text[end:]
            else:
                text = text.replace("const aTrack = destination.stream.getAudioTracks()[0];",
                                    "const aTrack: MediaStreamTrack | undefined = undefined;")
            source.write_text(text, encoding="utf-8")
            config = copy / "playwright.config.cjs"
            config.write_text("module.exports = " + json.dumps({
                "testDir": str(copy / "e2e"), "outputDir": str(copy / "results"),
                "reporter": "list", "workers": 1, "timeout": 60000,
                "use": {"baseURL": "http://127.0.0.1:55494", "launchOptions": {
                    "args": ["--autoplay-policy=no-user-gesture-required"]}}
            }) + ";", encoding="utf-8")
            env = dict(os.environ, NODE_PATH=str(ROOT / "frontend/node_modules"),
                       E2E_QA_OPT_IN="1", E2E_BASE_URL="http://127.0.0.1:55494")
            spec = "mel0012-bug0056-session-media.spec.ts" if name == "F6" else "env-guards.spec.ts"
            run_case(name, ["node", str(cli), "test", "--config", str(config),
                            spec, "--grep", selection], ROOT, env)


if __name__ == "__main__":
    main()
