"""Pytest configuration for tests/performance."""
from __future__ import annotations

import pytest


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "perf_real: real loopback/NVENC functional benchmark tests (require PERF_QA_OPT_IN=1).",
    )
