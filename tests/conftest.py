"""Shared fixtures and test helpers.

All tests run fully offline: the live-catalog service is replaced by an in-memory stub and the
synthetic TLEs are anchored to the current UTC time so SGP4 propagation stays inside its
accuracy window.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from app.catalog import Catalog, CatalogUnavailableError
from app.config import DEMO_TLE_PATH
from app.main import create_app
from app.orbital import Satellite, parse_tle_text


def epoch_field(epoch: datetime) -> str:
    """Format a datetime as the 14-character TLE epoch ``YYDDD.DDDDDDDD``."""
    day_of_year = (epoch - datetime(epoch.year, 1, 1, tzinfo=UTC)).total_seconds() / 86400.0 + 1.0
    return f"{epoch.year % 100:02d}{day_of_year:012.8f}"


def make_tle(
    norad_id: int,
    name: str,
    *,
    epoch: datetime | None = None,
    inclination_deg: float = 86.3994,
    mean_motion: float = 14.34219863,
    rev_number: int = 59733,
) -> tuple[str, str, str]:
    """Build a structurally valid 3-line TLE from the Iridium 33 template.

    The checksum digits are left untouched because SGP4's parser does not verify them.
    """
    epoch = epoch or datetime.now(UTC)
    line1 = (
        f"1 {norad_id:05d}U 97051C   {epoch_field(epoch)} +.00000153 +00000-0 +47668-4 0  9994"
    )
    line2 = (
        f"2 {norad_id:05d} {inclination_deg:8.4f} 121.7028 0002288 085.1644 274.9812 "
        f"{mean_motion:11.8f}{rev_number:5d}"
    )
    return name, line1, line2


class StubCatalogService:
    """Minimal stand-in for ``CatalogService`` with configurable failures."""

    def __init__(
        self,
        satellites: list[Satellite] | None = None,
        *,
        error: Exception | None = None,
        stale: bool = False,
        source: str = "Test catalog (in-memory)",
    ) -> None:
        self.satellites = list(satellites or [])
        self.error = error
        self.stale = stale
        self.source = source
        self.calls = 0

    def get(self, force_refresh: bool = False) -> Catalog:
        self.calls += 1
        if self.error is not None:
            raise self.error
        return Catalog(
            satellites=self.satellites,
            source=self.source,
            fetched_at=time.time(),
            stale=self.stale,
        )


def offline_catalog_error() -> CatalogUnavailableError:
    return CatalogUnavailableError("Could not reach CelesTrak: offline (simulated)")


@pytest.fixture(scope="session")
def demo_satellites() -> list[Satellite]:
    satellites = parse_tle_text(DEMO_TLE_PATH.read_text(encoding="utf-8"))
    assert [sat.norad_id for sat in satellites] == [24946, 22675]
    return satellites


@pytest.fixture(scope="session")
def live_satellites() -> list[Satellite]:
    """Two satellites that cross at the same node plus one distant GEO object.

    ``TEST SAT A`` and ``TEST SAT B`` share every element except inclination (1 degree apart),
    so they pass through the same point at the ascending node at low relative speed, then drift
    apart. ``TEST GEO`` sits far outside their altitude band and must be prefiltered away.
    """
    epoch = datetime.now(UTC)
    sat_a = Satellite.from_tle(*make_tle(90001, "TEST SAT A", epoch=epoch, inclination_deg=86.3994))
    sat_b = Satellite.from_tle(*make_tle(90002, "TEST SAT B", epoch=epoch, inclination_deg=87.3994))
    geo = Satellite.from_tle(
        *make_tle(90003, "TEST GEO", epoch=epoch, inclination_deg=0.05, mean_motion=1.0027, rev_number=1)
    )
    return [sat_a, sat_b, geo]


@pytest.fixture
def catalog_stub(live_satellites: list[Satellite]) -> StubCatalogService:
    return StubCatalogService(live_satellites)


@pytest.fixture
def client(catalog_stub: StubCatalogService) -> TestClient:
    with TestClient(create_app(catalog_service=catalog_stub)) as test_client:
        yield test_client
