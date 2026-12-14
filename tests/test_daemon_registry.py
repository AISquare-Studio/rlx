"""The real rlxd binary, read by Python's daemon registry (handoff 0.11.0, 4.1).

While rlxd runs, :func:`aisquare.core.daemons.list_live` lists it, by the lock rlxd holds
(``flock``, or ``LockFileEx`` on byte 0 on Windows, against ``core.locking``'s), and the
resident brain it runs (1.6), whose record's lock rlxd holds too. After a stop both are
gone; after a kill the OS frees rlxd's locks, so both read as dead.

``RLXD_BIN`` names the binary; ``.github/workflows/rlxd.yml`` sets it to the one its job
built. The tests skip when ``RLXD_BIN`` is unset, so the Python suite, which builds no
Rust, passes without it, unless ``RLXD_INTEROP_REQUIRED`` is set (rlxd.yml sets it): then
a missing binary fails instead. ``RLXD_BIN`` set to a file that is not there always fails
(tests/real_rlxd.py).

This file also runs tests/test_app_contract.py's rlxd rows (7.1's P10, 1.3), imported at
its end: rlxd.yml's interop step runs this file with the rlxd it built, and the Python
suite's shards build none, so there they skip as these do.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from collections.abc import Callable
from pathlib import Path

from aisquare.core import daemons
from tests.real_rlxd import Rlxd, rlx_program, rlxd  # noqa: F401 - the fixture, by name


def _live() -> list[tuple[str, int]]:
    return [(daemon.kind, daemon.pid) for daemon in daemons.list_live()]


def _eventually(what: str, done: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 10
    while not done():
        assert time.monotonic() < deadline, f"never: {what}"
        time.sleep(0.05)


def test_a_running_rlxd_reads_as_live_and_after_a_stop_is_gone(rlxd: Rlxd) -> None:  # noqa: F811 - the fixture, by name
    pid, brain = rlxd.start()
    assert sorted(_live()) == [("brain", brain), ("rlxd", pid)]
    records = {record.kind: record for record in daemons.list_live()}
    assert records["rlxd"].restartable is True
    assert Path(records["rlxd"].argv[0]).is_absolute()
    assert records["rlxd"].argv[1:] == ("serve", "--detach")
    # rlxd starts its brain again itself: an upgrade does not.
    assert records["brain"].restartable is False
    assert records["brain"].argv == (rlx_program(), "brain", "--stdio")

    stopped = rlxd.run("stop")
    assert stopped.returncode == 0, stopped
    assert _live() == []
    assert sorted(p.name for p in (rlxd.home / "daemons").iterdir()) == [".gate.lock"]


def test_after_a_kill_rlxd_reads_as_dead(rlxd: Rlxd) -> None:  # noqa: F811 - the fixture, by name
    pid, brain = rlxd.start()
    assert sorted(_live()) == [("brain", brain), ("rlxd", pid)]
    if sys.platform == "win32":
        # os.kill is TerminateProcess there, as Stop-Process -Force is.
        os.kill(pid, signal.SIGTERM)
    else:
        os.kill(pid, signal.SIGKILL)
    _eventually("the killed rlxd reads as dead", lambda: _live() == [])


# tests/test_app_contract.py's rlxd rows (7.1, P10), imported so that rlxd.yml's interop
# step, which runs this file with RLXD_BIN and RLXD_INTEROP_REQUIRED, runs them too (pytest
# collects a test function a module imports). Their fixture comes with them. There is no
# workflow edit for it: no token here has the workflow scope (#4372, P Q2).
from tests.test_app_contract import (  # noqa: E402, F401 - the rows and their fixture, by name
    app_contract_env,
    test_p10_rlxd_serve_detach_starts_rlxd_once_and_prints_its_status,
    test_p10_rlxd_status_json_is_the_envelope_of_the_running_rlxd,
    test_p10_rlxd_stop_stops_it_and_status_then_says_not_running,
)

# tests/test_fleet_on_real_rlxd.py's real-rlxd rows (#88: an agent on rlxd, and the home the
# rlxd a spawn starts serves), imported for the same reason, with their fixture.
from tests.test_fleet_on_real_rlxd import (  # noqa: E402, F401 - the rows and fixture, by name
    test_a_quit_ends_the_terminals_it_named_on_real_rlxd_and_never_another,
    test_a_text_longer_than_one_argument_reaches_the_agent_whole,
    test_an_agent_on_real_rlxd_is_spawned_read_typed_into_and_killed,
    test_the_cleanup_leaves_a_real_rlxd_with_a_live_pty_and_stops_an_empty_one,
    test_the_rlxd_a_spawn_starts_serves_rlxs_own_home,
    three_homes,
)

# tests/test_home_move_stops_rlxd.py's real-rlxd rows (#75: the home's move stops rlxd first
# and starts it again on the new home), imported for the same reason, with their fixtures.
from tests.test_home_migration import installed  # noqa: E402, F401 - the fixture, by name
from tests.test_home_move_stops_rlxd import (  # noqa: E402, F401 - the rows and fixtures, by name
    moving,
    test_a_helper_a_refused_move_left_never_starts_rlxd_under_the_next_move,
    test_a_move_left_part_way_and_refused_again_starts_no_rlxd_on_the_half_moved_home,
    test_a_move_left_part_way_and_refused_at_rlxd_s_stop_resumes_and_starts_nothing,
    test_a_move_rolled_back_starts_rlxd_again_on_the_old_home,
    test_a_run_killed_before_rlxd_s_stop_has_the_next_one_stop_it_and_move,
    test_a_running_rlxd_is_stopped_before_the_move_and_runs_again_on_the_new_home,
    test_an_rlxd_running_as_the_move_would_start_it_is_said_and_not_asked_twice,
    test_an_rlxd_that_does_not_start_again_is_said_plainly_and_the_move_stays_made,
    test_an_rlxd_that_will_not_stop_refuses_the_move_and_runs_on,
    test_an_rlxd_the_move_could_not_start_again_refuses_it_with_nothing_stopped,
    test_an_upgrade_ended_before_its_mover_s_record_starts_no_rlxd_under_the_move,
    test_open_terminals_or_ones_rlxd_cannot_count_refuse_the_move,
    test_rlxd_with_a_run_in_flight_refuses_the_move_even_one_begun_after_the_read,
    test_the_app_s_move_home_row_stops_rlxd_first_and_starts_it_on_the_new_home,
    test_whatever_raises_as_rlxd_starts_again_is_said_and_the_move_stays_made,
    with_rlxd,
)

# tests/test_rlxd_pane.py's real-rlxd rows (#89: a PTY in the TUI, live and typed into; on
# Windows its only live pane), imported for the same reason, with their fixture.
from tests.test_rlxd_pane import (  # noqa: E402, F401 - the rows and fixture, by name
    ptys,
    test_a_click_lands_on_the_row_it_was_made_on_in_a_pty_taller_than_the_pane,
    test_a_click_the_program_is_sent_takes_the_size_back,
    test_a_connection_that_takes_long_to_open_never_leaves_the_pane_read_only,
    test_a_copy_the_program_makes_after_a_drag_reaches_the_clipboard_and_no_other,
    test_a_hidden_pane_has_no_connection_and_owns_no_size,
    test_a_killed_connection_comes_back_and_types_again,
    test_a_pane_left_with_a_button_down_tells_the_program_it_came_up,
    test_a_pane_opened_on_a_pty_another_client_sizes_leaves_it_and_says_whose_it_is,
    test_a_pane_scrolled_far_back_fetches_one_screen_of_it,
    test_a_pane_that_leaves_a_stuck_rlxd_holds_nothing_up_and_leaves_nothing_behind,
    test_a_pty_taller_than_the_pane_shows_the_rows_in_use,
    test_a_shift_click_and_a_double_click_are_the_tuis_own_and_leave_a_fit,
    test_a_stuck_rlxd_never_holds_the_ui_up,
    test_a_terminal_resized_behind_another_tab_sizes_the_pty_when_its_tab_is_back,
    test_a_text_longer_than_one_write_arrives_whole_and_before_what_is_typed_after_it,
    test_an_ended_program_and_a_pty_that_went_say_so_and_the_pane_goes_on,
    test_every_key_paste_and_mouse_gesture_reaches_the_program_as_on_tmux,
    test_input_that_went_with_its_connection_is_told_and_never_sent_again,
    test_opening_a_pane_and_typing_size_the_pty_and_another_s_fit_stands_until_a_key,
    test_resizing_the_terminal_sizes_the_pty_but_not_one_another_types_in,
    test_rlxd_push_a_frame_reaches_the_tui_within_100_ms_of_output,
    test_rlxd_push_a_key_is_on_screen_at_once_and_starts_no_process,
    test_rlxd_push_ctrl_c_stops_a_flood_though_the_pane_reads_slowly,
    test_the_agents_view_shows_it_live_and_types_into_it,
    test_the_tuis_own_keys_and_tabs_leave_a_fit_and_a_key_into_the_pane_takes_it_back,
    test_what_is_typed_and_pasted_reaches_the_program,
    test_with_pane_clipboard_off_a_programs_copy_is_not_taken_and_its_person_is_told_once,
    test_without_a_connection_the_pane_shows_the_agent_and_says_it_is_read_only,
)

# tests/test_rlxd_pipe.py's real-rlxd rows (#89: the TUI's kept connection, whose pipe on
# Windows no other OS stands in for), imported for the same reason, with their fixture.
from tests.test_rlxd_pipe import (  # noqa: E402, F401 - the rows and fixture, by name
    kept,
    test_rlxd_push_a_killed_connection_costs_the_next_look_under_a_second,
    test_rlxd_push_a_tick_with_agents_on_rlxd_starts_no_process,
    test_rlxd_push_an_rlxd_that_stops_and_starts_is_followed,
    test_rlxd_push_the_kept_connection_never_keeps_rlxd_up,
)
