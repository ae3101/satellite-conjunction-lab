"""Scenario orchestration: demo replay, live catalog screening, and event visualization payloads."""

from __future__ import annotations

import threading
import time
import uuid
from collections import OrderedDict
from dataclasses import dataclass, field
from pathlib import Path

from .catalog import CatalogService
from .config import (
    DEMO_EVENT_ID,
    DEMO_TLE_PATH,
    EVENT_TTL_SECONDS,
    MAX_EVENT_RECORDS,
    PLAYBACK_HALF_WINDOW_SECONDS,
    SCREEN_RESULT_LIMIT,
)
from .models import (
    EventOut,
    EventPayload,
    GeoPoint,
    ObjectRef,
    PlaybackOut,
    ScreenMeta,
    ScreenRequest,
    ScreenResponse,
    TrajectoryOut,
)
from .orbital import (
    Satellite,
    build_trajectory,
    iso_utc,
    parse_tle_text,
    state_ecef,
)
from .screening import Conjunction, choose_coarse_step, screen_against_catalog, screen_pair

PUBLIC_TLE_WARNING = (
    "Public TLEs are screening-grade data: miss distances are not a collision probability and "
    "must not be used for operational maneuver decisions."
)


@dataclass
class ScenarioRecord:
    event: EventOut
    primary: Satellite
    secondary: Satellite
    meta: ScreenMeta
    created_at: float = field(default_factory=time.time)
    payload: EventPayload | None = None


def _severity(miss_km: float) -> str:
    if miss_km < 1.0:
        return "critical"
    if miss_km < 5.0:
        return "warning"
    return "watch"


def _make_record(
    conjunction: Conjunction,
    scenario: str,
    event_id: str,
    meta: ScreenMeta,
) -> ScenarioRecord:
    primary = conjunction.primary
    secondary = conjunction.secondary
    tca_s = conjunction.tca_s
    primary_ecef, _, primary_geo = state_ecef(primary, tca_s)
    secondary_ecef, _, _ = state_ecef(secondary, tca_s)
    event = EventOut(
        id=event_id,
        scenario=scenario,
        primary=ObjectRef(**primary.reference()),
        secondary=ObjectRef(**secondary.reference()),
        tca_ms=int(round(tca_s * 1000.0)),
        tca=iso_utc(tca_s),
        miss_distance_km=round(conjunction.miss_distance_km, 3),
        relative_speed_km_s=round(conjunction.relative_speed_km_s, 3),
        severity=_severity(conjunction.miss_distance_km),
        altitude_km=round(float(primary_geo[2]), 2),
        tca_geodetic=GeoPoint(
            lon=round(float(primary_geo[0]), 5),
            lat=round(float(primary_geo[1]), 5),
            alt_km=round(float(primary_geo[2]), 3),
        ),
        primary_ecef_km=[round(float(v), 4) for v in primary_ecef],
        secondary_ecef_km=[round(float(v), 4) for v in secondary_ecef],
    )
    return ScenarioRecord(event=event, primary=primary, secondary=secondary, meta=meta)


def _payload_from_record(record: ScenarioRecord) -> EventPayload:
    if record.payload is not None:
        return record.payload
    tca_s = record.event.tca_ms / 1000.0
    primary_trajectory = build_trajectory(record.primary, tca_s)
    secondary_trajectory = build_trajectory(record.secondary, tca_s)
    tca_ms = record.event.tca_ms
    trajectory_start_ms = max(primary_trajectory["times_ms"][0], secondary_trajectory["times_ms"][0])
    trajectory_end_ms = min(primary_trajectory["times_ms"][-1], secondary_trajectory["times_ms"][-1])
    # Playback is a 20-minute window centred on TCA; the full 1.5-orbit trajectories stay
    # visible as context. Start three minutes early so the encounter arrives quickly.
    half_window_ms = int(PLAYBACK_HALF_WINDOW_SECONDS * 1000.0)
    start_ms = max(trajectory_start_ms, tca_ms - half_window_ms)
    end_ms = min(trajectory_end_ms, tca_ms + half_window_ms)
    initial_ms = max(start_ms, tca_ms - 180_000)
    default_multiplier = 30.0
    record.payload = EventPayload(
        event=record.event,
        primary_trajectory=TrajectoryOut(**primary_trajectory),
        secondary_trajectory=TrajectoryOut(**secondary_trajectory),
        playback=PlaybackOut(
            start_ms=start_ms,
            end_ms=end_ms,
            tca_ms=tca_ms,
            initial_ms=initial_ms,
            default_multiplier=default_multiplier,
        ),
        meta=record.meta,
    )
    return record.payload


class ScenarioService:
    def __init__(self, catalog_service: CatalogService, demo_tle_path: Path = DEMO_TLE_PATH):
        self.catalog_service = catalog_service
        self._records: OrderedDict[str, ScenarioRecord] = OrderedDict()
        self._lock = threading.Lock()
        self._demo_record = self._build_demo(demo_tle_path)
        self._records[DEMO_EVENT_ID] = self._demo_record

    # Demo replay ------------------------------------------------------------------------------

    def _build_demo(self, demo_tle_path: Path) -> ScenarioRecord:
        began = time.perf_counter()
        satellites = parse_tle_text(demo_tle_path.read_text(encoding="utf-8"))
        if len(satellites) < 2:
            raise RuntimeError(f"Demo TLE file {demo_tle_path} does not contain two valid objects")
        by_id = {sat.norad_id: sat for sat in satellites}
        if 24946 in by_id and 22675 in by_id:
            primary, secondary = by_id[24946], by_id[22675]
        else:
            primary, secondary = satellites[0], satellites[1]

        start_s = min(primary.epoch_unix, secondary.epoch_unix)
        end_s = start_s + 48.0 * 3600.0
        threshold_km = 25.0
        conjunctions = screen_pair(
            primary, secondary, start_s, end_s, threshold_km=threshold_km, step_s=10.0
        )
        if not conjunctions:
            raise RuntimeError("No close approach found in the bundled historical replay window")
        best = min(conjunctions, key=lambda item: item.miss_distance_km)
        elapsed_ms = int(round((time.perf_counter() - began) * 1000))
        meta = ScreenMeta(
            source="Bundled historical TLEs (last elements before the 2009-02-10 collision)",
            catalog_fetched_at=None,
            catalog_age_hours=None,
            catalog_stale=False,
            catalog_size=len(satellites),
            prefiltered_objects=len(satellites),
            coarse_step_seconds=10.0,
            window_start_ms=int(round(start_s * 1000)),
            window_end_ms=int(round(end_s * 1000)),
            window_start=iso_utc(start_s),
            window_end=iso_utc(end_s),
            threshold_km=threshold_km,
            computation_ms=elapsed_ms,
            excluded_colocated=0,
            warnings=[
                "Historical replay: the 2009-02-10 collision of Iridium 33 and Cosmos 2251 is "
                "reconstructed from archived public TLEs, not from live tracking data.",
                PUBLIC_TLE_WARNING,
            ],
            truncated=False,
        )
        return _make_record(best, "demo", DEMO_EVENT_ID, meta)

    def demo(self) -> EventPayload:
        return _payload_from_record(self._demo_record)

    # Event lookup -----------------------------------------------------------------------------

    def get_event(self, event_id: str) -> EventPayload | None:
        with self._lock:
            record = self._records.get(event_id)
        if record is None:
            return None
        return _payload_from_record(record)

    # Live screening ---------------------------------------------------------------------------

    def screen(self, request: ScreenRequest) -> ScreenResponse:
        catalog = self.catalog_service.get()
        primary = catalog.find(request.primary_norad_id)
        if primary is None:
            raise LookupError(
                f"NORAD {request.primary_norad_id} is not in the current active catalog. "
                "Search for an active object or try again after the catalog refreshes."
            )

        start_s = time.time()
        end_s = start_s + request.window_hours * 3600.0
        step_s = choose_coarse_step(request.window_hours)
        result = screen_against_catalog(
            primary,
            catalog.satellites,
            start_s,
            end_s,
            threshold_km=request.threshold_km,
            step_s=step_s,
        )

        warnings = [
            PUBLIC_TLE_WARNING,
            "No position covariance is available from TLEs, so no collision probability is "
            "computed. Real Pc requires Conjunction Data Messages (CDMs) with covariance.",
        ]
        if catalog.stale:
            warnings.append(
                "Live catalog refresh failed; screening used the cached catalog fetched at "
                f"{catalog.fetched_at_iso}."
            )
        primary_tle_age_hours = max(0.0, (start_s - primary.epoch_unix) / 3600.0)
        if primary_tle_age_hours > 24.0:
            warnings.append(
                f"The primary object's TLE is {primary_tle_age_hours:.0f} hours old; its position "
                "uncertainty is large."
            )
        if request.window_hours > 24.0:
            warnings.append(
                "TLE accuracy degrades with time; treat predictions beyond 24 hours as indicative."
            )

        ordered = sorted(result.conjunctions, key=lambda item: (item.miss_distance_km, item.tca_s))
        total_events = len(ordered)
        selected = ordered[:SCREEN_RESULT_LIMIT]
        meta = ScreenMeta(
            source=catalog.source,
            catalog_fetched_at=catalog.fetched_at_iso,
            catalog_age_hours=round(catalog.age_hours, 3),
            catalog_stale=catalog.stale,
            catalog_size=result.catalog_size,
            prefiltered_objects=result.prefiltered_objects,
            coarse_step_seconds=round(step_s, 3),
            window_start_ms=int(round(start_s * 1000)),
            window_end_ms=int(round(end_s * 1000)),
            window_start=iso_utc(start_s),
            window_end=iso_utc(end_s),
            threshold_km=request.threshold_km,
            computation_ms=result.computation_ms,
            excluded_colocated=result.excluded_colocated,
            warnings=warnings,
            truncated=total_events > len(selected),
        )

        events: list[EventOut] = []
        with self._lock:
            self._prune_locked()
            for conjunction in selected:
                event_id = uuid.uuid4().hex[:12]
                record = _make_record(conjunction, "live", event_id, meta)
                self._records[event_id] = record
                events.append(record.event)
        return ScreenResponse(events=events, total_events=total_events, meta=meta)

    def _prune_locked(self) -> None:
        cutoff = time.time() - EVENT_TTL_SECONDS
        stale_ids = [
            event_id
            for event_id, record in self._records.items()
            if event_id != DEMO_EVENT_ID and record.created_at < cutoff
        ]
        for event_id in stale_ids:
            self._records.pop(event_id, None)
        live_ids = [event_id for event_id in self._records if event_id != DEMO_EVENT_ID]
        while len(live_ids) > MAX_EVENT_RECORDS:
            self._records.pop(live_ids.pop(0), None)
