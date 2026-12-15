"""The marker of every test that runs the real rlxd (``tests.real_rlxd.INTEROP``), so that
``pytest -m rlxd_interop`` is all of them, whatever files they are in."""

from __future__ import annotations

import pytest

from tests import real_rlxd


def test_a_test_without_the_marker_gets_no_real_rlxd() -> None:
    with pytest.raises(pytest.fail.Exception, match=r"mark it @pytest\.mark\.rlxd_interop"):
        real_rlxd._rlxd()


def test_a_fixture_that_gives_one_marks_its_test(request: pytest.FixtureRequest) -> None:
    """As collected: this one has no such fixture, and each of the kept connection's has."""
    assert request.node.get_closest_marker(real_rlxd.INTEROP) is None
    from tests.test_fleet_on_real_rlxd import three_homes
    from tests.test_home_move_stops_rlxd import with_rlxd

    for fixture in (real_rlxd.rlxd, three_homes, with_rlxd):
        definition = getattr(fixture, "_fixture_function", None) or fixture.__wrapped__
        assert definition.gives_the_real_rlxd, fixture
