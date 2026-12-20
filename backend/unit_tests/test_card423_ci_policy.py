from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]


def test_ci_preserves_pr_push_and_manual_runs_without_weekly_schedule():
    workflow = (ROOT / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    triggers = workflow.split('\nconcurrency:', 1)[0]
    assert re.search(r'(?m)^  pull_request:\s*$', triggers)
    assert re.search(r'(?m)^  push:\s*\n    branches: \[main\]', triggers)
    assert re.search(r'(?m)^  workflow_dispatch:\s*$', triggers)
    assert not re.search(r'(?m)^  schedule:\s*$', triggers)
