"""Tests for the conjunction search and TCA refinement pipeline."""

from __future__ import annotations

import time
from datetime import UTC, datetime

import numpy as np
import pytest

from app.orbital import Satellite, iso_utc, parse_tle_text
from app.screening import (
    _coarse_times,
    _is_colocated,
    _local_minima_mask,
    choose_coarse_step,
    screen_against_catalog,
    screen_pair,
)

from .conftest import make_tle


def test_demo_pair_reproduces_iridium_cosmos_close_approach(
    demo_satellites: list[Satellite],
) -> None:
    iridium, cosmos = demo_satellites
    start_s = min(iridium.epoch_unix, cosmos.epoch_unix)
    found = screen_pair(iridium, cosmos, start_s, start_s + 48.0 * 3600.0, threshold_km=25.0, step_s=10.0)
    assert found
    best = min(found, key=lambda item: item.miss_distance_km)

    # Reconstructed TCA: 2009-02-10 16:55:59.795 UTC over northern Siberia.
    assert iso_utc(best.tca_s) == "2009-02-10T16:55:59.795Z"
    assert best.miss_distance_km == pytest.approx(0.698, abs=0.01)
    assert best.relative_speed_km_s == pytest.approx(11.647, abs=0.01)
    assert best.primary.norad_id == 24946
    assert best.secondary.norad_id == 22675
    assert all(item.miss_distance_km <= 25.0 for item in found)
    # Conjunctions are returned in chronological order.
    assert [item.tca_s for item in found] == sorted(item.tca_s for item in found)


def test_screen_pair_respects_threshold(demo_satellites: list[Satellite]) -> None:
    iridium, cosmos = demo_satellites
    start_s = min(iridium.epoch_unix, cosmos.epoch_unix)
    end_s = start_s + 48.0 * 3600.0
    # A 10 m gate is below the 0.7 km reconstructed miss, so nothing should be reported.
    assert screen_pair(iridium, cosmos, start_s, end_s, threshold_km=0.01, step_s=10.0) == []
    # The same pass is found with a generous gate.
    assert screen_pair(iridium, cosmos, start_s, end_s, threshold_km=5.0, step_s=10.0)


def test_screen_against_catalog_finds_crossing_pair_and_prefilters_far_objects(
    live_satellites: list[Satellite],
) -> None:
    sat_a, sat_b, geo = live_satellites
    start_s = time.time()
    end_s = start_s + 24.0 * 3600.0
    result = screen_against_catalog(
        sat_a, live_satellites, start_s, end_s, threshold_km=25.0, step_s=120.0
    )

    # Self is skipped and the GEO object is removed by the altitude-band prefilter.
    assert result.catalog_size == 3
    assert result.prefiltered_objects == 1
    assert result.excluded_colocated == 0
    assert result.coarse_step_seconds == pytest.approx(120.0, abs=1.0)
    assert result.computation_ms >= 0
    assert result.candidates_refined >= 1

    assert result.conjunctions
    assert {item.secondary.norad_id for item in result.conjunctions} == {90002}
    for item in result.conjunctions:
        assert item.primary.norad_id == 90001
        assert item.miss_distance_km <= 25.0
        assert start_s <= item.tca_s <= end_s
        assert item.relative_speed_km_s == pytest.approx(0.130, abs=0.01)
        # The 1 degree inclination difference makes them cross at the ascending node.
        assert geo not in (item.primary, item.secondary)

    closest = min(result.conjunctions, key=lambda item: item.miss_distance_km)
    assert closest.miss_distance_km < 1.0
    # The pair meets at the ascending node at its epoch and repeats every orbit (~100 min).
    assert 0.0 <= closest.tca_s - start_s < 3600.0


def test_screen_against_catalog_without_candidates(live_satellites: list[Satellite]) -> None:
    sat_a, _sat_b, geo = live_satellites
    start_s = time.time()
    result = screen_against_catalog(
        sat_a, [sat_a, geo], start_s, start_s + 6.0 * 3600.0, threshold_km=25.0, step_s=120.0
    )
    assert result.catalog_size == 2
    assert result.prefiltered_objects == 0
    assert result.conjunctions == []
    assert result.candidates_refined == 0


def test_screen_against_catalog_excludes_colocated_twins() -> None:
    epoch = datetime.now(UTC)
    twin_a = Satellite.from_tle(*make_tle(90020, "TWIN A", epoch=epoch))
    twin_b = Satellite.from_tle(*make_tle(90021, "TWIN B", epoch=epoch))
    start_s = time.time()
    result = screen_against_catalog(
        twin_a, [twin_a, twin_b], start_s, start_s + 6.0 * 3600.0, threshold_km=25.0, step_s=120.0
    )
    assert result.prefiltered_objects == 1
    # Zero miss distance at zero relative speed means the same object / formation, not an event.
    assert result.conjunctions == []
    assert result.excluded_colocated >= 1


@pytest.mark.parametrize(
    ("window_hours", "expected_step"),
    [(1.0, 120.0), (6.0, 120.0), (24.0, 120.0), (24.01, 180.0), (48.0, 180.0), (72.0, 180.0)],
)
def test_choose_coarse_step(window_hours: float, expected_step: float) -> None:
    assert choose_coarse_step(window_hours) == expected_step


def test_coarse_times_covers_window_evenly() -> None:
    times, step = _coarse_times(1000.0, 1000.0 + 24.0 * 3600.0, 120.0)
    assert step == pytest.approx(120.0)
    assert times[0] == 1000.0
    assert times[-1] == pytest.approx(1000.0 + 24.0 * 3600.0)
    assert np.allclose(np.diff(times), step)

    # A window shorter than one step still yields a usable two-point grid.
    short_times, short_step = _coarse_times(0.0, 10.0, 120.0)
    assert short_times.tolist() == [0.0, 10.0]
    assert short_step == pytest.approx(10.0)


def test_local_minima_mask_detects_interior_and_boundary_minima() -> None:
    curve = np.array([5.0, 3.0, 4.0, 1.0, 2.0, 2.0, 3.0])
    assert _local_minima_mask(curve).tolist() == [False, True, False, True, False, True, False]
    # A monotonic decreasing curve has a single minimum on the final boundary sample.
    assert _local_minima_mask(np.array([5.0, 4.0, 3.0, 2.0])).tolist() == [False, False, False, True]
    # A flat plateau only triggers on its last sample, avoiding duplicate refinements.
    flat = np.array([9.0, 1.0, 1.0, 1.0, 9.0])
    assert _local_minima_mask(flat).tolist() == [False, False, False, True, False]

    rows = np.array([[5.0, 3.0, 4.0, 1.0], [1.0, 2.0, 2.0, 0.5], [3.0, 3.0, 3.0, 3.0]])
    mask = _local_minima_mask(rows)
    assert mask.shape == rows.shape
    assert mask.tolist() == [
        [False, True, False, True],
        [True, False, False, True],
        [False, False, False, True],
    ]


@pytest.mark.parametrize(
    ("miss_km", "rel_speed_km_s", "expected"),
    [
        (0.0, 0.0, True),
        (1.0, 0.05, True),
        (0.2, 0.01, True),
        (1.01, 0.01, False),
        (0.2, 0.06, False),
        (10.0, 10.0, False),
    ],
)
def test_is_colocated(miss_km: float, rel_speed_km_s: float, expected: bool) -> None:
    assert _is_colocated(miss_km, rel_speed_km_s) is expected


def test_parse_tle_roundtrip_for_synthetic_helper() -> None:
    epoch = datetime(2026, 1, 1, 12, tzinfo=UTC)
    name, line1, line2 = make_tle(90030, "HELPER SAT", epoch=epoch)
    satellites = parse_tle_text(f"{name}\n{line1}\n{line2}\n")
    assert len(satellites) == 1
    assert satellites[0].norad_id == 90030
    assert satellites[0].name == "HELPER SAT"
    assert satellites[0].epoch == epoch
