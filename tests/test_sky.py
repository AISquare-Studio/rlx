"""Check the Sky launch arguments without opening Sky."""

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
    with patch("aisquare.services.sky.subprocess") as sky_process:
        start = sky_process.Popen
        result = runner.invoke(app, ["sky", "--task", str(task)])
        assert result.exit_code == 0, result.output
        assert start.call_args.args[0] == ["npm", "start", "--", "--task", str(task.resolve())]
        start.return_value.wait.assert_called_once_with()
        assert start.call_args.kwargs["cwd"] == folder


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
