"""Check the Sky launch arguments without opening Sky."""

import signal
from pathlib import Path
from unittest.mock import patch

import pytest
from textual.app import App
from typer.testing import CliRunner

from aisquare.cli.app import app
from aisquare.cli.ui.app import HarvisPanel


def test_sky_command(tmp_path: Path) -> None:
    folder = tmp_path / "Sky app"
    (folder / "app").mkdir(parents=True)
    (folder / "app/main.js").touch()
    task = tmp_path / "task file.json"
    task.touch()
    runner = CliRunner()
    assert runner.invoke(app, ["config", "set", "sky.path", str(folder)]).exit_code == 0
    with (
        patch("aisquare.services.sky.subprocess") as sky_process,
        patch("aisquare.services.sky.os.killpg"),
    ):
        start = sky_process.Popen
        result = runner.invoke(app, ["sky", "--task", str(task)])
        assert result.exit_code == 0, result.output
        assert start.call_args.args[0] == ["npm", "start", "--", "--task", str(task.resolve())]
        start.return_value.wait.assert_called_once_with()
        assert start.call_args.kwargs["cwd"] == folder


def _sky_folder(tmp_path: Path) -> CliRunner:
    folder = tmp_path / "Sky app"
    (folder / "app").mkdir(parents=True)
    (folder / "app/main.js").touch()
    runner = CliRunner()
    assert runner.invoke(app, ["config", "set", "sky.path", str(folder)]).exit_code == 0
    return runner


def test_ctrl_c_closes_sky(tmp_path: Path) -> None:
    runner = _sky_folder(tmp_path)
    with (
        patch("aisquare.services.sky.subprocess") as sky_process,
        patch("aisquare.services.sky.os.killpg") as kill,
    ):
        process = sky_process.Popen.return_value
        process.wait.side_effect = KeyboardInterrupt
        runner.invoke(app, ["sky"])
    kill.assert_called_once_with(process.pid, signal.SIGTERM)


def _terminal_closes() -> None:
    handler = signal.getsignal(signal.SIGTERM)
    assert callable(handler)
    handler(signal.SIGTERM, None)


def test_terminal_close_closes_sky(tmp_path: Path) -> None:
    runner = _sky_folder(tmp_path)
    before = signal.getsignal(signal.SIGTERM)
    with (
        patch("aisquare.services.sky.subprocess") as sky_process,
        patch("aisquare.services.sky.os.killpg") as kill,
    ):
        process = sky_process.Popen.return_value
        process.wait.side_effect = _terminal_closes
        result = runner.invoke(app, ["sky"])
    assert result.exit_code == 128 + signal.SIGTERM
    kill.assert_called_once_with(process.pid, signal.SIGTERM)
    assert signal.getsignal(signal.SIGTERM) is before


@pytest.mark.anyio
async def test_harvis_panel() -> None:
    shell: App[None] = App()
    async with shell.run_test() as pilot:
        await shell.push_screen(HarvisPanel())
        with patch("aisquare.services.sky.launch_sky") as launch:
            await pilot.click("#sky")
            launch.assert_called_once_with()


def test_missing_sky_path_does_not_start_npm() -> None:
    with patch("aisquare.services.sky.subprocess") as sky_process:
        start = sky_process.Popen
        result = CliRunner().invoke(app, ["sky"])
        assert result.exit_code == 1
        assert "sky.path" in result.output
        start.assert_not_called()
