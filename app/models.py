"""Pydantic request/response schemas for the public API."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ObjectRef(BaseModel):
    norad_id: int
    name: str
    epoch: str
    period_minutes: float


class GeoPoint(BaseModel):
    lon: float
    lat: float
    alt_km: float


class EventOut(BaseModel):
    id: str
    scenario: Literal["demo", "live"]
    primary: ObjectRef
    secondary: ObjectRef
    tca_ms: int
    tca: str
    miss_distance_km: float
    relative_speed_km_s: float
    severity: Literal["critical", "warning", "watch"]
    altitude_km: float
    tca_geodetic: GeoPoint
    primary_ecef_km: list[float]
    secondary_ecef_km: list[float]


class TrajectoryOut(BaseModel):
    norad_id: int
    name: str
    times_ms: list[int]
    ecef_km: list[list[float]]
    geodetic: list[list[float]]


class PlaybackOut(BaseModel):
    start_ms: int
    end_ms: int
    tca_ms: int
    initial_ms: int
    default_multiplier: float


class ScreenMeta(BaseModel):
    source: str
    catalog_fetched_at: str | None = None
    catalog_age_hours: float | None = None
    catalog_stale: bool = False
    catalog_size: int
    prefiltered_objects: int
    coarse_step_seconds: float
    window_start_ms: int
    window_end_ms: int
    window_start: str
    window_end: str
    threshold_km: float
    computation_ms: int
    excluded_colocated: int = 0
    warnings: list[str] = Field(default_factory=list)
    truncated: bool = False


class EventPayload(BaseModel):
    event: EventOut
    primary_trajectory: TrajectoryOut
    secondary_trajectory: TrajectoryOut
    playback: PlaybackOut
    meta: ScreenMeta


class ScreenRequest(BaseModel):
    primary_norad_id: int = Field(gt=0)
    window_hours: float = Field(default=24.0, ge=1.0, le=72.0)
    threshold_km: float = Field(default=25.0, ge=1.0, le=200.0)


class ScreenResponse(BaseModel):
    events: list[EventOut]
    total_events: int
    meta: ScreenMeta


class CatalogEntry(BaseModel):
    norad_id: int
    name: str
    epoch: str
    period_minutes: float


class CatalogResponse(BaseModel):
    items: list[CatalogEntry]
    source: str
    fetched_at: str
    age_hours: float
    stale: bool
    count: int
    newest_tle_epoch: str
    oldest_tle_epoch: str


class HealthResponse(BaseModel):
    status: Literal["ok"]
    version: str
