"""Orbital mechanics helpers: TLE parsing, SGP4 propagation, frame and trajectory utilities.

Positions from SGP4 are in the TEME frame. For visualization and ground tracks they are rotated
into an Earth-fixed frame with GMST (the IAU 1982 expression). That ignores polar motion and the
UT1-UTC difference, which is far below the error of public TLEs, but is not a substitute for a
full IERS Earth-orientation model when metre-level frame accuracy matters.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime

import numpy as np
from sgp4.api import Satrec, SatrecArray

# Time helpers ---------------------------------------------------------------------------------

J2000_UNIX_S = 946728000.0  # 2000-01-01T12:00:00Z
J2000_JD = 2451545.0

# WGS84 ellipsoid (km)
WGS84_A_KM = 6378.137
WGS84_F = 1.0 / 298.257223563
WGS84_E2 = WGS84_F * (2.0 - WGS84_F)


def unix_to_jd_fr(times_s: np.ndarray | float) -> tuple[np.ndarray, np.ndarray]:
    """Split Unix seconds into SGP4's (whole Julian day, fractional day) pair."""
    days = (np.asarray(times_s, dtype=np.float64) - J2000_UNIX_S) / 86400.0
    whole = np.floor(days)
    return J2000_JD + whole, days - whole


def utc_now() -> datetime:
    return datetime.now(UTC)


def unix_to_datetime(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=UTC)


def datetime_to_unix(dt: datetime) -> float:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.timestamp()


def iso_utc(value: float | datetime) -> str:
    """ISO-8601 UTC string with millisecond precision and a trailing Z."""
    dt = unix_to_datetime(value) if isinstance(value, (int, float)) else value.astimezone(UTC)
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


# Satellites and TLE parsing -------------------------------------------------------------------


def _clean_name(name: str) -> str:
    name = name.strip()
    if name.startswith("0 "):
        name = name[2:].strip()
    return " ".join(name.split())


@dataclass(slots=True)
class Satellite:
    """A parsed two-line element set plus its SGP4 propagator."""

    norad_id: int
    name: str
    line1: str
    line2: str
    satrec: Satrec

    @classmethod
    def from_tle(cls, name: str, line1: str, line2: str) -> Satellite:
        line1 = line1.strip()
        line2 = line2.strip()
        if not line1.startswith("1 ") or not line2.startswith("2 "):
            raise ValueError("Not a valid two-line element set")
        satrec = Satrec.twoline2rv(line1, line2)
        if satrec.error != 0:
            raise ValueError(f"SGP4 rejected TLE (error {satrec.error})")
        if satrec.satnum <= 0:
            raise ValueError("TLE has no NORAD catalog number")
        display = _clean_name(name) or f"NORAD {satrec.satnum}"
        return cls(
            norad_id=int(satrec.satnum),
            name=display,
            line1=line1,
            line2=line2,
            satrec=satrec,
        )

    @property
    def epoch_unix(self) -> float:
        jd = self.satrec.jdsatepoch + self.satrec.jdsatepochF
        return (jd - 2440587.5) * 86400.0

    @property
    def epoch(self) -> datetime:
        return unix_to_datetime(self.epoch_unix)

    @property
    def period_minutes(self) -> float:
        mean_motion = float(self.satrec.no_kozai)  # rad / min
        if not math.isfinite(mean_motion) or mean_motion <= 0:
            return 90.0
        return 2.0 * math.pi / mean_motion

    @property
    def perigee_altitude_km(self) -> float:
        # sgp4 stores altp / alta as height above one Earth radius, in units of Earth radii
        # (sgp4.propagation: altp = a * (1 - ecco) - 1).
        return float(self.satrec.altp) * WGS84_A_KM

    @property
    def apogee_altitude_km(self) -> float:
        return float(self.satrec.alta) * WGS84_A_KM

    def reference(self) -> dict:
        return {
            "norad_id": self.norad_id,
            "name": self.name,
            "epoch": iso_utc(self.epoch),
            "period_minutes": round(self.period_minutes, 3),
        }


def parse_tle_text(text: str) -> list[Satellite]:
    """Parse a stream of 3-line TLE sets (name, line 1, line 2), skipping comments.

    The parser is deliberately tolerant: comments starting with ``#``, blank lines and malformed
    entries are skipped, so a partially corrupt catalog fetch does not discard every object.
    """
    lines = [line.strip() for line in text.splitlines()]
    satellites: list[Satellite] = []
    i = 0
    while i < len(lines):
        current = lines[i]
        if not current or current.startswith("#"):
            i += 1
            continue
        if current.startswith("1 ") or current.startswith("2 "):
            # Tolerate two-line sets with no name line.
            if current.startswith("1 ") and i + 1 < len(lines) and lines[i + 1].startswith("2 "):
                name, line1, line2 = "", current, lines[i + 1]
                i += 2
            else:
                i += 1
                continue
        elif (
            i + 2 < len(lines)
            and lines[i + 1].startswith("1 ")
            and lines[i + 2].startswith("2 ")
        ):
            name, line1, line2 = current, lines[i + 1], lines[i + 2]
            i += 3
        else:
            i += 1
            continue
        try:
            satellites.append(Satellite.from_tle(name, line1, line2))
        except (ValueError, TypeError, IndexError):
            continue
    return satellites


# Propagation ----------------------------------------------------------------------------------


def propagate_scalar(sat: Satellite, time_s: float) -> tuple[np.ndarray, np.ndarray] | None:
    """Propagate one satellite to one instant. Returns TEME position/velocity (km, km/s)."""
    jd, fr = unix_to_jd_fr(time_s)
    error, position, velocity = sat.satrec.sgp4(float(jd), float(fr))
    if error != 0:
        return None
    return np.asarray(position, dtype=np.float64), np.asarray(velocity, dtype=np.float64)


def propagate_times(sat: Satellite, times_s: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Propagate one satellite across many times with ``Satrec.sgp4_array``.

    Returns ``(error_codes, r_teme_km, v_teme_km_s)`` with shapes ``(T,)``, ``(T, 3)``, ``(T, 3)``.
    """
    jd, fr = unix_to_jd_fr(times_s)
    error, position, velocity = sat.satrec.sgp4_array(jd, fr)
    return np.asarray(error), np.asarray(position, dtype=np.float64), np.asarray(velocity, dtype=np.float64)


def propagate_many_times(
    satellites: list[Satellite], times_s: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Propagate many satellites at the same times using SGP4's vectorized batch propagator.

    Returns ``(error_codes, r_teme_km, v_teme_km_s)`` with shapes ``(N, T)``, ``(N, T, 3)``,
    ``(N, T, 3)``. Time is the second axis, as returned by ``sgp4.api.SatrecArray.sgp4``.
    """
    jd, fr = unix_to_jd_fr(times_s)
    array = SatrecArray([sat.satrec for sat in satellites])
    error, position, velocity = array.sgp4(jd, fr)
    return (
        np.asarray(error),
        np.asarray(position, dtype=np.float64),
        np.asarray(velocity, dtype=np.float64),
    )


# Frames and geometry --------------------------------------------------------------------------


def gmst_radians(jd_ut1: np.ndarray | float) -> np.ndarray:
    """Greenwich mean sidereal time using the IAU 1982 expression (Vallado's ``gstime``)."""
    t = (np.asarray(jd_ut1, dtype=np.float64) - 2451545.0) / 36525.0
    seconds = (
        -6.2e-6 * t**3
        + 0.093104 * t**2
        + (876600.0 * 3600.0 + 8640184.812866) * t
        + 67310.54841
    )
    return np.mod(seconds * (math.pi / 180.0) / 240.0, 2.0 * math.pi)


def teme_to_ecef(r_teme_km: np.ndarray, jd_ut1: np.ndarray | float) -> np.ndarray:
    """Rotate TEME position vectors into an Earth-fixed frame by GMST (approximate ITRF)."""
    r = np.asarray(r_teme_km, dtype=np.float64)
    theta = np.asarray(gmst_radians(jd_ut1), dtype=np.float64)
    cos_t = np.cos(theta)
    sin_t = np.sin(theta)
    x = cos_t * r[..., 0] + sin_t * r[..., 1]
    y = -sin_t * r[..., 0] + cos_t * r[..., 1]
    return np.stack([x, y, r[..., 2]], axis=-1)


def _geodetic_altitude(
    p: np.ndarray, z: np.ndarray, lat: np.ndarray, n: np.ndarray
) -> np.ndarray:
    """Height above the ellipsoid, choosing the well-conditioned formula near the poles."""
    cos_lat = np.cos(lat)
    sin_lat = np.sin(lat)
    equatorial = np.abs(cos_lat) > 0.1
    safe_cos = np.where(equatorial, cos_lat, 1.0)
    safe_sin = np.where(np.abs(sin_lat) > 1e-12, sin_lat, 1.0)
    return np.where(
        equatorial,
        p / safe_cos - n,
        z / safe_sin - n * (1.0 - WGS84_E2),
    )


def ecef_to_geodetic(r_ecef_km: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Convert ECEF positions (km) to WGS84 geodetic ``(lon_deg, lat_deg, altitude_km)``."""
    r = np.asarray(r_ecef_km, dtype=np.float64)
    x, y, z = r[..., 0], r[..., 1], r[..., 2]
    lon = np.arctan2(y, x)
    p = np.hypot(x, y)
    lat = np.arctan2(z, p * (1.0 - WGS84_E2))
    for _ in range(6):
        sin_lat = np.sin(lat)
        n = WGS84_A_KM / np.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
        alt = _geodetic_altitude(p, z, lat, n)
        lat = np.arctan2(z, p * (1.0 - WGS84_E2 * n / (n + alt)))
    sin_lat = np.sin(lat)
    n = WGS84_A_KM / np.sqrt(1.0 - WGS84_E2 * sin_lat * sin_lat)
    alt = _geodetic_altitude(p, z, lat, n)
    return np.degrees(lon), np.degrees(lat), alt


def state_ecef(sat: Satellite, time_s: float) -> tuple[np.ndarray, np.ndarray, np.ndarray] | None:
    """Return ``(r_ecef_km, v_ecef_km_s, r_geodetic)`` at one instant, or ``None`` on SGP4 error."""
    state = propagate_scalar(sat, time_s)
    if state is None:
        return None
    r_teme, v_teme = state
    jd, _ = unix_to_jd_fr(time_s)
    theta = float(gmst_radians(jd))
    cos_t, sin_t = math.cos(theta), math.sin(theta)
    rotation = np.array([[cos_t, sin_t, 0.0], [-sin_t, cos_t, 0.0], [0.0, 0.0, 1.0]])
    r_ecef = rotation @ r_teme
    v_ecef = rotation @ v_teme
    lon, lat, alt = ecef_to_geodetic(r_ecef)
    return r_ecef, v_ecef, np.array([float(lon), float(lat), float(alt)])


# Trajectory packaging for the browser ---------------------------------------------------------


def build_trajectory(sat: Satellite, center_s: float, samples: int = 601) -> dict:
    """Build an Earth-fixed trajectory centered on ``center_s`` for the 3D viewer.

    The window spans 1.5 orbital periods (capped at +/- 8 hours, min +/- 15 minutes), with an odd
    number of samples so the center instant (TCA) is always included exactly.
    """
    period_s = sat.period_minutes * 60.0
    half_span_s = max(15.0 * 60.0, min(0.75 * period_s, 8.0 * 3600.0))
    times = np.linspace(center_s - half_span_s, center_s + half_span_s, samples)
    errors, r_teme, _ = propagate_times(sat, times)
    valid = (errors == 0) & np.isfinite(r_teme).all(axis=1)
    if not valid.any():
        raise ValueError(f"SGP4 could not propagate {sat.name} across the visualization window")
    jd, _ = unix_to_jd_fr(times[valid])
    r_ecef = teme_to_ecef(r_teme[valid], jd)
    lon, lat, alt = ecef_to_geodetic(r_ecef)
    return {
        "norad_id": sat.norad_id,
        "name": sat.name,
        "times_ms": [int(round(t * 1000.0)) for t in times[valid]],
        "ecef_km": np.round(r_ecef, 4).tolist(),
        "geodetic": np.column_stack(
            [np.round(lon, 5), np.round(lat, 5), np.round(alt, 4)]
        ).tolist(),
    }
