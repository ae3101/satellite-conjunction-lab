"""HTTP API tests driven through FastAPI's TestClient (offline, stub catalog)."""

from __future__ import annotations

from datetime import datetime

import pytest
from fastapi.testclient import TestClient

from app.config import DEMO_EVENT_ID, VERSION
from app.main import create_app
from app.models import CatalogResponse, EventPayload, HealthResponse, ScreenResponse

from .conftest import StubCatalogService, offline_catalog_error


def test_health(client: TestClient) -> None:
    response = client.get("/api/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "version": VERSION}
    HealthResponse.model_validate(response.json())


def test_openapi_schema_documents_disclaimer(client: TestClient) -> None:
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == "Conjunction Lab API"
    assert schema["info"]["version"] == VERSION
    assert "not collision probabilities" in schema["info"]["description"]
    assert {
        "/api/health",
        "/api/demo",
        "/api/screen",
        "/api/events/{event_id}",
        "/api/catalog",
    } <= set(schema["paths"])
    assert client.get("/docs").status_code == 200


def test_frontend_is_served(client: TestClient) -> None:
    index = client.get("/")
    assert index.status_code == 200
    assert index.headers["content-type"].startswith("text/html")
    html = index.text
    assert "Conjunction Lab" in html
    assert "/static/app.js" in html
    assert "/static/styles.css" in html
    assert "cesium@1.148.1" in html
    assert "Screening-grade only." in html

    script = client.get("/static/app.js")
    assert script.status_code == 200
    assert "javascript" in script.headers["content-type"]
    assert "Cesium" in script.text

    styles = client.get("/static/styles.css")
    assert styles.status_code == 200
    assert styles.headers["content-type"].startswith("text/css")

    favicon = client.get("/favicon.ico")
    assert favicon.status_code == 200
    assert str(favicon.url).endswith("/static/favicon.svg")
    assert "svg" in favicon.headers["content-type"]


def test_demo_endpoint(client: TestClient) -> None:
    response = client.get("/api/demo")
    assert response.status_code == 200
    data = response.json()
    payload = EventPayload.model_validate(data)
    assert payload.event.id == DEMO_EVENT_ID
    assert payload.event.primary.norad_id == 24946
    assert payload.event.secondary.norad_id == 22675
    assert payload.event.severity == "critical"
    assert payload.event.miss_distance_km == pytest.approx(0.698, abs=0.001)
    assert payload.playback.start_ms == payload.event.tca_ms - 600_000
    assert payload.playback.end_ms == payload.event.tca_ms + 600_000
    assert payload.playback.initial_ms == payload.event.tca_ms - 180_000
    assert len(payload.primary_trajectory.times_ms) == 601
    assert len(payload.secondary_trajectory.times_ms) == 601
    assert payload.meta.catalog_size == 2
    assert any("not a collision probability" in warning for warning in payload.meta.warnings)
    datetime.fromisoformat(payload.event.tca.replace("Z", "+00:00"))


def test_demo_event_is_also_available_by_id(client: TestClient) -> None:
    by_id = client.get(f"/api/events/{DEMO_EVENT_ID}")
    assert by_id.status_code == 200
    assert by_id.json() == client.get("/api/demo").json()


def test_unknown_event_returns_404(client: TestClient) -> None:
    response = client.get("/api/events/not-a-real-event")
    assert response.status_code == 404
    assert "Event not found or expired" in response.json()["detail"]


def test_catalog_endpoint(client: TestClient, catalog_stub: StubCatalogService) -> None:
    response = client.get("/api/catalog")
    assert response.status_code == 200
    data = CatalogResponse.model_validate(response.json())
    assert data.count == len(data.items) == 3
    assert [item.norad_id for item in data.items] == [90003, 90001, 90002]  # TEST GEO, SAT A, SAT B
    assert data.source == "Test catalog (in-memory)"
    assert data.stale is False
    assert data.age_hours >= 0.0
    # The synthetic TLEs share one epoch, so newest and oldest coincide.
    assert data.newest_tle_epoch == data.oldest_tle_epoch
    assert data.fetched_at.endswith("Z")
    assert catalog_stub.calls == 1


def test_catalog_unavailable_returns_503_but_demo_still_works() -> None:
    failing = StubCatalogService(error=offline_catalog_error())
    with TestClient(create_app(catalog_service=failing)) as client:
        catalog_response = client.get("/api/catalog")
        assert catalog_response.status_code == 503
        detail = catalog_response.json()["detail"]
        assert "Could not reach CelesTrak" in detail
        assert "Live screening is unavailable" in detail

        screen_response = client.post("/api/screen", json={"primary_norad_id": 90001})
        assert screen_response.status_code == 503
        assert "the historical replay works without it" in screen_response.json()["detail"]

        demo_response = client.get("/api/demo")
        assert demo_response.status_code == 200
        assert demo_response.json()["event"]["id"] == DEMO_EVENT_ID


def test_screen_and_fetch_event(client: TestClient) -> None:
    response = client.post(
        "/api/screen",
        json={"primary_norad_id": 90001, "window_hours": 6, "threshold_km": 25},
    )
    assert response.status_code == 200
    screen = ScreenResponse.model_validate(response.json())
    assert 1 <= screen.total_events <= 25
    assert len(screen.events) == screen.total_events
    assert screen.meta.truncated is False
    assert screen.meta.coarse_step_seconds == 120.0
    assert screen.meta.prefiltered_objects == 1
    assert screen.meta.catalog_size == 3

    first = screen.events[0]
    assert first.scenario == "live"
    assert first.primary.norad_id == 90001
    assert first.secondary.norad_id == 90002
    assert first.miss_distance_km <= 25.0
    assert screen.meta.window_start_ms <= first.tca_ms <= screen.meta.window_end_ms

    event_response = client.get(f"/api/events/{first.id}")
    assert event_response.status_code == 200
    payload = EventPayload.model_validate(event_response.json())
    assert payload.event.id == first.id
    assert payload.event.tca_ms == first.tca_ms
    assert payload.playback.tca_ms == first.tca_ms
    assert payload.playback.start_ms == first.tca_ms - 600_000
    assert payload.playback.end_ms == first.tca_ms + 600_000
    assert payload.playback.initial_ms == first.tca_ms - 180_000
    assert payload.primary_trajectory.times_ms[300] == first.tca_ms
    assert payload.secondary_trajectory.times_ms[300] == first.tca_ms
    assert payload.meta.source == "Test catalog (in-memory)"
    assert any("No position covariance" in warning for warning in payload.meta.warnings)


def test_screen_window_defaults(client: TestClient) -> None:
    # Omitted window_hours / threshold_km use the documented defaults (24 h, 25 km).
    response = client.post("/api/screen", json={"primary_norad_id": 90001})
    assert response.status_code == 200
    screen = ScreenResponse.model_validate(response.json())
    assert screen.meta.threshold_km == 25.0
    assert abs(
        (screen.meta.window_end_ms - screen.meta.window_start_ms) - 24.0 * 3600.0 * 1000.0
    ) < 1000.0
    assert screen.meta.truncated is True
    assert len(screen.events) == 25
    assert screen.total_events > 25


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"primary_norad_id": 0},
        {"primary_norad_id": -5},
        {"primary_norad_id": 90001, "window_hours": 0.5},
        {"primary_norad_id": 90001, "window_hours": 73},
        {"primary_norad_id": 90001, "threshold_km": 0.5},
        {"primary_norad_id": 90001, "threshold_km": 250},
        {"primary_norad_id": "not-a-number"},
    ],
)
def test_screen_rejects_invalid_requests(client: TestClient, body: dict) -> None:
    response = client.post("/api/screen", json=body)
    assert response.status_code == 422


def test_screen_unknown_norad_returns_404(client: TestClient) -> None:
    response = client.post("/api/screen", json={"primary_norad_id": 12345})
    assert response.status_code == 404
    assert "NORAD 12345 is not in the current active catalog" in response.json()["detail"]
