from pathlib import Path


def test_availability_schedule_and_manual_trigger():
    workflow = (Path(__file__).resolve().parents[2] / '.github/workflows/availability.yml').read_text(encoding='utf-8')
    assert "cron: '7 */3 * * *'" in workflow
    assert '  workflow_dispatch:' in workflow
