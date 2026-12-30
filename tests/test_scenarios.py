"""Scenario orchestration tests: demo replay payloads, live screening records and expiry."""

from __future__ import annotations

import time

import pytest

from app.config import DEMO_EVENT_ID, EVENT_TTL_SECONDS, PLAYBACK_HALF_WINDOW_SECONDS
from app.models import EventOut, EventPayload, ScreenRequest
from app.orbital import Satellite
from app.scenarios import PUBLIC_TLE_WARNING, ScenarioService
from app.screening import screen_against_catalog, screen_pair

from .conftest import StubCatalogService


@pytest.fixture
def service(catalog_stub: StubCatalogService) -> ScenarioService:
    return ScenarioService(catalog_stub)


def expected_severity(miss_km: float) -> str:
    if miss_km < 1.0:
        return "critical"
    if miss_km < 5.0:
        return "warning"
    return "watch"


def assert_trajectory_payload(payload: EventPayload, event: EventOut) -> None:
    assert payload.event.id == event.id
    assert payload.event.tca_ms == event.tca_ms
    for trajectory in (payload.primary_trajectory, payload.secondary_trajectory):
        assert len(trajectory.times_ms) == 601
        assert len(trajectory.ecef_km) == 601
        assert len(trajectory.geodetic) == 601
        assert trajectory.times_ms == sorted(trajectory.times_ms)
        # The centre sample is the exact TCA instant for both objects.
        assert trajectory.times_ms[300] == event.tca_ms
        assert all(len(vector) == 3 for vector in trajectory.ecef_km[:5])
        assert all(len(vector) == 3 for vector in trajectory.geodetic[:5])
    assert payload.primary_trajectory.norad_id == event.primary.norad_id
    assert payload.secondary_trajectory.norad_id == event.secondary.norad_id

    playback = payload.playback
    half_ms = int(PLAYBACK_HALF_WINDOW_SECONDS * 1000)
    assert playback.tca_ms == event.tca_ms
    assert playback.start_ms == event.tca_ms - half_ms
    assert playback.end_ms == event.tca_ms + half_ms
    assert playback.initial_ms == event.tca_ms - 180_000
    assert playback.start_ms < playback.initial_ms < playback.tca_ms < playback.end_ms
    assert playback.default_multiplier == 30.0
    # The full 1.5-orbit trajectories stay visible as context beyond the playback window.
    for trajectory in (payload.primary_trajectory, payload.secondary_trajectory):
        assert trajectory.times_ms[0] < playback.start_ms
        assert trajectory.times_ms[-1] > playback.end_ms


def test_demo_payload_matches_reconstructed_collision(service: ScenarioService) -> None:
    payload = service.demo()
    event = payload.event

    assert event.id == DEMO_EVENT_ID == "demo-iridium33-cosmos2251"
    assert event.scenario == "demo"
    assert event.primary.norad_id == 24946
    assert event.secondary.norad_id == 22675
    assert event.primary.name == "IRIDIUM 33 (HISTORICAL)"
    assert event.secondary.name == "COSMOS 2251 (HISTORICAL)"
    assert event.tca_ms == 1234284959796
    assert event.tca == "2009-02-10T16:55:59.795Z"
    assert event.miss_distance_km == pytest.approx(0.698, abs=0.001)
    assert event.relative_speed_km_s == pytest.approx(11.647, abs=0.001)
    assert event.altitude_km == pytest.approx(788.61, abs=0.01)
    assert event.severity == "critical"
    assert event.tca_geodetic.lon == pytest.approx(172.07711, abs=1e-4)
    assert event.tca_geodetic.lat == pytest.approx(72.50581, abs=1e-4)
    assert event.tca_geodetic.alt_km == pytest.approx(788.61, abs=0.01)
    # The two Earth-fixed positions at TCA are ~0.7 km apart.
    separation = sum(
        (a - b) ** 2 for a, b in zip(event.primary_ecef_km, event.secondary_ecef_km, strict=True)
    ) ** 0.5
    assert separation == pytest.approx(event.miss_distance_km, abs=0.002)

    assert_trajectory_payload(payload, event)
    meta = payload.meta
    assert meta.source.startswith("Bundled historical TLEs")
    assert meta.catalog_size == 2
    assert meta.prefiltered_objects == 2
    assert meta.threshold_km == 25.0
    assert meta.catalog_fetched_at is None
    assert meta.catalog_stale is False
    assert meta.truncated is False
    assert meta.window_start_ms <= event.tca_ms <= meta.window_end_ms
    assert PUBLIC_TLE_WARNING in meta.warnings
    assert any("not from live tracking data" in warning for warning in meta.warnings)


def test_demo_payload_is_cached(service: ScenarioService) -> None:
    first = service.demo()
    second = service.demo()
    assert first is second
    assert service.get_event(DEMO_EVENT_ID) is first


def test_get_event_unknown_id_returns_none(service: ScenarioService) -> None:
    assert service.get_event("does-not-exist") is None


def test_live_screen_creates_events_and_payloads(
    service: ScenarioService, catalog_stub: StubCatalogService
) -> None:
    response = service.screen(ScreenRequest(primary_norad_id=90001, window_hours=6.0, threshold_km=25.0))
    assert 1 <= response.total_events <= 25
    assert len(response.events) == response.total_events
    assert catalog_stub.calls == 1

    meta = response.meta
    assert meta.source == "Test catalog (in-memory)"
    assert meta.catalog_size == 3
    assert meta.prefiltered_objects == 1
    assert meta.coarse_step_seconds == 120.0
    assert meta.threshold_km == 25.0
    assert meta.truncated is False
    assert meta.excluded_colocated == 0
    assert meta.catalog_fetched_at is not None
    assert meta.catalog_stale is False
    assert meta.computation_ms >= 0
    assert abs((meta.window_end_ms - meta.window_start_ms) - 6.0 * 3600.0 * 1000.0) < 1000.0
    assert meta.warnings[0] == PUBLIC_TLE_WARNING
    assert any("collision probability" in warning for warning in meta.warnings)
    assert not any("24 hours" in warning for warning in meta.warnings)

    ids = [event.id for event in response.events]
    assert len(set(ids)) == len(ids)
    assert all(len(event_id) == 12 for event_id in ids)
    assert [event.miss_distance_km for event in response.events] == sorted(
        event.miss_distance_km for event in response.events
    )

    for event in response.events:
        assert event.scenario == "live"
        assert event.primary.norad_id == 90001
        assert event.secondary.norad_id == 90002
        assert meta.window_start_ms <= event.tca_ms <= meta.window_end_ms
        assert event.severity == expected_severity(event.miss_distance_km)
        assert event.tca.startswith("20")
        assert abs(
            sum((a - b) ** 2 for a, b in zip(event.primary_ecef_km, event.secondary_ecef_km, strict=True))
            ** 0.5
            - event.miss_distance_km
        ) < 0.01

        payload = service.get_event(event.id)
        assert payload is not None
        assert_trajectory_payload(payload, event)
        assert payload.meta.computation_ms == meta.computation_ms

    assert service.get_event(ids[0]) is service.get_event(ids[0])


def test_live_screen_truncates_to_result_limit(service: ScenarioService) -> None:
    response = service.screen(ScreenRequest(primary_norad_id=90001, window_hours=24.0, threshold_km=25.0))
    assert response.total_events > 25
    assert len(response.events) == 25
    assert response.meta.truncated is True
    assert response.meta.coarse_step_seconds == 120.0


def test_live_screen_72h_adds_horizon_warning_and_coarser_grid(service: ScenarioService) -> None:
    response = service.screen(ScreenRequest(primary_norad_id=90001, window_hours=72.0, threshold_km=10.0))
    assert len(response.events) == 25
    assert response.total_events > 25
    assert response.meta.truncated is True
    assert response.meta.coarse_step_seconds == 180.0
    assert response.meta.threshold_km == 10.0
    assert abs((response.meta.window_end_ms - response.meta.window_start_ms) - 72.0 * 3600.0 * 1000.0) < 1000.0
    assert any("beyond 24 hours" in warning for warning in response.meta.warnings)
    assert all(event.miss_distance_km <= 10.0 for event in response.events)


def test_live_screen_unknown_primary_raises(service: ScenarioService) -> None:
    with pytest.raises(LookupError, match="NORAD 12345 is not in the current active catalog"):
        service.screen(ScreenRequest(primary_norad_id=12345))


def test_live_screen_reports_stale_catalog(service: ScenarioService) -> None:
    service.catalog_service.stale = True
    response = service.screen(ScreenRequest(primary_norad_id=90001, window_hours=6.0, threshold_km=25.0))
    assert response.meta.catalog_stale is True
    assert any("cached catalog fetched at" in warning for warning in response.meta.warnings)


def test_screen_with_no_events_returns_empty_list(service: ScenarioService) -> None:
    # Only the primary and a GEO object: nothing is in the primary's altitude band.
    service.catalog_service.satellites = [
        service.catalog_service.satellites[0],
        service.catalog_service.satellites[2],
    ]
    response = service.screen(ScreenRequest(primary_norad_id=90001, window_hours=6.0, threshold_km=1.0))
    assert response.events == []
    assert response.total_events == 0
    assert response.meta.prefiltered_objects == 0
    assert response.meta.truncated is False


def test_boundary_coarse_minimum_is_refined(live_satellites: list[Satellite]) -> None:
    """A close approach sitting on the first coarse grid sample takes the boundary code path."""
    sat_a, sat_b, _geo = live_satellites
    now = time.time()
    pair_events = screen_pair(sat_a, sat_b, now, now + 6.0 * 3600.0, threshold_km=25.0, step_s=10.0)
    assert pair_events
    # Skip the crossing that happens at the fixture epoch and use the next node pass (~50 min).
    future = [item for item in pair_events if item.tca_s > now + 300.0]
    crossing = min(future, key=lambda item: item.tca_s)

    for offset_s in (-1.0, -150.0):  # column 0 (boundary) and an interior sample
        start_s = crossing.tca_s + offset_s
        result = screen_against_catalog(
            sat_a, [sat_a, sat_b], start_s, start_s + 6.0 * 3600.0, threshold_km=25.0, step_s=120.0
        )
        matches = [item for item in result.conjunctions if abs(item.tca_s - crossing.tca_s) < 5.0]
        assert len(matches) == 1
        assert matches[0].tca_s == pytest.approx(crossing.tca_s, abs=0.05)
        assert matches[0].miss_distance_km == pytest.approx(crossing.miss_distance_km, abs=0.02)


def test_ttl_pruning_removes_old_live_events_but_keeps_demo(
    service: ScenarioService, monkeypatch: pytest.MonkeyPatch
) -> None:
    response = service.screen(ScreenRequest(primary_norad_id=90001, window_hours=6.0, threshold_km=25.0))
    assert len(response.events) >= 2
    expired_id = response.events[0].id
    kept_id = response.events[1].id
    service._records[expired_id].created_at = time.time() - EVENT_TTL_SECONDS - 60.0

    service._prune_locked()

    assert service.get_event(expired_id) is None
    assert service.get_event(kept_id) is not None
    assert service.get_event(DEMO_EVENT_ID) is not None


def test_max_event_records_cap_evicts_oldest_live_events(
    service: ScenarioService, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.scenarios.MAX_EVENT_RECORDS", 2)
    response = service.screen(ScreenRequest(primary_norad_id=90001, window_hours=6.0, threshold_km=25.0))
    assert len(response.events) >= 3

    service._prune_locked()

    live_ids = [event_id for event_id in service._records if event_id != DEMO_EVENT_ID]
    assert live_ids == [event.id for event in response.events[-2:]]
    assert service.get_event(DEMO_EVENT_ID) is not None
