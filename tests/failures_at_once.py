"""A pytest plugin, ``-p tests.failures_at_once``: each failure in full as its test ends. pytest
itself keeps them for the end of the run, which a job stopped at its time limit never reaches."""

from __future__ import annotations

import pytest


class _AtOnce:
    def __init__(self, config: pytest.Config) -> None:
        self.out = config.get_terminal_writer()

    @pytest.hookimpl(trylast=True)  # after pytest's own word on the test
    def pytest_runtest_logreport(self, report: pytest.TestReport) -> None:
        if report.failed:
            self.out.line()
            self.out.line(f"{report.nodeid} failed in its {report.when}:")
            self.out.line(report.longreprtext)
            self.out.flush()


@pytest.hookimpl(trylast=True)  # pytest's own output is there by then
def pytest_configure(config: pytest.Config) -> None:
    config.pluginmanager.register(_AtOnce(config))
