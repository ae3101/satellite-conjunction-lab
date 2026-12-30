"""Unit tests for TLE parsing, SGP4 propagation, frame conversion and trajectory packaging."""

from __future__ import annotations

import math
from datetime import UTC, datetime

import numpy as np
import pytest

from app.orbital import (
    J2000_JD,
    WGS84_A_KM,
    WGS84_E2,
    Satellite,
    build_trajectory,
    datetime_to_unix,
    ecef_to_geodetic,
    gmst_radians,
    iso_utc,
    parse_tle_text,
    propagate_scalar,
    propagate_times,
    state_ecef,
    teme_to_ecef,
    unix_to_datetime,
    unix_to_jd_fr,
)

from .conftest import make_tle

# 2009-02-10T16:55:59.796Z, the reconstructed demo collision time.
DEMO_TCA_S = 1234284959.796


def geodetic_to_ecef(lon_deg: float, lat_deg: float, alt_km: float) -> np.ndarray:
    lon, lat = math.radians(lon_deg), math.radians(lat_deg)
    n = WGS84_A_KM / math.sqrt(1.0 - WGS84_E2 * math.sin(lat) ** 2)
    return np.array(
        [
            (n + alt_km) * math.cos(lat) * math.cos(lon),
            (n + alt_km) * math.cos(lat) * math.sin(lon),
            (n * (1.0 - WGS84_E2) + alt_km) * math.sin(lat),
        ]
    )


def test_parse_demo_tles(demo_satellites: list[Satellite]) -> None:
    iridium, cosmos = demo_satellites
    assert iridium.norad_id == 24946
    assert iridium.name == "IRIDIUM 33 (HISTORICAL)"
    assert cosmos.norad_id == 22675
    assert cosmos.name == "COSMOS 2251 (HISTORICAL)"
    assert iridium.period_minutes == pytest.approx(100.403, abs=0.01)
    assert cosmos.period_minutes == pytest.approx(100.619, abs=0.01)
    # Both objects orbit at roughly 775-790 km altitude.
    assert 760.0 < iridium.perigee_altitude_km < 790.0
    assert 760.0 < iridium.apogee_altitude_km < 800.0
    assert iridium.perigee_altitude_km <= iridium.apogee_altitude_km
    assert 760.0 < cosmos.perigee_altitude_km < 800.0
    assert 760.0 < cosmos.apogee_altitude_km < 810.0
    assert iridium.reference() == {
        "norad_id": 24946,
        "name": "IRIDIUM 33 (HISTORICAL)",
        "epoch": "2009-02-09T18:49:39.281Z",
        "period_minutes": iridium.reference()["period_minutes"],
    }


def test_parse_tle_text_skips_noise_and_accepts_two_line_sets() -> None:
    epoch = datetime(2026, 6, 1, tzinfo=UTC)
    _, line1, line2 = make_tle(90010, "IGNORED", epoch=epoch)
    text = "\n".join(
        [
            "# comment",
            "",
            "garbage line",
            "1 90011U 00000A",  # truncated pair: must be skipped, not crash
            line1,
            line2,  # valid two-line set without a name line
            "BROKEN SAT",
            line1.replace("90010", "90012"),
            "not a line two",
        ]
    )
    satellites = parse_tle_text(text)
    assert [sat.norad_id for sat in satellites] == [90010]
    assert satellites[0].name == "NORAD 90010"


def test_parse_tle_text_cleans_display_names() -> None:
    epoch = datetime(2026, 6, 1, tzinfo=UTC)
    _, line1, line2 = make_tle(90013, "X", epoch=epoch)
    parsed = parse_tle_text(f"0  NOAA   20 (JPSS-1)  \n{line1}\n{line2}\n")
    assert parsed[0].name == "NOAA 20 (JPSS-1)"


@pytest.mark.parametrize(
    ("line1", "line2", "message"),
    [
        ("not a tle", "not a tle", "Not a valid two-line element set"),
        ("1 24946U 97051C", "2 24946", "SGP4 rejected TLE"),
    ],
)
def test_from_tle_rejects_malformed_lines(line1: str, line2: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Satellite.from_tle("BROKEN", line1, line2)


def test_time_helpers() -> None:
    assert iso_utc(0.0) == "1970-01-01T00:00:00.000Z"
    assert iso_utc(1234284959.7956) == "2009-02-10T16:55:59.795Z"
    assert iso_utc(datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)) == "2026-01-02T03:04:05.000Z"
    assert datetime_to_unix(datetime(1970, 1, 1)) == 0.0
    assert datetime_to_unix(datetime(1970, 1, 1, 0, 0, 10)) == 10.0
    assert unix_to_datetime(0.0) == datetime(1970, 1, 1, tzinfo=UTC)

    jd, fr = unix_to_jd_fr([0.0, 946728000.0, 946728000.0 + 43200.0])
    # 1970-01-01T00:00:00Z is JD 2440587.5; J2000.0 (2000-01-01T12:00:00Z) is JD 2451545.0.
    assert jd.tolist() == [2440587.0, 2451545.0, 2451545.0]
    assert fr.tolist() == pytest.approx([0.5, 0.0, 0.5])
    assert np.isscalar(unix_to_jd_fr(946728000.0)[0]) or np.ndim(unix_to_jd_fr(946728000.0)[0]) == 0


def test_gmst_at_j2000_and_rate() -> None:
    # At J2000.0 (2000-01-01T12:00:00Z) GMST is 280.46061837 degrees.
    assert float(gmst_radians(J2000_JD)) == pytest.approx(math.radians(280.46061837), abs=1e-9)
    one_day = float(gmst_radians(J2000_JD + 1.0))
    # Earth turns 1.0027379 sidereal rotations per UT1 day.
    assert (one_day - float(gmst_radians(J2000_JD))) % (2.0 * math.pi) == pytest.approx(
        2.0 * math.pi * 0.002737909, abs=1e-4
    )
    array = gmst_radians(np.array([J2000_JD, J2000_JD + 1.0]))
    assert array.shape == (2,)
    assert np.all((array >= 0.0) & (array < 2.0 * math.pi))


def test_teme_to_ecef_is_a_rotation_by_gmst() -> None:
    rng = np.random.default_rng(7)
    vectors = rng.normal(size=(5, 3)) * 7000.0
    jd = 2461000.25
    rotated = teme_to_ecef(vectors, jd)
    assert rotated.shape == vectors.shape
    np.testing.assert_allclose(np.linalg.norm(rotated, axis=1), np.linalg.norm(vectors, axis=1))
    np.testing.assert_allclose(rotated[:, 2], vectors[:, 2])

    theta = float(gmst_radians(jd))
    x = math.cos(theta) * vectors[0, 0] + math.sin(theta) * vectors[0, 1]
    y = -math.sin(theta) * vectors[0, 0] + math.cos(theta) * vectors[0, 1]
    np.testing.assert_allclose(rotated[0], [x, y, vectors[0, 2]], atol=1e-9)


@pytest.mark.parametrize(
    ("lon", "lat", "alt"),
    [
        (0.0, 0.0, 500.0),
        (172.077, 72.506, 788.6),
        (-73.9857, 40.7484, 0.4),
        (-120.0, -45.0, 35786.0),
        (30.0, 89.9, 100.0),
        (-150.0, -89.95, 100.0),
    ],
)
def test_ecef_geodetic_roundtrip(lon: float, lat: float, alt: float) -> None:
    ecef = geodetic_to_ecef(lon, lat, alt)
    out_lon, out_lat, out_alt = ecef_to_geodetic(ecef)
    assert float(out_lon) == pytest.approx(lon, abs=1e-7)
    assert float(out_lat) == pytest.approx(lat, abs=1e-7)
    assert float(out_alt) == pytest.approx(alt, abs=1e-5)


def test_ecef_geodetic_handles_arrays_and_poles() -> None:
    points = np.array([[7000.0, 0.0, 0.0], [0.0, 0.0, 7000.0], [0.0, 0.0, -7000.0]])
    lon, lat, alt = ecef_to_geodetic(points)
    assert lon.shape == lat.shape == alt.shape == (3,)
    assert float(lat[1]) == pytest.approx(90.0, abs=1e-9)
    assert float(lat[2]) == pytest.approx(-90.0, abs=1e-9)
    # At the pole the altitude is measured along the polar radius (b = a * sqrt(1 - e^2)).
    polar_radius = WGS84_A_KM * math.sqrt(1.0 - WGS84_E2)
    assert float(alt[1]) == pytest.approx(7000.0 - polar_radius, abs=1e-6)
    assert float(alt[2]) == pytest.approx(7000.0 - polar_radius, abs=1e-6)


def test_propagate_times_matches_scalar(demo_satellites: list[Satellite]) -> None:
    iridium = demo_satellites[0]
    times = DEMO_TCA_S + np.array([-600.0, -60.0, 0.0, 60.0, 600.0])
    errors, positions, velocities = propagate_times(iridium, times)
    assert errors.tolist() == [0] * 5
    assert positions.shape == (5, 3)
    assert velocities.shape == (5, 3)
    for index, when in enumerate(times):
        state = propagate_scalar(iridium, float(when))
        assert state is not None
        np.testing.assert_allclose(positions[index], state[0], rtol=0, atol=1e-9)
        np.testing.assert_allclose(velocities[index], state[1], rtol=0, atol=1e-9)


def test_state_ecef_at_demo_tca(demo_satellites: list[Satellite]) -> None:
    iridium, cosmos = demo_satellites
    state_a = state_ecef(iridium, DEMO_TCA_S)
    state_b = state_ecef(cosmos, DEMO_TCA_S)
    assert state_a is not None and state_b is not None
    r_a, v_a, geo_a = state_a
    r_b, _v_b, geo_b = state_b

    # The reconstructed close approach happens over northern Siberia at ~789 km altitude.
    assert float(geo_a[0]) == pytest.approx(172.077, abs=0.01)
    assert float(geo_a[1]) == pytest.approx(72.506, abs=0.01)
    assert float(geo_a[2]) == pytest.approx(788.61, abs=0.05)
    assert float(np.linalg.norm(r_a)) == pytest.approx(
        float(np.linalg.norm(geodetic_to_ecef(*geo_a))), abs=1e-6
    )
    # The two archived TLEs put the satellites within ~1 km of each other at TCA.
    miss_km = float(np.linalg.norm(r_a - r_b))
    assert 0.5 < miss_km < 0.9
    assert float(np.linalg.norm(v_a)) == pytest.approx(7.5, abs=0.2)
    assert geo_b.shape == (3,)


def test_build_trajectory_window_and_samples(demo_satellites: list[Satellite]) -> None:
    iridium = demo_satellites[0]
    trajectory = build_trajectory(iridium, DEMO_TCA_S)
    assert trajectory["norad_id"] == 24946
    assert trajectory["name"] == "IRIDIUM 33 (HISTORICAL)"
    assert len(trajectory["times_ms"]) == 601
    assert trajectory["times_ms"][300] == round(DEMO_TCA_S * 1000)
    assert trajectory["times_ms"] == sorted(trajectory["times_ms"])

    # 1.5 orbital periods of a ~100.4 minute orbit: +/- 0.75 * period around TCA.
    half_span_ms = trajectory["times_ms"][-1] - trajectory["times_ms"][300]
    assert half_span_ms / 1000.0 == pytest.approx(0.75 * iridium.period_minutes * 60.0, abs=1.0)

    assert len(trajectory["ecef_km"]) == len(trajectory["geodetic"]) == 601
    center_geo = trajectory["geodetic"][300]
    assert center_geo[0] == pytest.approx(172.077, abs=0.05)
    assert center_geo[1] == pytest.approx(72.506, abs=0.05)
    assert center_geo[2] == pytest.approx(788.6, abs=0.2)
    for row in trajectory["geodetic"][::50]:
        assert -180.0 <= row[0] <= 180.0
        assert -90.0 <= row[1] <= 90.0
        # Osculating altitude oscillates around the ~789 km mean altitude; stay well inside LEO.
        assert 700.0 < row[2] < 850.0
    for ecef in trajectory["ecef_km"][::100]:
        radius_km = float(np.linalg.norm(ecef))
        assert WGS84_A_KM + 700.0 < radius_km < WGS84_A_KM + 850.0
