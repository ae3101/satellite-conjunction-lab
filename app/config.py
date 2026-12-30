"""Application configuration (environment-overridable, no external settings library needed)."""

from __future__ import annotations

import os
from pathlib import Path

VERSION = "0.1.0"

ROOT_DIR = Path(__file__).resolve().parent.parent
FRONTEND_DIR = ROOT_DIR / "frontend"
DATA_DIR = ROOT_DIR / "data"
DEMO_TLE_PATH = DATA_DIR / "iridium33_cosmos2251.tle"

CACHE_DIR = Path(os.getenv("CONJUNCTION_CACHE_DIR", str(ROOT_DIR / ".cache")))
CELESTRAK_ACTIVE_URL = os.getenv(
    "CELESTRAK_ACTIVE_URL",
    "https://celestrak.org/NORAD/elements/gp.php?GROUP=active&FORMAT=tle",
)
CATALOG_TTL_SECONDS = int(os.getenv("CATALOG_TTL_SECONDS", "7200"))  # CelesTrak asks for >= 2 h
CATALOG_TIMEOUT_SECONDS = float(os.getenv("CATALOG_TIMEOUT_SECONDS", "25"))

# CelesTrak active catalog is cached to disk between requests and also kept in memory.
SCREEN_RESULT_LIMIT = 25
PLAYBACK_HALF_WINDOW_SECONDS = 600.0
EVENT_TTL_SECONDS = 3600
MAX_EVENT_RECORDS = 250
DEMO_EVENT_ID = "demo-iridium33-cosmos2251"

# Screening constants. See app/screening.py for how the coarse gate is derived.
V_REL_BOUND_KM_S = 17.0  # conservative upper bound for relative speed of catalogued Earth orbits
FINE_GRID_POINTS = 81
REFINE_XATOL_SECONDS = 1e-3
COLOCATED_REL_SPEED_KM_S = 0.05
COLOCATED_MAX_MISS_KM = 1.0
