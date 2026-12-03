"""Perspective-safe 2D zone geometry, ground-plane scale, and wide-angle lens-tilt calibration.

Addresses ceiling-corner Ring mount distortion:
1. Doorway/exit/bathroom/entry zone checks strictly use ankle midpoint (or bbox bottom-center),
   never hips/torso.
2. A per-camera 2D perspective scale plane H_stand(x, y) and radial vertical-tilt field
   theta_vert(x, y) are learned online from upright walking tracks so wide-angle barrel lean
   at frame edges doesn't trigger false falls, and horizontal bodies at floor elevation beside
   a bed/couch are separated from bodies resting elevated *on* furniture.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from hearthguard_core.schemas import (
    BoundingBox,
    Point2D,
    Pose17,
    ZonePolygon,
    ZoneType,
)


def point_in_polygon(point: Point2D, polygon: ZonePolygon) -> bool:
    """Ray-casting point-in-polygon check (inclusive of boundary via small epsilon)."""
    pts = polygon.points
    n = len(pts)
    if n < 3:
        return False

    inside = False
    px, py = point.x, point.y
    j = n - 1
    for i in range(n):
        xi, yi = pts[i].x, pts[i].y
        xj, yj = pts[j].x, pts[j].y
        if ((yi > py) != (yj > py)) and (
            px <= (xj - xi) * (py - yi) / ((yj - yi) + 1e-12) + xi + 1e-9
        ):
            inside = not inside
        j = i
    return inside


def bbox_polygon_overlap_ratio(
    bbox: BoundingBox,
    polygon: ZonePolygon,
    *,
    grid_n: int = 7,
) -> float:
    """Estimate fraction of `bbox` area lying inside `polygon` via deterministic grid sampling."""
    if bbox.width <= 1e-6 or bbox.height <= 1e-6:
        return 0.0
    hits = 0
    total = grid_n * grid_n
    for ix in range(grid_n):
        fx = bbox.x1 + (ix + 0.5) / grid_n * bbox.width
        for iy in range(grid_n):
            fy = bbox.y1 + (iy + 0.5) / grid_n * bbox.height
            if point_in_polygon(Point2D(x=fx, y=fy), polygon):
                hits += 1
    return hits / total


@dataclass
class _WalkSample:
    foot_x: float
    foot_y: float
    standing_height: float
    torso_len: float
    signed_vertical_tilt_deg: float


class GroundPlaneCalibrator:
    """Learns per-camera 2D perspective standing height, floor elevation, and radial vertical tilt.

    Works out-of-the-box with sensible ceiling-corner priors on cold start, then sharpens
    automatically as upright walking observations accumulate.
    """

    def __init__(
        self,
        *,
        default_height_intercept: float = 0.14,
        default_height_y_slope: float = 0.38,
        default_radial_tilt_deg_at_edge: float = 0.0,
        max_samples: int = 250,
    ) -> None:
        self._samples: list[_WalkSample] = []
        self._max_samples = max_samples
        # Linear height plane: H_stand(x, y) = h_c0 + h_cx * x + h_cy * y
        self._h_coeffs: tuple[float, float, float] = (
            default_height_intercept,
            0.0,
            default_height_y_slope,
        )
        # Linear radial vertical tilt: theta_vert(x) = t_c0 + t_cx * (x - 0.5)
        self._tilt_coeffs: tuple[float, float] = (0.0, default_radial_tilt_deg_at_edge * 2.0)
        self._torso_to_height_ratio: float = 0.34
        self._cold_start_height_scale: float = 1.0
        self._calibrated: bool = False

    @property
    def is_calibrated(self) -> bool:
        return self._calibrated

    @property
    def sample_count(self) -> int:
        return len(self._samples)

    def observe_standing(
        self,
        *,
        foot_point: Point2D,
        bbox_height: float,
        torso_len: float | None,
        signed_torso_angle_deg: float,
    ) -> None:
        """Ingest a high-confidence upright walking observation to refine the 2D ground plane."""
        if bbox_height < 0.08 or bbox_height > 0.95:
            return
        if abs(signed_torso_angle_deg) > 35.0:
            return
        est_torso = (
            torso_len if (torso_len is not None and torso_len > 0.02) else bbox_height * 0.34
        )
        self._samples.append(
            _WalkSample(
                foot_x=foot_point.x,
                foot_y=foot_point.y,
                standing_height=bbox_height,
                torso_len=est_torso,
                signed_vertical_tilt_deg=signed_torso_angle_deg,
            )
        )
        if len(self._samples) > self._max_samples:
            self._samples.pop(0)
        if len(self._samples) >= 8:
            self._refit()
        elif len(self._samples) >= 3:
            c0, cx, cy = self._h_coeffs
            ratios = [
                s.standing_height / max(c0 + cx * s.foot_x + cy * s.foot_y, 0.12)
                for s in self._samples
            ]
            self._cold_start_height_scale = float(np.clip(np.median(ratios), 0.55, 2.2))

    def _refit(self) -> None:
        xs = np.array([s.foot_x for s in self._samples], dtype=np.float64)
        ys = np.array([s.foot_y for s in self._samples], dtype=np.float64)
        hs = np.array([s.standing_height for s in self._samples], dtype=np.float64)
        ts = np.array([s.torso_len for s in self._samples], dtype=np.float64)
        angs = np.array([s.signed_vertical_tilt_deg for s in self._samples], dtype=np.float64)

        # Ridge-regularized plane fit for H_stand(x, y) to stay numerically stable with clustered tracks
        design_h = np.column_stack([np.ones_like(xs), xs, ys])
        reg_h = np.diag([1e-4, 0.05, 0.01])
        beta_h = np.linalg.solve(design_h.T @ design_h + reg_h, design_h.T @ hs)
        self._h_coeffs = (float(beta_h[0]), float(beta_h[1]), float(beta_h[2]))

        # Fit radial lens lean vs. horizontal image offset (x - 0.5)
        dx = xs - 0.5
        design_t = np.column_stack([np.ones_like(dx), dx])
        reg_t = np.diag([0.05, 0.02])
        beta_t = np.linalg.solve(design_t.T @ design_t + reg_t, design_t.T @ angs)
        self._tilt_coeffs = (
            float(np.clip(beta_t[0], -15.0, 15.0)),
            float(np.clip(beta_t[1], -65.0, 65.0)),
        )

        ratios = ts / np.maximum(hs, 1e-4)
        self._torso_to_height_ratio = float(np.clip(np.median(ratios), 0.22, 0.48))
        self._cold_start_height_scale = 1.0
        self._calibrated = True

    def expected_standing_height(self, point: Point2D) -> float:
        """Expected normalized standing person height when feet rest at `point`."""
        c0, cx, cy = self._h_coeffs
        pred = c0 + cx * point.x + cy * point.y
        if not self._calibrated:
            pred *= self._cold_start_height_scale
        return float(np.clip(pred, 0.12, 0.92))

    def expected_standing_torso_len(self, point: Point2D) -> float:
        return self.expected_standing_height(point) * self._torso_to_height_ratio

    def local_vertical_tilt_deg(self, point: Point2D) -> float:
        """Expected apparent vertical angle (degrees) of an upright person at `point`."""
        t0, tx = self._tilt_coeffs
        return t0 + tx * (point.x - 0.5)

    def local_floor_y_reference(self, x: float, *, band_half_width: float = 0.14) -> float | None:
        """Median walked floor y near horizontal position `x`, if observed."""
        nearby = [s.foot_y for s in self._samples if abs(s.foot_x - x) <= band_half_width]
        if len(nearby) < 3:
            return None
        return float(np.median(nearby))


@dataclass(frozen=True)
class ZoneAssessment:
    """Perspective-safe semantic zone classification for a person track."""

    primary_zone: ZoneType
    matched_zone_id: str | None
    ground_contact: Point2D
    furniture_overlap_ratio: float
    in_doorway_zones: tuple[ZoneType, ...]
    on_elevated_furniture: bool


class ZoneClassifier:
    """Evaluates perspective-safe zone membership for doorways, furniture, and open floor."""

    _DOORWAY_TYPES: frozenset[ZoneType] = frozenset(
        {ZoneType.EXIT_DOORWAY, ZoneType.BATHROOM_DOOR, ZoneType.ENTRY_DOOR}
    )
    # Resting surfaces only. ``seating`` is omitted on purpose: a person lying
    # across a chair or wheelchair stays open floor so the fall detector still runs.
    _FURNITURE_TYPES: frozenset[ZoneType] = frozenset({ZoneType.BED, ZoneType.COUCH_CHAIR})

    def __init__(
        self,
        zones: Sequence[ZonePolygon],
        calibrator: GroundPlaneCalibrator,
    ) -> None:
        self._zones = list(zones)
        self._calibrator = calibrator

    def classify(
        self,
        bbox: BoundingBox,
        pose: Pose17 | None,
        *,
        is_horizontal: bool = False,
        extra_furniture_zones: Sequence[ZonePolygon] = (),
    ) -> ZoneAssessment:
        """Classify person location using ankles/ground-contact for doorways & elevation-aware furniture."""
        ground_pt = pose.ground_contact_point(bbox) if pose is not None else bbox.bottom_center

        # 1. Doorway/exit/bathroom/entry tests STRICTLY use ground-contact (never hips!).
        doorway_hits: list[ZoneType] = []
        matched_door_id: str | None = None
        for zone in self._zones:
            if zone.zone_type in self._DOORWAY_TYPES and point_in_polygon(ground_pt, zone):
                doorway_hits.append(zone.zone_type)
                if matched_door_id is None:
                    matched_door_id = zone.zone_id

        # 2. Furniture overlap + 2D floor-elevation check (configured zones + auto-detected bed/couch).
        max_furn_overlap = 0.0
        best_furn_zone: ZonePolygon | None = None
        for zone in (*self._zones, *extra_furniture_zones):
            if zone.zone_type not in self._FURNITURE_TYPES:
                continue
            ov = bbox_polygon_overlap_ratio(bbox, zone)
            if ov > max_furn_overlap:
                max_furn_overlap = ov
                best_furn_zone = zone

        on_elevated_furniture = False
        if best_furn_zone is not None:
            furn_bottom_y = max(p.y for p in best_furn_zone.points)
            furn_top_y = min(p.y for p in best_furn_zone.points)
            furn_height = max(furn_bottom_y - furn_top_y, 0.05)
            body_bottom_y = bbox.y2
            local_h = self._calibrator.expected_standing_height(ground_pt)

            # A person lying ON the bed/couch has significant polygon overlap AND their body
            # stays elevated within the furniture surface rather than resting down on the floor
            # below/beside the furniture bottom edge.
            body_below_furniture_edge = body_bottom_y > furn_bottom_y + 0.04 * local_h
            near_floor_beside_furniture = (
                is_horizontal
                and max_furn_overlap < 0.65
                and (
                    body_below_furniture_edge or body_bottom_y >= furn_bottom_y - 0.10 * furn_height
                )
            )
            if is_horizontal:
                if (
                    max_furn_overlap >= 0.45
                    and not near_floor_beside_furniture
                    and point_in_polygon(bbox.center, best_furn_zone)
                ):
                    on_elevated_furniture = True
            elif max_furn_overlap >= 0.45 and point_in_polygon(ground_pt, best_furn_zone):
                # Upright/seated: anchor to ground-contact so standing IN FRONT OF a bed/couch
                # (hips projecting into furniture while feet rest on floor) remains FLOOR.
                on_elevated_furniture = True

        if doorway_hits:
            primary = doorway_hits[0]
            matched_id = matched_door_id
        elif on_elevated_furniture and best_furn_zone is not None:
            primary = best_furn_zone.zone_type
            matched_id = best_furn_zone.zone_id
        else:
            primary = ZoneType.FLOOR
            matched_id = None

        return ZoneAssessment(
            primary_zone=primary,
            matched_zone_id=matched_id,
            ground_contact=ground_pt,
            furniture_overlap_ratio=max_furn_overlap,
            in_doorway_zones=tuple(doorway_hits),
            on_elevated_furniture=on_elevated_furniture,
        )
