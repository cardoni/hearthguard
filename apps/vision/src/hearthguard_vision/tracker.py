"""dt-aware ByteTrack tracker, static TV/poster filter, and spatial floor-cluster persistence.

Key production hardening:
1. Constant-velocity prediction scales with actual elapsed `dt_sec` (safe at 5 fps or WATCH gaps).
2. Two-stage ByteTrack association keeps occluded/horizontal low-conf detections attached.
3. SpatialFloorClusterTracker preserves DOWN_STATE elapsed duration even if a track ID flickers
   or resets across frames or WATCH snapshots.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field

from hearthguard_core.schemas import (
    BoundingBox,
    ObjectDetection,
    Point2D,
    Pose17,
    TrackedPerson,
)


def compute_iou(a: BoundingBox, b: BoundingBox) -> float:
    """Intersection over Union of two normalized bounding boxes."""
    ix1 = max(a.x1, b.x1)
    iy1 = max(a.y1, b.y1)
    ix2 = min(a.x2, b.x2)
    iy2 = min(a.y2, b.y2)
    iw = max(0.0, ix2 - ix1)
    ih = max(0.0, iy2 - iy1)
    inter = iw * ih
    if inter <= 0.0:
        return 0.0
    union = a.area + b.area - inter
    return inter / union if union > 1e-9 else 0.0


def _bbox_center_distance(a: BoundingBox, b: BoundingBox) -> float:
    ac = a.center
    bc = b.center
    return math.hypot(ac.x - bc.x, ac.y - bc.y)


@dataclass
class _InternalTrack:
    track_id: int
    bbox: BoundingBox
    confidence: float
    pose: Pose17 | None
    vx: float = 0.0
    vy: float = 0.0
    created_ms: int = 0
    last_seen_ms: int = 0
    hits: int = 1

    def predicted_bbox(self, now_ms: int) -> BoundingBox:
        dt = max(0.0, min(2.0, (now_ms - self.last_seen_ms) / 1000.0))
        dx = self.vx * dt
        dy = self.vy * dt
        w = self.bbox.width
        h = self.bbox.height
        nx1 = min(1.0 - w, max(0.0, self.bbox.x1 + dx))
        ny1 = min(1.0 - h, max(0.0, self.bbox.y1 + dy))
        return BoundingBox(
            x1=nx1,
            y1=ny1,
            x2=min(1.0, nx1 + w),
            y2=min(1.0, ny1 + h),
        )


class DtByteTracker:
    """Timestamp-aware two-stage ByteTrack multi-person tracker (MIT-style clean implementation)."""

    def __init__(
        self,
        *,
        high_conf_thresh: float = 0.50,
        low_conf_thresh: float = 0.20,
        iou_match_thresh: float = 0.20,
        max_center_dist: float = 0.22,
        max_lost_sec: float = 3.5,
    ) -> None:
        self._high_conf = high_conf_thresh
        self._low_conf = low_conf_thresh
        self._iou_thresh = iou_match_thresh
        self._max_center_dist = max_center_dist
        self._max_lost_ms = round(max_lost_sec * 1000)
        self._next_id = 1
        self._tracks: dict[int, _InternalTrack] = {}

    def _match(
        self,
        tracks: Sequence[_InternalTrack],
        detections: Sequence[ObjectDetection],
        now_ms: int,
    ) -> tuple[list[tuple[int, int]], list[int], list[int]]:
        """Greedy optimal matching using IoU + center-distance fallback (for low-fps jumps)."""
        pairs: list[tuple[float, int, int]] = []
        for t_idx, track in enumerate(tracks):
            pred = track.predicted_bbox(now_ms)
            for d_idx, det in enumerate(detections):
                iou = compute_iou(pred, det.bbox)
                dist = _bbox_center_distance(pred, det.bbox)
                if iou >= self._iou_thresh or dist <= self._max_center_dist:
                    # Higher score is better: combine IoU and proximity
                    score = iou + max(0.0, 1.0 - dist / self._max_center_dist) * 0.45
                    pairs.append((score, t_idx, d_idx))

        pairs.sort(key=lambda item: item[0], reverse=True)
        used_tracks: set[int] = set()
        used_dets: set[int] = set()
        matches: list[tuple[int, int]] = []

        for _score, t_idx, d_idx in pairs:
            if t_idx in used_tracks or d_idx in used_dets:
                continue
            used_tracks.add(t_idx)
            used_dets.add(d_idx)
            matches.append((t_idx, d_idx))

        unmatched_t = [i for i in range(len(tracks)) if i not in used_tracks]
        unmatched_d = [i for i in range(len(detections)) if i not in used_dets]
        return matches, unmatched_t, unmatched_d

    def _apply_update(self, track: _InternalTrack, det: ObjectDetection, now_ms: int) -> None:
        dt = max(1e-3, (now_ms - track.last_seen_ms) / 1000.0)
        old_c = track.bbox.center
        new_c = det.bbox.center
        alpha = 0.45
        inst_vx = (new_c.x - old_c.x) / dt
        inst_vy = (new_c.y - old_c.y) / dt
        track.vx = alpha * inst_vx + (1.0 - alpha) * track.vx
        track.vy = alpha * inst_vy + (1.0 - alpha) * track.vy
        track.bbox = det.bbox
        track.confidence = det.confidence
        track.pose = det.pose
        track.last_seen_ms = now_ms
        track.hits += 1

    def update(
        self,
        person_detections: Sequence[ObjectDetection],
        timestamp_ms: int,
    ) -> list[TrackedPerson]:
        """Associate person detections to persistent tracks and expire stale tracks."""
        high_dets = [d for d in person_detections if d.confidence >= self._high_conf]
        low_dets = [
            d for d in person_detections if self._low_conf <= d.confidence < self._high_conf
        ]

        active_tracks = list(self._tracks.values())
        matched_ids: set[int] = set()

        # Stage 1: match high-confidence detections
        m1, rem_t_idx, rem_high_idx = self._match(active_tracks, high_dets, timestamp_ms)
        for t_idx, d_idx in m1:
            tr = active_tracks[t_idx]
            self._apply_update(tr, high_dets[d_idx], timestamp_ms)
            matched_ids.add(tr.track_id)

        # Stage 2: match remaining active tracks to low-confidence detections (occluded/fallen recovery)
        rem_tracks = [active_tracks[i] for i in rem_t_idx]
        m2, _still_unmatched_t, _rem_low = self._match(rem_tracks, low_dets, timestamp_ms)
        for t_idx, d_idx in m2:
            tr = rem_tracks[t_idx]
            self._apply_update(tr, low_dets[d_idx], timestamp_ms)
            matched_ids.add(tr.track_id)

        # Spawn new tracks for unmatched high-confidence detections
        for d_idx in rem_high_idx:
            det = high_dets[d_idx]
            tid = self._next_id
            self._next_id += 1
            self._tracks[tid] = _InternalTrack(
                track_id=tid,
                bbox=det.bbox,
                confidence=det.confidence,
                pose=det.pose,
                created_ms=timestamp_ms,
                last_seen_ms=timestamp_ms,
                hits=1,
            )
            matched_ids.add(tid)

        # Expire lost tracks
        expired = [
            tid
            for tid, tr in self._tracks.items()
            if (timestamp_ms - tr.last_seen_ms) > self._max_lost_ms
        ]
        for tid in expired:
            del self._tracks[tid]

        output: list[TrackedPerson] = []
        for tid in sorted(matched_ids):
            tr = self._tracks[tid]
            output.append(
                TrackedPerson(
                    track_id=tr.track_id,
                    bbox=tr.bbox,
                    confidence=tr.confidence,
                    pose=tr.pose,
                    velocity_x=tr.vx,
                    velocity_y=tr.vy,
                    age_sec=(timestamp_ms - tr.created_ms) / 1000.0,
                    hits=tr.hits,
                )
            )
        return output


@dataclass
class _StaticRegion:
    center: Point2D
    first_seen_ms: int
    last_seen_ms: int
    max_displacement: float = 0.0
    ever_moved_significantly: bool = False


class StaticFalsePositiveFilter:
    """Rejects TV screens, posters, and mannequins without suppressing newly fallen humans.

    A human who walked into frame and fell has `ever_moved_significantly == True` or appears
    outside a `tv` bounding box. A static figure inside a detected `tv` box (or frozen at exact
    pixel coordinates since first appearance for `reject_sec`) is filtered out.
    """

    def __init__(
        self,
        *,
        reject_sec: float = 180.0,
        max_jitter: float = 0.008,
        tv_overlap_thresh: float = 0.55,
    ) -> None:
        self._reject_ms = round(reject_sec * 1000)
        self._max_jitter = max_jitter
        self._tv_overlap_thresh = tv_overlap_thresh
        self._regions: dict[int, _StaticRegion] = {}

    def filter_tracks(
        self,
        tracks: Sequence[TrackedPerson],
        tv_boxes: Sequence[BoundingBox],
        timestamp_ms: int,
    ) -> list[TrackedPerson]:
        kept: list[TrackedPerson] = []
        active_ids = {t.track_id for t in tracks}
        # Clean up long-stale track entries
        for tid in list(self._regions):
            if tid not in active_ids and (timestamp_ms - self._regions[tid].last_seen_ms) > 30_000:
                del self._regions[tid]

        for track in tracks:
            # 1. Immediate rejection if a person detection lies predominantly inside a detected TV
            if any(
                self._contained_fraction(track.bbox, tv) >= self._tv_overlap_thresh
                for tv in tv_boxes
            ):
                continue

            center = track.bbox.center
            reg = self._regions.get(track.track_id)
            if reg is None:
                self._regions[track.track_id] = _StaticRegion(
                    center=center,
                    first_seen_ms=timestamp_ms,
                    last_seen_ms=timestamp_ms,
                )
                kept.append(track)
                continue

            disp = math.hypot(center.x - reg.center.x, center.y - reg.center.y)
            reg.max_displacement = max(reg.max_displacement, disp)
            reg.last_seen_ms = timestamp_ms
            if reg.max_displacement > self._max_jitter * 3.0:
                reg.ever_moved_significantly = True

            elapsed_ms = timestamp_ms - reg.first_seen_ms
            is_frozen_poster = (
                not reg.ever_moved_significantly
                and elapsed_ms >= self._reject_ms
                and reg.max_displacement <= self._max_jitter
            )
            if not is_frozen_poster:
                kept.append(track)

        return kept

    @staticmethod
    def _contained_fraction(inner: BoundingBox, outer: BoundingBox) -> float:
        if inner.area <= 1e-9:
            return 0.0
        ix1 = max(inner.x1, outer.x1)
        iy1 = max(inner.y1, outer.y1)
        ix2 = min(inner.x2, outer.x2)
        iy2 = min(inner.y2, outer.y2)
        inter = max(0.0, ix2 - ix1) * max(0.0, iy2 - iy1)
        return inter / inner.area


@dataclass
class SpatialFloorCluster:
    """Spatial floor-occupancy cluster preserving DOWN_STATE duration across track ID splits."""

    cluster_id: int
    bbox: BoundingBox
    center: Point2D
    down_since_ms: int
    last_seen_ms: int
    tier1_since_ms: int | None = None
    associated_track_ids: set[int] = field(default_factory=set)
    upward_recovery_started_ms: int | None = None

    def down_duration_sec(self, now_ms: int) -> float:
        return max(0.0, (now_ms - self.down_since_ms) / 1000.0)

    def tier1_duration_sec(self, now_ms: int) -> float:
        if self.tier1_since_ms is None:
            return 0.0
        return max(0.0, (now_ms - self.tier1_since_ms) / 1000.0)


class SpatialFloorClusterTracker:
    """Decouples DOWN_STATE timers from ephemeral ByteTrack IDs."""

    def __init__(
        self,
        *,
        spatial_match_radius: float = 0.16,
        min_iou_match: float = 0.15,
        max_gap_sec: float = 75.0,
    ) -> None:
        self._radius = spatial_match_radius
        self._min_iou = min_iou_match
        self._max_gap_ms = round(max_gap_sec * 1000)
        self._next_cluster_id = 1
        self._clusters: dict[int, SpatialFloorCluster] = {}

    @property
    def clusters(self) -> list[SpatialFloorCluster]:
        return list(self._clusters.values())

    def record_down_observation(
        self,
        *,
        track_id: int,
        bbox: BoundingBox,
        timestamp_ms: int,
        is_tier1_candidate: bool,
        is_actively_recovering: bool,
    ) -> SpatialFloorCluster:
        """Match observation to an existing nearby floor cluster or start a new one."""
        center = bbox.center
        best_cluster: SpatialFloorCluster | None = None
        best_score = -1.0

        for cluster in self._clusters.values():
            if (timestamp_ms - cluster.last_seen_ms) > self._max_gap_ms:
                continue
            dist = math.hypot(center.x - cluster.center.x, center.y - cluster.center.y)
            iou = compute_iou(bbox, cluster.bbox)
            if (
                iou >= self._min_iou
                or dist <= self._radius
                or track_id in cluster.associated_track_ids
            ):
                score = iou + max(0.0, 1.0 - dist / max(self._radius, 1e-3))
                if score > best_score:
                    best_score = score
                    best_cluster = cluster

        if best_cluster is None:
            cid = self._next_cluster_id
            self._next_cluster_id += 1
            best_cluster = SpatialFloorCluster(
                cluster_id=cid,
                bbox=bbox,
                center=center,
                down_since_ms=timestamp_ms,
                last_seen_ms=timestamp_ms,
                tier1_since_ms=timestamp_ms if is_tier1_candidate else None,
                associated_track_ids={track_id},
            )
            self._clusters[cid] = best_cluster
        else:
            best_cluster.bbox = bbox
            best_cluster.center = center
            best_cluster.last_seen_ms = timestamp_ms
            best_cluster.associated_track_ids.add(track_id)
            if is_tier1_candidate:
                if best_cluster.tier1_since_ms is None:
                    best_cluster.tier1_since_ms = timestamp_ms
            else:
                best_cluster.tier1_since_ms = None

        if is_actively_recovering:
            if best_cluster.upward_recovery_started_ms is None:
                best_cluster.upward_recovery_started_ms = timestamp_ms
        else:
            best_cluster.upward_recovery_started_ms = None

        return best_cluster

    def clear_for_recovered_track(self, track_id: int, bbox: BoundingBox) -> bool:
        """Remove any spatial cluster associated with a track that stood back up."""
        removed = False
        center = bbox.center
        for cid in list(self._clusters):
            cluster = self._clusters[cid]
            dist = math.hypot(center.x - cluster.center.x, center.y - cluster.center.y)
            if track_id in cluster.associated_track_ids or dist <= self._radius:
                del self._clusters[cid]
                removed = True
        return removed

    def prune_expired(self, now_ms: int) -> None:
        for cid in list(self._clusters):
            if (now_ms - self._clusters[cid].last_seen_ms) > self._max_gap_ms:
                del self._clusters[cid]
