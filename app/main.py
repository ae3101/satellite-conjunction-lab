"""FastAPI application: JSON API plus the static CesiumJS front end."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles

from .catalog import CatalogService, CatalogUnavailableError
from .config import (
    CACHE_DIR,
    CATALOG_TIMEOUT_SECONDS,
    CATALOG_TTL_SECONDS,
    CELESTRAK_ACTIVE_URL,
    FRONTEND_DIR,
    VERSION,
)
from .models import (
    CatalogEntry,
    CatalogResponse,
    EventPayload,
    HealthResponse,
    ScreenRequest,
    ScreenResponse,
)
from .orbital import iso_utc
from .scenarios import ScenarioService


def create_app(
    catalog_service: CatalogService | None = None,
    scenario_service: ScenarioService | None = None,
    frontend_dir: Path = FRONTEND_DIR,
) -> FastAPI:
    catalog = catalog_service or CatalogService(
        cache_dir=CACHE_DIR,
        url=CELESTRAK_ACTIVE_URL,
        ttl_seconds=CATALOG_TTL_SECONDS,
        timeout_seconds=CATALOG_TIMEOUT_SECONDS,
    )
    scenarios = scenario_service or ScenarioService(catalog)

    app = FastAPI(
        title="Conjunction Lab API",
        version=VERSION,
        description=(
            "Screening-grade satellite close-approach prediction and trajectory data. "
            "Public TLEs carry no covariance; results are not collision probabilities and must "
            "not be used for operational decisions."
        ),
    )
    app.state.catalog_service = catalog
    app.state.scenario_service = scenarios

    @app.get("/api/health", response_model=HealthResponse, tags=["system"])
    def health() -> HealthResponse:
        return HealthResponse(status="ok", version=VERSION)

    @app.get("/api/demo", response_model=EventPayload, tags=["scenarios"])
    def demo() -> EventPayload:
        """Historical replay of the 2009 Iridium 33 / Cosmos 2251 collision from archived TLEs."""
        return scenarios.demo()

    @app.post("/api/screen", response_model=ScreenResponse, tags=["scenarios"])
    def screen(request: ScreenRequest) -> ScreenResponse:
        """Screen one active object against the full CelesTrak active catalog."""
        try:
            return scenarios.screen(request)
        except CatalogUnavailableError as exc:
            raise HTTPException(
                status_code=503,
                detail=(
                    f"{exc} Live screening needs a fresh or cached CelesTrak catalog; "
                    "the historical replay works without it."
                ),
            ) from exc
        except LookupError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.get("/api/events/{event_id}", response_model=EventPayload, tags=["scenarios"])
    def event(event_id: str) -> EventPayload:
        """Return trajectories and playback metadata for a previously screened event."""
        payload = scenarios.get_event(event_id)
        if payload is None:
            raise HTTPException(
                status_code=404,
                detail="Event not found or expired. Run the screen again to create a new event.",
            )
        return payload

    @app.get("/api/catalog", response_model=CatalogResponse, tags=["catalog"])
    def catalog_index() -> CatalogResponse:
        """Return the active catalog (cached for two hours) for the object picker."""
        try:
            live = catalog.get()
        except CatalogUnavailableError as exc:
            raise HTTPException(
                status_code=503,
                detail=f"{exc} Live screening is unavailable until CelesTrak can be reached.",
            ) from exc
        items = sorted(
            (CatalogEntry(**satellite.reference()) for satellite in live.satellites),
            key=lambda entry: entry.name.upper(),
        )
        return CatalogResponse(
            items=items,
            source=live.source,
            fetched_at=live.fetched_at_iso,
            age_hours=round(live.age_hours, 3),
            stale=live.stale,
            count=len(items),
            newest_tle_epoch=iso_utc(live.newest_epoch),
            oldest_tle_epoch=iso_utc(live.oldest_epoch),
        )

    if frontend_dir.exists():
        app.mount("/static", StaticFiles(directory=frontend_dir), name="static")

        @app.get("/", include_in_schema=False)
        def index() -> FileResponse:
            return FileResponse(frontend_dir / "index.html")

        @app.get("/favicon.ico", include_in_schema=False)
        def favicon() -> RedirectResponse:
            return RedirectResponse(url="/static/favicon.svg")

    return app


app = create_app()
