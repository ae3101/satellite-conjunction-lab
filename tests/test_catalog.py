"""Tests for the CelesTrak catalog cache, stale fallback and source labels."""

from __future__ import annotations

import json
import time
from pathlib import Path

import pytest

from app.catalog import (
    ACTIVE_GROUP,
    CATALOG_SOURCE,
    Catalog,
    CatalogService,
    CatalogUnavailableError,
)
from app.config import DEMO_TLE_PATH
from app.orbital import parse_tle_text

DEMO_TLE_TEXT = DEMO_TLE_PATH.read_text(encoding="utf-8")


class FakeResponse:
    def __init__(self, payload: bytes) -> None:
        self.payload = payload

    def read(self) -> bytes:
        return self.payload

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None


def write_cache(directory: Path, *, fetched_at: float, source: str = "CelesTrak GP (GROUP=active)") -> None:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "celestrak_active.tle").write_text(DEMO_TLE_TEXT, encoding="utf-8")
    (directory / "celestrak_active.json").write_text(
        json.dumps(
            {
                "source": source,
                "url": "https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=tle",
                "fetched_at": "ignored",
                "fetched_at_unix": fetched_at,
                "count": 2,
            }
        ),
        encoding="utf-8",
    )


def failing_fetch(*_args: object, **_kwargs: object):
    raise AssertionError("network must not be used when a fresh cache exists")


def test_constants() -> None:
    assert ACTIVE_GROUP == "active"
    assert CATALOG_SOURCE == "CelesTrak GP (GROUP=active)"


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (None, "CelesTrak GP (GROUP=active)"),
        ("https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=tle", "CelesTrak GP (GROUP=active)"),
        ("https://celestrak.org/NORAD/elements/gp.php?group=stations&FORMAT=tle", "CelesTrak GP (GROUP=stations)"),
        ("https://example.test/feed?GROUP=visual", "CelesTrak GP (GROUP=visual)"),
        ("https://example.test/feed", "CelesTrak GP (GROUP=active)"),
    ],
)
def test_source_label(url: str | None, expected: str) -> None:
    assert CatalogService.source_label(url) == expected


def test_fresh_disk_cache_is_used_without_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fetched_at = time.time() - 60.0
    write_cache(tmp_path, fetched_at=fetched_at)
    service = CatalogService(cache_dir=tmp_path, url="https://example.test/feed", ttl_seconds=7200)
    monkeypatch.setattr(service, "_fetch_and_store", failing_fetch)

    catalog = service.get()
    assert isinstance(catalog, Catalog)
    assert catalog.stale is False
    assert [sat.norad_id for sat in catalog.satellites] == [24946, 22675]
    assert catalog.fetched_at == pytest.approx(fetched_at)
    assert catalog.source == "CelesTrak GP (GROUP=active)"
    assert catalog.age_hours == pytest.approx(60.0 / 3600.0, abs=0.01)
    assert catalog.newest_epoch > catalog.oldest_epoch
    assert catalog.find(24946).name == "IRIDIUM 33 (HISTORICAL)"
    assert catalog.find(12345) is None

    # A second call is served from memory.
    assert service.get() is catalog


def test_expired_cache_falls_back_to_stale_when_refresh_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fetched_at = time.time() - 10_000.0
    write_cache(tmp_path, fetched_at=fetched_at, source="CelesTrak GP (GROUP=active)")
    service = CatalogService(cache_dir=tmp_path, url="https://example.test/feed", ttl_seconds=7200)

    def offline() -> Catalog:
        raise CatalogUnavailableError("Could not reach CelesTrak: offline")

    monkeypatch.setattr(service, "_fetch_and_store", offline)
    catalog = service.get()
    assert catalog.stale is True
    assert catalog.fetched_at == pytest.approx(fetched_at)
    assert len(catalog.satellites) == 2
    assert catalog.age_hours > 2.0


def test_missing_cache_and_failed_refresh_raises(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    service = CatalogService(cache_dir=tmp_path / "empty", url="https://example.test/feed")

    def offline() -> Catalog:
        raise CatalogUnavailableError("Could not reach CelesTrak: offline")

    monkeypatch.setattr(service, "_fetch_and_store", offline)
    with pytest.raises(CatalogUnavailableError, match="offline"):
        service.get()


def test_fetch_parses_stores_and_caches_in_memory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_urlopen(request, timeout: float = 0.0):
        calls.append(request.full_url)
        assert "ConjunctionLab" in request.get_header("User-agent", "")
        assert timeout == 5.0
        return FakeResponse(DEMO_TLE_TEXT.encode("utf-8"))

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    url = "https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=tle"
    service = CatalogService(cache_dir=tmp_path / "cache", url=url, ttl_seconds=7200, timeout_seconds=5.0)

    catalog = service.get()
    assert calls == [url]
    assert catalog.stale is False
    assert catalog.source == "CelesTrak GP (GROUP=active)"
    assert [sat.norad_id for sat in catalog.satellites] == [24946, 22675]
    assert len(calls) == 1

    # Cache files were written and the in-memory copy prevents another fetch.
    cache_dir = tmp_path / "cache"
    assert (cache_dir / "celestrak_active.tle").read_text(encoding="utf-8") == DEMO_TLE_TEXT
    meta = json.loads((cache_dir / "celestrak_active.json").read_text(encoding="utf-8"))
    assert meta["count"] == 2
    assert meta["url"] == url
    assert meta["source"] == "CelesTrak GP (GROUP=active)"
    assert meta["fetched_at_unix"] == pytest.approx(catalog.fetched_at)

    monkeypatch.setattr("urllib.request.urlopen", failing_fetch)
    assert service.get() is catalog


def test_fetch_rejects_empty_payload(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: FakeResponse(b"# nothing here\n"))
    service = CatalogService(cache_dir=tmp_path, url="https://example.test/feed")
    with pytest.raises(CatalogUnavailableError, match="no usable TLE sets"):
        service.get()
    assert not (tmp_path / "celestrak_active.tle").exists()


def test_fetch_wraps_network_errors(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_args: object, **_kwargs: object):
        raise OSError("network unreachable")

    monkeypatch.setattr("urllib.request.urlopen", boom)
    service = CatalogService(cache_dir=tmp_path, url="https://example.test/feed")
    with pytest.raises(CatalogUnavailableError, match="Could not reach CelesTrak"):
        service.get()


def test_read_only_cache_location_does_not_break_screening(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A regular file where the cache directory should be makes mkdir fail with OSError.
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("x", encoding="utf-8")
    monkeypatch.setattr("urllib.request.urlopen", lambda *a, **k: FakeResponse(DEMO_TLE_TEXT.encode("utf-8")))
    service = CatalogService(cache_dir=blocker / "cache", url="https://example.test/feed")
    catalog = service.get()
    assert len(catalog.satellites) == 2
    assert catalog.stale is False


def test_corrupt_or_short_cache_is_ignored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "celestrak_active.tle").write_text("garbage\n", encoding="utf-8")
    (tmp_path / "celestrak_active.json").write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(
        "urllib.request.urlopen",
        lambda *a, **k: FakeResponse(DEMO_TLE_TEXT.encode("utf-8")),
    )
    service = CatalogService(cache_dir=tmp_path, url="https://example.test/feed")
    catalog = service.get()
    assert catalog.stale is False
    assert len(parse_tle_text((tmp_path / "celestrak_active.tle").read_text(encoding="utf-8"))) == 2

    # Without a successful fetch the corrupt cache cannot be served.
    (tmp_path / "celestrak_active.tle").write_text("garbage\n", encoding="utf-8")
    service._memory = None

    def offline() -> Catalog:
        raise CatalogUnavailableError("Could not reach CelesTrak: offline")

    monkeypatch.setattr(service, "_fetch_and_store", offline)
    with pytest.raises(CatalogUnavailableError):
        service.get()
