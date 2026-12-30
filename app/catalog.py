"""CelesTrak active-catalog client with a polite two-hour disk cache and stale fallback.

CelesTrak asks automated clients not to re-download the same data more than once every couple of
hours. The service therefore keeps a disk cache (default TTL 7200 s) and reuses it while fresh.
If a refresh fails, an existing cached catalog is served with ``stale=True`` so the demo remains
usable offline while the UI can tell the user how old the data is.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from .orbital import Satellite, iso_utc, parse_tle_text

ACTIVE_GROUP = "active"
CATALOG_SOURCE = "CelesTrak GP (GROUP=active)"
USER_AGENT = "ConjunctionLab/0.1 (educational satellite conjunction screening)"


class CatalogUnavailableError(RuntimeError):
    """Raised when no live catalog can be loaded and no cache is available."""


@dataclass(slots=True)
class Catalog:
    satellites: list[Satellite]
    source: str
    fetched_at: float
    stale: bool = False

    @property
    def fetched_at_iso(self) -> str:
        return iso_utc(self.fetched_at)

    @property
    def age_hours(self) -> float:
        return max(0.0, (time.time() - self.fetched_at) / 3600.0)

    @property
    def newest_epoch(self) -> float:
        return max(sat.epoch_unix for sat in self.satellites)

    @property
    def oldest_epoch(self) -> float:
        return min(sat.epoch_unix for sat in self.satellites)

    def find(self, norad_id: int) -> Satellite | None:
        for satellite in self.satellites:
            if satellite.norad_id == norad_id:
                return satellite
        return None


class CatalogService:
    def __init__(
        self,
        cache_dir: Path,
        url: str,
        ttl_seconds: int = 7200,
        timeout_seconds: float = 25.0,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.url = url
        self.ttl_seconds = ttl_seconds
        self.timeout_seconds = timeout_seconds
        self._lock = threading.Lock()
        self._memory: Catalog | None = None
        self._tle_path = self.cache_dir / "celestrak_active.tle"
        self._meta_path = self.cache_dir / "celestrak_active.json"

    # Public API -------------------------------------------------------------------------------

    def get(self, force_refresh: bool = False) -> Catalog:
        with self._lock:
            now = time.time()
            if not force_refresh and self._memory is not None and self._memory.stale is False:
                if now - self._memory.fetched_at < self.ttl_seconds:
                    return self._memory

            disk = self._load_from_disk()
            if (
                not force_refresh
                and disk is not None
                and now - disk.fetched_at < self.ttl_seconds
            ):
                self._memory = disk
                return disk

            try:
                fresh = self._fetch_and_store()
            except CatalogUnavailableError:
                if disk is not None:
                    disk.stale = True
                    self._memory = disk
                    return disk
                raise
            self._memory = fresh
            return fresh

    @staticmethod
    def source_label(url: str | None = None) -> str:
        if url is None:
            return CATALOG_SOURCE
        query = parse_qs(urlparse(url).query)
        group = (query.get("GROUP") or query.get("group") or ["active"])[0]
        return f"CelesTrak GP (GROUP={group})"

    # Internals --------------------------------------------------------------------------------

    def _load_from_disk(self) -> Catalog | None:
        if not self._tle_path.exists():
            return None
        try:
            text = self._tle_path.read_text(encoding="utf-8", errors="replace")
            satellites = parse_tle_text(text)
            if len(satellites) < 2:
                return None
            fetched_at: float | None = None
            source = self.source_label(self.url)
            if self._meta_path.exists():
                meta = json.loads(self._meta_path.read_text(encoding="utf-8"))
                fetched_at = float(meta["fetched_at_unix"])
                source = str(meta.get("source") or source)
            if fetched_at is None:
                fetched_at = self._tle_path.stat().st_mtime
            return Catalog(satellites=satellites, source=source, fetched_at=fetched_at)
        except (OSError, ValueError, KeyError, json.JSONDecodeError):
            return None

    def _fetch_and_store(self) -> Catalog:
        request = urllib.request.Request(self.url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(request, timeout=self.timeout_seconds) as response:
                raw = response.read()
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise CatalogUnavailableError(f"Could not reach CelesTrak: {exc}") from exc

        text = raw.decode("utf-8", errors="replace")
        satellites = parse_tle_text(text)
        if len(satellites) < 2:
            raise CatalogUnavailableError(
                "CelesTrak returned no usable TLE sets. Try again later or use the demo replay."
            )

        fetched_at = time.time()
        source = self.source_label(self.url)
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tle_tmp = self._tle_path.with_suffix(".tle.tmp")
            meta_tmp = self._meta_path.with_suffix(".json.tmp")
            tle_tmp.write_text(text, encoding="utf-8")
            meta_tmp.write_text(
                json.dumps(
                    {
                        "source": source,
                        "url": self.url,
                        "fetched_at": iso_utc(fetched_at),
                        "fetched_at_unix": fetched_at,
                        "count": len(satellites),
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            tle_tmp.replace(self._tle_path)
            meta_tmp.replace(self._meta_path)
        except OSError:
            # A read-only filesystem should not prevent screening; the in-memory copy still works.
            pass

        return Catalog(satellites=satellites, source=source, fetched_at=fetched_at, stale=False)
