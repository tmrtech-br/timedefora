"""Protege os eventos e o check obrigatório da economia de CI."""
from pathlib import Path
import re


def test_ci_runs_when_a_draft_becomes_ready_and_requires_every_job():
    workflow = (Path(__file__).parents[2] / '.github/workflows/ci.yml').read_text(encoding='utf-8')
    assert 'types: [opened, synchronize, reopened, ready_for_review]' in workflow
    assert '\n  push:' not in workflow
    for job in ('unit', 'integration', 'spectator-database', 'frontend'):
        section = re.split(r'\n  [\w-]+:\n', workflow.split(f'\n  {job}:\n', 1)[1], maxsplit=1)[0]
        assert 'if: github.event.pull_request.draft == false' in section
    final = workflow.split('\n  ci:\n', 1)[1]
    assert 'needs: [unit, integration, frontend, spectator-database]' in final
    assert 'if: always()' in final
    assert '[ "$result" = "success" ] || exit 1' in final
