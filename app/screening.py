"""Conjunction screening and time-of-closest-approach (TCA) refinement.

The search is intentionally simple to audit:

1. Propagate every candidate pair on a coarse time grid with SGP4.
2. Keep local minima of the separation curve that fall below a safe gate. The gate adds the
   maximum distance two objects can travel relative to each other in half a coarse step, so a
   short close approach cannot slip between grid samples.
3. Refine each candidate around its coarse minimum. For catalog screening a vectorized fine scan
   rejects the vast majority of false positives before a scalar bounded optimization pins down
   the TCA to about a millisecond.

A conjunction is a *screening* result, not a collision probability: public TLEs carry no
covariance information.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np

from .config import (
    COLOCATED_MAX_MISS_KM,
    COLOCATED_REL_SPEED_KM_S,
    FINE_GRID_POINTS,
    V_REL_BOUND_KM_S,
)
from .orbital import (
    Satellite,
    propagate_many_times,
    propagate_scalar,
    unix_to_jd_fr,
)


@dataclass(slots=True)
class Conjunction:
    primary: Satellite
    secondary: Satellite
    tca_s: float
    miss_distance_km: float
    relative_speed_km_s: float


@dataclass(slots=True)
class CatalogScreenResult:
    conjunctions: list[Conjunction]
    excluded_colocated: int
    coarse_step_seconds: float
    catalog_size: int
    prefiltered_objects: int
    candidates_refined: int
    computation_ms: int


def _pair_distance_km(a: Satellite, b: Satellite, time_s: float) -> float:
    state_a = propagate_scalar(a, time_s)
    state_b = propagate_scalar(b, time_s)
    if state_a is None or state_b is None:
        return 1.0e12
    return float(np.linalg.norm(state_a[0] - state_b[0]))


def _golden_minimize(
    function, lower_s: float, upper_s: float, iterations: int = 32
) -> tuple[float, float]:
    """Golden-section minimization on a unimodal interval (robust for sharp conjunctions)."""
    ratio = (math.sqrt(5.0) - 1.0) / 2.0
    a, b = lower_s, upper_s
    c = b - ratio * (b - a)
    d = a + ratio * (b - a)
    fc, fd = function(c), function(d)
    for _ in range(iterations):
        if fc <= fd:
            b, d, fd = d, c, fc
            c = b - ratio * (b - a)
            fc = function(c)
        else:
            a, c, fc = c, d, fd
            d = a + ratio * (b - a)
            fd = function(d)
    return (c, fc) if fc <= fd else (d, fd)


def _refine_tca(
    a: Satellite, b: Satellite, lower_s: float, upper_s: float
) -> tuple[float, float, float] | None:
    """Minimize pair separation on ``[lower_s, upper_s]`` and return (TCA, miss, rel speed).

    Close approaches at LEO speeds are sharp V-shaped minima (a 10-second timing error can mean
    ~100 km of separation), where generic Brent minimization can stop early. A vectorized grid
    scan first brackets the minimum, then golden-section search converges to sub-millisecond TCA.
    """
    if upper_s <= lower_s:
        return None

    # Stage 1: dense vectorized scan (41 points) to bracket the true minimum reliably.
    grid = np.linspace(lower_s, upper_s, 41)
    grid_jd, grid_fr = unix_to_jd_fr(grid)
    err_a, pos_a, _ = a.satrec.sgp4_array(grid_jd, grid_fr)
    err_b, pos_b, _ = b.satrec.sgp4_array(grid_jd, grid_fr)
    separation = np.linalg.norm(np.asarray(pos_a) - np.asarray(pos_b), axis=1)
    separation[(np.asarray(err_a) != 0) | (np.asarray(err_b) != 0)] = np.inf
    best_index = int(np.argmin(separation))
    if not math.isfinite(float(separation[best_index])):
        return None
    left_index = max(0, best_index - 1)
    right_index = min(len(grid) - 1, best_index + 1)
    if right_index == left_index:
        return None

    # Stage 2: golden-section search on the narrowed bracket.
    tca_s, _ = _golden_minimize(
        lambda t: _pair_distance_km(a, b, float(t)),
        float(grid[left_index]),
        float(grid[right_index]),
    )
    state_a = propagate_scalar(a, tca_s)
    state_b = propagate_scalar(b, tca_s)
    if state_a is None or state_b is None:
        return None
    miss_km = float(np.linalg.norm(state_a[0] - state_b[0]))
    rel_speed = float(np.linalg.norm(state_a[1] - state_b[1]))
    return tca_s, miss_km, rel_speed


def _coarse_times(start_s: float, end_s: float, step_s: float) -> tuple[np.ndarray, float]:
    """Evenly spaced grid covering ``[start_s, end_s]`` with spacing no larger than ``step_s``."""
    divisions = max(1, int(math.ceil((end_s - start_s) / step_s)))
    times = np.linspace(start_s, end_s, divisions + 1)
    return times, float(times[1] - times[0])


def _local_minima_mask(distances: np.ndarray) -> np.ndarray:
    """Interior-or-boundary local minima along the last axis; plateaus trigger on their last sample."""
    if distances.ndim == 1:
        left = np.concatenate(([np.inf], distances[:-1]))
        right = np.concatenate((distances[1:], [np.inf]))
    else:
        shape = (distances.shape[0], 1)
        left = np.concatenate((np.full(shape, np.inf), distances[:, :-1]), axis=1)
        right = np.concatenate((distances[:, 1:], np.full(shape, np.inf)), axis=1)
    return (distances <= left) & (distances < right)


def screen_pair(
    a: Satellite,
    b: Satellite,
    start_s: float,
    end_s: float,
    threshold_km: float,
    step_s: float = 10.0,
) -> list[Conjunction]:
    """Find all close approaches between two objects inside ``[start_s, end_s]``."""
    times, step_s = _coarse_times(start_s, end_s, step_s)
    errors, positions, _ = propagate_many_times([a, b], times)
    separation = np.linalg.norm(positions[0] - positions[1], axis=1)
    separation[(errors[0] != 0) | (errors[1] != 0)] = np.inf
    gate_km = threshold_km + 0.5 * V_REL_BOUND_KM_S * step_s
    candidates = np.flatnonzero(_local_minima_mask(separation) & (separation < gate_km))

    found: list[Conjunction] = []
    for index in candidates:
        lower = float(times[max(0, index - 1)])
        upper = float(times[min(len(times) - 1, index + 1)])
        refined = _refine_tca(a, b, lower, upper)
        if refined is None:
            continue
        tca_s, miss_km, rel_speed = refined
        if miss_km > threshold_km:
            continue
        if _is_colocated(miss_km, rel_speed):
            continue
        found.append(Conjunction(a, b, tca_s, miss_km, rel_speed))

    found.sort(key=lambda item: item.tca_s)
    deduped: list[Conjunction] = []
    for item in found:
        if deduped and abs(item.tca_s - deduped[-1].tca_s) < max(step_s, 1.0):
            if item.miss_distance_km < deduped[-1].miss_distance_km:
                deduped[-1] = item
            continue
        deduped.append(item)
    return deduped


def _is_colocated(miss_km: float, rel_speed_km_s: float) -> bool:
    """Docked modules and co-orbiting formations are not actionable conjunctions."""
    return miss_km <= COLOCATED_MAX_MISS_KM and rel_speed_km_s <= COLOCATED_REL_SPEED_KM_S


def choose_coarse_step(window_hours: float) -> float:
    """Coarse grid spacing. Longer horizons use a slightly coarser grid to bound runtime."""
    return 120.0 if window_hours <= 24.0 else 180.0


def screen_against_catalog(
    primary: Satellite,
    catalog: list[Satellite],
    start_s: float,
    end_s: float,
    threshold_km: float,
    step_s: float = 120.0,
) -> CatalogScreenResult:
    """Screen one primary object against every other object in ``catalog``."""
    began = time.perf_counter()
    coarse_times, step_s = _coarse_times(start_s, end_s, step_s)
    gate_km = threshold_km + 0.5 * V_REL_BOUND_KM_S * step_s
    fine_dt = 2.0 * step_s / (FINE_GRID_POINTS - 1)
    fine_gate_km = threshold_km + 0.5 * V_REL_BOUND_KM_S * fine_dt
    fine_offsets = np.linspace(-step_s, step_s, FINE_GRID_POINTS)

    # Altitude-band prefilter. altp/alta come from each TLE's mean elements; the 50 km cushion
    # covers perturbations between epoch and the screening window.
    cushion_km = gate_km + 50.0
    primary_low = primary.perigee_altitude_km - cushion_km
    primary_high = primary.apogee_altitude_km + cushion_km
    candidates: list[Satellite] = []
    for satellite in catalog:
        if satellite.norad_id == primary.norad_id:
            continue
        if satellite.apogee_altitude_km < primary_low or satellite.perigee_altitude_km > primary_high:
            continue
        candidates.append(satellite)

    primary_jd, primary_fr = unix_to_jd_fr(coarse_times)
    primary_error, primary_position, _ = primary.satrec.sgp4_array(primary_jd, primary_fr)
    primary_position = np.asarray(primary_position, dtype=np.float64)
    primary_valid = np.asarray(primary_error) == 0

    # Keep each block's position tensor around 100-150 MB at most.
    block_size = max(64, min(1536, int(750_000 / max(1, len(coarse_times)))))
    conjunctions: list[Conjunction] = []
    excluded_colocated = 0
    refined_count = 0
    fine_primary_cache: dict[int, np.ndarray] = {}

    for block_start in range(0, len(candidates), block_size):
        block = candidates[block_start : block_start + block_size]
        errors, positions, _ = propagate_many_times(block, coarse_times)
        distances = np.linalg.norm(positions - primary_position[None, :, :], axis=2)
        invalid = (errors != 0) | (~primary_valid)[None, :]
        distances[invalid] = np.inf
        mask = _local_minima_mask(distances) & (distances < gate_km)
        rows, columns = np.nonzero(mask)
        if len(rows) == 0:
            continue

        # Boundary candidates are rare; refine them directly. Interior candidates go through a
        # cheap vectorized fine scan that rejects almost everything before scalar optimization.
        direct: list[tuple[Satellite, float, float]] = []
        fine_candidates: list[tuple[Satellite, int, int]] = []
        last_index = len(coarse_times) - 1
        for row, column in zip(rows.tolist(), columns.tolist(), strict=True):
            satellite = block[row]
            if column == 0:
                direct.append((satellite, start_s, float(coarse_times[1])))
            elif column == last_index:
                direct.append((satellite, float(coarse_times[last_index - 1]), end_s))
            else:
                fine_candidates.append((satellite, column, row))

        for satellite, column, _row in fine_candidates:
            center_s = float(coarse_times[column])
            center_primary = fine_primary_cache.get(column)
            if center_primary is None:
                fine_jd, fine_fr = unix_to_jd_fr(center_s + fine_offsets)
                fine_error, fine_positions, _ = primary.satrec.sgp4_array(fine_jd, fine_fr)
                center_primary = np.asarray(fine_positions, dtype=np.float64)
                center_primary[np.asarray(fine_error) != 0] = np.nan
                fine_primary_cache[column] = center_primary
            fine_jd, fine_fr = unix_to_jd_fr(center_s + fine_offsets)
            fine_error, fine_positions, _ = satellite.satrec.sgp4_array(fine_jd, fine_fr)
            fine_distances = np.linalg.norm(
                np.asarray(fine_positions, dtype=np.float64) - center_primary, axis=1
            )
            fine_distances[(np.asarray(fine_error) != 0) | np.isnan(center_primary[:, 0])] = np.inf
            best_index = int(np.argmin(fine_distances))
            if float(fine_distances[best_index]) > fine_gate_km:
                continue
            lower_index = max(0, best_index - 1)
            upper_index = min(FINE_GRID_POINTS - 1, best_index + 1)
            direct.append(
                (
                    satellite,
                    center_s + float(fine_offsets[lower_index]),
                    center_s + float(fine_offsets[upper_index]),
                )
            )

        for satellite, lower_s, upper_s in direct:
            refined_count += 1
            refined = _refine_tca(primary, satellite, lower_s, upper_s)
            if refined is None:
                continue
            tca_s, miss_km, rel_speed = refined
            if miss_km > threshold_km:
                continue
            if _is_colocated(miss_km, rel_speed):
                excluded_colocated += 1
                continue
            conjunctions.append(Conjunction(primary, satellite, tca_s, miss_km, rel_speed))

    # Same secondary can show up in more than one pass; keep the closest approach per pass.
    conjunctions.sort(key=lambda item: (item.secondary.norad_id, item.tca_s))
    deduped: list[Conjunction] = []
    for item in conjunctions:
        duplicate = False
        for kept in deduped:
            if (
                kept.secondary.norad_id == item.secondary.norad_id
                and abs(kept.tca_s - item.tca_s) < step_s
            ):
                duplicate = True
                break
        if not duplicate:
            deduped.append(item)

    return CatalogScreenResult(
        conjunctions=deduped,
        excluded_colocated=excluded_colocated,
        coarse_step_seconds=step_s,
        catalog_size=len(catalog),
        prefiltered_objects=len(candidates),
        candidates_refined=refined_count,
        computation_ms=int(round((time.perf_counter() - began) * 1000)),
    )
