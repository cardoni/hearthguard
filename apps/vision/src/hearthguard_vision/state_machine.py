"""Per-camera senior-safety monitoring state machine.

Implements:
- States: IDLE -> ACTIVE -> COOLDOWN -> IDLE, ACTIVE <-> WATCH, ACTIVE/WATCH -> DOWN_SUSPECTED -> INCIDENT
- Three fall/down paths solving the 4-8s Ring pre-roll gap:
    1. FALL_EVENT (rapid descent observed -> ~5s confirm -> INCIDENT)
    2. TIER1_OPEN_FLOOR (unambiguous horizontal/axial floor posture, zero furniture overlap -> 14s + 4s confirm)
    3. TIER2_AMBIGUOUS (seated/low/beside-bed floor posture -> 45s + 4s confirm + pre-roll clip flag)
- Track-ID flicker immunity via SpatialFloorClusterTracker
- Upward recovery grace window & NEAR_MISS logging on self-recovery before escalation
- STOOD_BACK_UP update without silently closing an unacknowledged INCIDENT
- Blind-spot disappearance ("conservation of person") when someone vanishes mid-room without exiting
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from hearthguard_core.config import CameraConfig
from hearthguard_core.schemas import (
    CameraState,
    DownTier,
    PowerSource,
    TelemetryEvent,
    TelemetryEventType,
    TrackedPerson,
    ZoneType,
)
from hearthguard_vision.features import PostureFeatures
from hearthguard_vision.geometry import ZoneAssessment
from hearthguard_vision.inference.vlm import NoOpVlmVerifier, SecondOpinionVerifier
from hearthguard_vision.tracker import SpatialFloorCluster, SpatialFloorClusterTracker


class CameraStateMachine:
    """Stateful per-camera safety monitor emitting ADR-005 TelemetryEvents."""

    _DOORWAY_ZONES: frozenset[ZoneType] = frozenset(
        {ZoneType.EXIT_DOORWAY, ZoneType.BATHROOM_DOOR, ZoneType.ENTRY_DOOR}
    )

    def __init__(
        self,
        config: CameraConfig,
        *,
        vlm_verifier: SecondOpinionVerifier | None = None,
    ) -> None:
        self.config = config
        self._t = config.thresholds
        self._vlm: SecondOpinionVerifier = vlm_verifier or NoOpVlmVerifier()

        self.state: CameraState = CameraState.IDLE
        self.state_entered_ms: int = 0
        self.active_down_tier: DownTier = DownTier.NONE
        self.active_incident_id: str | None = None

        self.floor_clusters = SpatialFloorClusterTracker()

        self._prev_zone_by_track: dict[int, ZoneType] = {}
        self._last_seen_person_ms: int | None = None
        self._person_believed_in_room: bool = False
        self._last_exit_was_doorway: bool = False
        self._last_settled_on_furniture: bool = False
        self._blind_spot_emitted: bool = False

        self._suspected_since_ms: int | None = None
        self._suspected_cluster_id: int | None = None
        self._suspected_vlm_checked: bool = False
        self._suspected_frames_b64: list[str] = []
        self._suspected_frame_meta: list[dict[str, object]] = []
        self._last_suspected_capture_ms: int = 0
        self._recovery_upright_since_ms: int | None = None
        self._stood_back_up_emitted: bool = False

        self._watch_poll_interval_sec: float = self._initial_watch_interval_sec()
        self._last_watch_poll_ms: int | None = None

    def _initial_watch_interval_sec(self) -> float:
        if self.config.power_source == PowerSource.BATTERY:
            return self._t.battery_watch_poll_sec
        return self._t.watch_initial_poll_sec

    @property
    def watch_poll_interval_sec(self) -> float:
        return self._watch_poll_interval_sec

    @property
    def person_believed_in_room(self) -> bool:
        return self._person_believed_in_room

    def _emit(
        self,
        *,
        timestamp_ms: int,
        event_type: TelemetryEventType,
        down_tier: DownTier = DownTier.NONE,
        confidence: float = 1.0,
        active_person_count: int = 0,
        track_ids: list[int] | None = None,
        zone_type: ZoneType | None = None,
        details: dict[str, object] | None = None,
        blurred_frame_b64: str | None = None,
        blurred_frames_b64: list[str] | None = None,
    ) -> TelemetryEvent:
        return TelemetryEvent(
            org_id=self.config.org_id,
            home_id=self.config.home_id,
            camera_id=self.config.camera_id,
            room_name=self.config.room_name,
            timestamp_ms=timestamp_ms,
            event_type=event_type,
            camera_state=self.state,
            down_tier=down_tier,
            confidence=confidence,
            active_person_count=active_person_count,
            track_ids=track_ids or [],
            zone_type=zone_type,
            details=details or {},
            blurred_frame_b64=blurred_frame_b64,
            blurred_frames_b64=blurred_frames_b64 or [],
        )

    def _transition(
        self, new_state: CameraState, timestamp_ms: int, reason: str
    ) -> list[TelemetryEvent]:
        if new_state == self.state:
            return []
        old_state = self.state
        self.state = new_state
        self.state_entered_ms = timestamp_ms
        if new_state == CameraState.WATCH:
            self._watch_poll_interval_sec = self._initial_watch_interval_sec()
            self._last_watch_poll_ms = timestamp_ms
        return [
            self._emit(
                timestamp_ms=timestamp_ms,
                event_type=TelemetryEventType.CAMERA_STATE_CHANGED,
                down_tier=self.active_down_tier,
                details={"from": old_state.value, "to": new_state.value, "reason": reason},
            )
        ]

    def on_motion_trigger(self, timestamp_ms: int, sub_type: str = "human") -> list[TelemetryEvent]:
        """Handle a motion/human webhook or history event."""
        if sub_type != "human":
            return []
        if self.state in (CameraState.IDLE, CameraState.COOLDOWN, CameraState.WATCH):
            return self._transition(CameraState.ACTIVE, timestamp_ms, "motion_detected_human")
        return []

    def on_stream_limit_reached(self, timestamp_ms: int) -> list[TelemetryEvent]:
        """Handle Ring RTSPS/WHEP session timeout or concurrency cap."""
        if self.state != CameraState.ACTIVE:
            return []
        if self._person_believed_in_room:
            return self._transition(CameraState.WATCH, timestamp_ms, "stream_limit_person_in_room")
        return self._transition(CameraState.IDLE, timestamp_ms, "stream_limit_room_empty")

    def on_person_seen_elsewhere(self, timestamp_ms: int) -> list[TelemetryEvent]:
        """Called by HomeOccupancyCoordinator when resident is confirmed active in another room."""
        self._person_believed_in_room = False
        self._blind_spot_emitted = False
        if self.state == CameraState.WATCH:
            return self._transition(
                CameraState.IDLE, timestamp_ms, "person_confirmed_in_other_room"
            )
        return []

    def resolve_incident(
        self, timestamp_ms: int, resolution: str = "acknowledged"
    ) -> list[TelemetryEvent]:
        """Explicit human resolution closes an INCIDENT and returns camera to ACTIVE."""
        if self.state != CameraState.INCIDENT:
            return []
        self.active_down_tier = DownTier.NONE
        self.active_incident_id = None
        self._stood_back_up_emitted = False
        self._suspected_since_ms = None
        self._suspected_cluster_id = None
        self._suspected_frames_b64.clear()
        self._suspected_frame_meta.clear()
        self._last_suspected_capture_ms = 0
        return self._transition(CameraState.ACTIVE, timestamp_ms, f"incident_resolved:{resolution}")

    def should_poll_watch(self, now_ms: int) -> bool:
        """Whether WATCH mode is due for its next snapshot / micro-probe."""
        if self.state != CameraState.WATCH:
            return False
        if self._last_watch_poll_ms is None:
            return True
        return (now_ms - self._last_watch_poll_ms) >= round(self._watch_poll_interval_sec * 1000)

    def step(
        self,
        *,
        tracks: Sequence[TrackedPerson],
        features_by_track: Mapping[int, PostureFeatures],
        zones_by_track: Mapping[int, ZoneAssessment],
        timestamp_ms: int,
        blurred_frame_b64: str | None = None,
        blurred_frame_meta: dict[str, object] | None = None,
        pre_event_frames: Sequence[tuple[str, dict[str, object]]] | None = None,
        from_watch_poll: bool = False,
    ) -> list[TelemetryEvent]:
        """Advance state machine by one frame or WATCH snapshot observation."""
        events: list[TelemetryEvent] = []
        self.floor_clusters.prune_expired(timestamp_ms)

        if from_watch_poll and self.state == CameraState.WATCH:
            self._last_watch_poll_ms = timestamp_ms

        active_ids = [t.track_id for t in tracks]
        active_id_set = set(active_ids)

        # Wake from IDLE/COOLDOWN automatically if live frames contain people (replay or warm stream)
        if tracks and self.state in (CameraState.IDLE, CameraState.COOLDOWN):
            events.extend(self._transition(CameraState.ACTIVE, timestamp_ms, "person_present"))

        # 1. Emit zone transitions & detect doorway exits for tracks that left the frame
        for prev_tid in list(self._prev_zone_by_track):
            if prev_tid not in active_id_set:
                last_z = self._prev_zone_by_track.pop(prev_tid)
                if last_z in self._DOORWAY_ZONES:
                    self._last_exit_was_doorway = True
                    events.append(
                        self._emit(
                            timestamp_ms=timestamp_ms,
                            event_type=TelemetryEventType.ZONE_TRANSITION,
                            active_person_count=len(tracks),
                            track_ids=[prev_tid],
                            zone_type=last_z,
                            details={"direction": "exited_frame_via_doorway"},
                        )
                    )

        for track in tracks:
            z = zones_by_track[track.track_id]
            prev_z = self._prev_zone_by_track.get(track.track_id)
            if prev_z != z.primary_zone:
                self._prev_zone_by_track[track.track_id] = z.primary_zone
                events.append(
                    self._emit(
                        timestamp_ms=timestamp_ms,
                        event_type=TelemetryEventType.ZONE_TRANSITION,
                        active_person_count=len(tracks),
                        track_ids=[track.track_id],
                        zone_type=z.primary_zone,
                        details={
                            "direction": "entered_zone",
                            "from_zone": prev_z.value if prev_z else None,
                            "to_zone": z.primary_zone.value,
                            "zone_id": z.matched_zone_id,
                            "in_doorways": [d.value for d in z.in_doorway_zones],
                        },
                    )
                )

        # 2. Evaluate posture & floor clusters for every tracked person
        down_candidates: list[
            tuple[TrackedPerson, PostureFeatures, ZoneAssessment, SpatialFloorCluster, DownTier]
        ] = []
        any_upright = False
        any_on_furniture = False
        any_in_doorway = False

        for track in tracks:
            feat = features_by_track[track.track_id]
            zone = zones_by_track[track.track_id]

            if zone.in_doorway_zones:
                any_in_doorway = True
            if zone.on_elevated_furniture:
                any_on_furniture = True
                self.floor_clusters.clear_for_recovered_track(track.track_id, track.bbox)
                continue

            if feat.is_clearly_upright:
                any_upright = True
                self.floor_clusters.clear_for_recovered_track(track.track_id, track.bbox)
                continue

            # Person is low or horizontal on non-furniture floor
            if feat.is_low_or_seated:
                is_tier1_cand = (
                    feat.is_horizontal_collapsed
                    and zone.furniture_overlap_ratio == 0.0
                    and not feat.is_actively_recovering
                )
                cluster = self.floor_clusters.record_down_observation(
                    track_id=track.track_id,
                    bbox=track.bbox,
                    timestamp_ms=timestamp_ms,
                    is_tier1_candidate=is_tier1_cand,
                    is_actively_recovering=feat.is_actively_recovering,
                )
                if feat.is_rapid_fall_event:
                    tier = DownTier.FALL_EVENT
                elif (
                    is_tier1_cand
                    and cluster.tier1_duration_sec(timestamp_ms) >= self._t.tier1_fast_down_sec
                ):
                    tier = DownTier.TIER1_OPEN_FLOOR
                elif cluster.down_duration_sec(timestamp_ms) >= self._t.tier2_sustained_down_sec:
                    tier = DownTier.TIER2_AMBIGUOUS
                else:
                    tier = DownTier.NONE
                down_candidates.append((track, feat, zone, cluster, tier))

        if tracks:
            self._last_seen_person_ms = timestamp_ms
            self._person_believed_in_room = True
            self._blind_spot_emitted = False
            self._last_exit_was_doorway = any_in_doorway
            self._last_settled_on_furniture = any_on_furniture and not down_candidates

        # 3. Handle WATCH poll results when person is visible & fine vs. exited
        if self.state == CameraState.WATCH and from_watch_poll and not down_candidates:
            if tracks and any_in_doorway:
                self._person_believed_in_room = False
                events.extend(self._transition(CameraState.IDLE, timestamp_ms, "watch_saw_exit"))
            elif tracks:
                # Person visible and fine: exponentially back off polling interval
                max_poll = (
                    self._t.battery_watch_poll_sec
                    if self.config.power_source == PowerSource.BATTERY
                    else self._t.watch_max_poll_sec
                )
                self._watch_poll_interval_sec = min(max_poll, self._watch_poll_interval_sec * 1.5)
            else:
                # Room now empty during WATCH
                if self._last_exit_was_doorway or self._last_settled_on_furniture:
                    self._person_believed_in_room = False
                    events.extend(
                        self._transition(CameraState.IDLE, timestamp_ms, "watch_empty_safe")
                    )

        # 4. Trigger DOWN_SUSPECTED from ACTIVE or WATCH
        triggered = [c for c in down_candidates if c[4] != DownTier.NONE]
        if triggered and self.state in (CameraState.ACTIVE, CameraState.WATCH):
            # Prefer highest urgency: FALL_EVENT > TIER1_OPEN_FLOOR > TIER2_AMBIGUOUS
            priority = {
                DownTier.FALL_EVENT: 3,
                DownTier.TIER1_OPEN_FLOOR: 2,
                DownTier.TIER2_AMBIGUOUS: 1,
            }
            triggered.sort(key=lambda item: priority.get(item[4], 0), reverse=True)
            best_track, best_feat, best_zone, best_cluster, best_tier = triggered[0]

            self.active_down_tier = best_tier
            self._suspected_since_ms = timestamp_ms
            self._suspected_cluster_id = best_cluster.cluster_id
            self._suspected_vlm_checked = False
            self._suspected_frames_b64 = []
            self._suspected_frame_meta = []
            self._last_suspected_capture_ms = timestamp_ms
            if pre_event_frames:
                for pre_b64, pre_meta in list(pre_event_frames)[-4:]:
                    if pre_b64 and pre_b64 != blurred_frame_b64:
                        self._suspected_frames_b64.append(pre_b64)
                        self._suspected_frame_meta.append(dict(pre_meta))
            if blurred_frame_b64:
                trigger_phase = (
                    "descent_detected" if best_tier == DownTier.FALL_EVENT else "on_floor"
                )
                trigger_caption = (
                    f"Rapid descent detected in {self.config.room_name} "
                    f"(torso {round(best_feat.torso_angle_deg)} deg)"
                    if best_tier == DownTier.FALL_EVENT
                    else f"Person low on floor in {self.config.room_name} "
                    f"(torso {round(best_feat.torso_angle_deg)} deg)"
                )
                meta_entry: dict[str, object] = dict(blurred_frame_meta or {})
                meta_entry.update(
                    {
                        "timestamp_ms": timestamp_ms,
                        "phase": trigger_phase,
                        "caption": trigger_caption,
                        "camera_state": CameraState.DOWN_SUSPECTED.value,
                        "down_tier": best_tier.value,
                        "person_count": len(tracks),
                        "torso_angle_deg": round(best_feat.torso_angle_deg, 1),
                        "bbox": {
                            "x1": round(best_track.bbox.x1, 4),
                            "y1": round(best_track.bbox.y1, 4),
                            "x2": round(best_track.bbox.x2, 4),
                            "y2": round(best_track.bbox.y2, 4),
                        },
                    }
                )
                self._suspected_frames_b64.append(blurred_frame_b64)
                self._suspected_frame_meta.append(meta_entry)
            self._recovery_upright_since_ms = None

            events.extend(
                self._transition(CameraState.DOWN_SUSPECTED, timestamp_ms, best_tier.value)
            )
            events.append(
                self._emit(
                    timestamp_ms=timestamp_ms,
                    event_type=TelemetryEventType.FALL_SUSPECTED,
                    down_tier=best_tier,
                    confidence=best_feat.pose_confidence,
                    active_person_count=len(tracks),
                    track_ids=[best_track.track_id],
                    zone_type=best_zone.primary_zone,
                    details={
                        "cluster_id": best_cluster.cluster_id,
                        "down_duration_sec": round(best_cluster.down_duration_sec(timestamp_ms), 2),
                        "torso_angle_deg": round(best_feat.torso_angle_deg, 1),
                        "foreshortening_ratio": round(best_feat.torso_foreshortening_ratio, 3),
                        "descent_vel_norm": round(best_feat.descent_vel_norm_per_sec, 3),
                        "request_preroll_clip": best_tier == DownTier.TIER2_AMBIGUOUS,
                    },
                    blurred_frame_b64=blurred_frame_b64,
                )
            )
            return events

        # 5. Evaluate ongoing DOWN_SUSPECTED -> INCIDENT or NEAR_MISS
        if self.state == CameraState.DOWN_SUSPECTED:
            if (
                blurred_frame_b64
                and len(self._suspected_frames_b64) < 11
                and (timestamp_ms - self._last_suspected_capture_ms) >= 450
            ):
                self._last_suspected_capture_ms = timestamp_ms
                obs_meta: dict[str, object] = dict(blurred_frame_meta or {})
                obs_meta.setdefault("timestamp_ms", timestamp_ms)
                obs_meta["phase"] = "on_floor"
                obs_meta["camera_state"] = CameraState.DOWN_SUSPECTED.value
                obs_meta["down_tier"] = self.active_down_tier.value
                obs_meta["person_count"] = len(tracks)
                if down_candidates:
                    cand_tr, cand_ft = down_candidates[0][0], down_candidates[0][1]
                    obs_meta["torso_angle_deg"] = round(cand_ft.torso_angle_deg, 1)
                    obs_meta["caption"] = (
                        f"Remaining on floor in {self.config.room_name} "
                        f"({round(down_candidates[0][3].down_duration_sec(timestamp_ms), 1)}s)"
                    )
                    obs_meta["bbox"] = {
                        "x1": round(cand_tr.bbox.x1, 4),
                        "y1": round(cand_tr.bbox.y1, 4),
                        "x2": round(cand_tr.bbox.x2, 4),
                        "y2": round(cand_tr.bbox.y2, 4),
                    }
                else:
                    obs_meta.setdefault(
                        "caption", f"Monitoring recovery in {self.config.room_name}"
                    )
                self._suspected_frames_b64.append(blurred_frame_b64)
                self._suspected_frame_meta.append(obs_meta)

            if not down_candidates and (any_upright or any_on_furniture or any_in_doorway):
                if self._recovery_upright_since_ms is None:
                    self._recovery_upright_since_ms = timestamp_ms
                recovered_sec = (timestamp_ms - self._recovery_upright_since_ms) / 1000.0
                if recovered_sec >= self._t.recovered_standing_sec or any_in_doorway:
                    prev_tier = self.active_down_tier
                    self.active_down_tier = DownTier.NONE
                    self._suspected_since_ms = None
                    self._suspected_cluster_id = None
                    self._suspected_frames_b64.clear()
                    self._suspected_frame_meta.clear()
                    events.append(
                        self._emit(
                            timestamp_ms=timestamp_ms,
                            event_type=TelemetryEventType.NEAR_MISS,
                            down_tier=prev_tier,
                            active_person_count=len(tracks),
                            track_ids=active_ids,
                            details={"recovered_after_sec": round(recovered_sec, 2)},
                            blurred_frame_b64=blurred_frame_b64,
                        )
                    )
                    events.extend(
                        self._transition(CameraState.ACTIVE, timestamp_ms, "recovered_near_miss")
                    )
                    return events
            elif down_candidates:
                self._recovery_upright_since_ms = None
                confirm_sec = self._confirm_duration_sec(self.active_down_tier)

                # Grant bounded upward-recovery grace window if person is visibly rising
                actively_rising = any(c[1].is_actively_recovering for c in down_candidates)
                if actively_rising:
                    confirm_sec += self._t.upward_recovery_grace_sec

                suspected_elapsed = (
                    (timestamp_ms - self._suspected_since_ms) / 1000.0
                    if self._suspected_since_ms is not None
                    else 0.0
                )
                if suspected_elapsed >= confirm_sec:
                    # Optional face-blurred VLM second opinion (disabled by default via vlm_enabled=False)
                    vlm_rejected = False
                    vlm_meta: dict[str, object] = {}
                    if not self._suspected_vlm_checked:
                        self._suspected_vlm_checked = True
                        verdict = self._vlm.verify(
                            home_id=self.config.home_id,
                            blurred_jpeg_b64_frames=self._suspected_frames_b64[-5:],
                            room_name=self.config.room_name,
                            down_tier=self.active_down_tier.value,
                        )
                        if verdict is not None:
                            vlm_meta = verdict.model_dump()
                            if (
                                not verdict.is_person_on_floor_not_furniture
                                and verdict.confidence >= 0.75
                            ):
                                vlm_rejected = True

                    if vlm_rejected:
                        self.active_down_tier = DownTier.NONE
                        self._suspected_since_ms = None
                        self._suspected_cluster_id = None
                        self._suspected_frames_b64.clear()
                        self._suspected_frame_meta.clear()
                        events.append(
                            self._emit(
                                timestamp_ms=timestamp_ms,
                                event_type=TelemetryEventType.NEAR_MISS,
                                active_person_count=len(tracks),
                                track_ids=active_ids,
                                details={"vlm_rejected": True, "vlm_verdict": vlm_meta},
                            )
                        )
                        events.extend(
                            self._transition(
                                CameraState.ACTIVE, timestamp_ms, "vlm_rejected_false_alarm"
                            )
                        )
                        return events

                    best_track, best_feat, best_zone, best_cluster, _ = down_candidates[0]
                    down_dur_sec = round(best_cluster.down_duration_sec(timestamp_ms), 2)
                    final_frames = list(self._suspected_frames_b64)
                    final_meta = [dict(m) for m in self._suspected_frame_meta]
                    if blurred_frame_b64:
                        conf_meta: dict[str, object] = dict(blurred_frame_meta or {})
                        conf_meta.update(
                            {
                                "timestamp_ms": timestamp_ms,
                                "phase": "alert_confirmed",
                                "caption": (
                                    f"Alert confirmed in {self.config.room_name}: "
                                    f"person on floor for {down_dur_sec:.1f}s "
                                    f"(torso {round(best_feat.torso_angle_deg)} deg)"
                                ),
                                "camera_state": CameraState.INCIDENT.value,
                                "down_tier": self.active_down_tier.value,
                                "person_count": len(tracks),
                                "torso_angle_deg": round(best_feat.torso_angle_deg, 1),
                                "bbox": {
                                    "x1": round(best_track.bbox.x1, 4),
                                    "y1": round(best_track.bbox.y1, 4),
                                    "x2": round(best_track.bbox.x2, 4),
                                    "y2": round(best_track.bbox.y2, 4),
                                },
                            }
                        )
                        if final_frames and final_frames[-1] == blurred_frame_b64 and final_meta:
                            final_meta[-1] = conf_meta
                        else:
                            final_frames.append(blurred_frame_b64)
                            final_meta.append(conf_meta)

                    if final_meta:
                        first_ts_raw = final_meta[0].get("timestamp_ms")
                        first_ts = (
                            int(first_ts_raw) if isinstance(first_ts_raw, int) else timestamp_ms
                        )
                        for m in final_meta:
                            m_ts_raw = m.get("timestamp_ms")
                            m_ts = int(m_ts_raw) if isinstance(m_ts_raw, int) else timestamp_ms
                            m["offset_sec"] = round(max(0.0, (m_ts - first_ts) / 1000.0), 2)

                    if self.active_down_tier == DownTier.FALL_EVENT:
                        detection_summary = (
                            f"Rapid downward collapse detected in {self.config.room_name} followed by "
                            f"{down_dur_sec:.1f}s motionless on the floor "
                            f"(torso angle {round(best_feat.torso_angle_deg)} deg)."
                        )
                    elif self.active_down_tier == DownTier.TIER1_OPEN_FLOOR:
                        detection_summary = (
                            f"Person detected horizontal on open floor in {self.config.room_name} "
                            f"for {down_dur_sec:.1f}s with no furniture overlap."
                        )
                    else:
                        detection_summary = (
                            f"Person remained low on the floor in {self.config.room_name} "
                            f"for {down_dur_sec:.1f}s without standing up."
                        )

                    events.extend(
                        self._transition(CameraState.INCIDENT, timestamp_ms, "down_confirmed")
                    )
                    incident_event = self._emit(
                        timestamp_ms=timestamp_ms,
                        event_type=TelemetryEventType.INCIDENT_TRIGGERED,
                        down_tier=self.active_down_tier,
                        confidence=best_feat.pose_confidence,
                        active_person_count=len(tracks),
                        track_ids=[best_track.track_id],
                        zone_type=best_zone.primary_zone,
                        details={
                            "cluster_id": best_cluster.cluster_id,
                            "down_duration_sec": down_dur_sec,
                            "torso_angle_deg": round(best_feat.torso_angle_deg, 1),
                            "foreshortening_ratio": round(best_feat.torso_foreshortening_ratio, 3),
                            "request_preroll_clip": self.active_down_tier
                            == DownTier.TIER2_AMBIGUOUS,
                            "vlm_verdict": vlm_meta or None,
                            "detection_summary": detection_summary,
                            "frame_metadata": final_meta,
                        },
                        blurred_frame_b64=blurred_frame_b64
                        or (final_frames[-1] if final_frames else None),
                        blurred_frames_b64=final_frames,
                    )
                    self.active_incident_id = incident_event.event_id
                    events.append(incident_event)
                    return events

        # 6. Already in INCIDENT: emit STOOD_BACK_UP update without closing incident
        if self.state == CameraState.INCIDENT:
            if not down_candidates and any_upright and not self._stood_back_up_emitted:
                if self._recovery_upright_since_ms is None:
                    self._recovery_upright_since_ms = timestamp_ms
                elif (
                    timestamp_ms - self._recovery_upright_since_ms
                ) / 1000.0 >= self._t.recovered_standing_sec:
                    self._stood_back_up_emitted = True
                    rec_meta: dict[str, object] = dict(blurred_frame_meta or {})
                    rec_meta.update(
                        {
                            "timestamp_ms": timestamp_ms,
                            "phase": "stood_back_up",
                            "caption": f"Movement update: person stood back up in {self.config.room_name}",
                            "camera_state": CameraState.INCIDENT.value,
                            "person_count": len(tracks),
                        }
                    )
                    events.append(
                        self._emit(
                            timestamp_ms=timestamp_ms,
                            event_type=TelemetryEventType.STOOD_BACK_UP,
                            down_tier=self.active_down_tier,
                            active_person_count=len(tracks),
                            track_ids=active_ids,
                            details={
                                "incident_id": self.active_incident_id,
                                "incident_remains_open": True,
                                "frame_metadata": rec_meta,
                            },
                            blurred_frame_b64=blurred_frame_b64,
                        )
                    )
            elif down_candidates:
                self._recovery_upright_since_ms = None
            return events

        # 7. Empty-room cooldown & blind-spot disappearance ("conservation of person")
        if not tracks and self._last_seen_person_ms is not None:
            empty_sec = (timestamp_ms - self._last_seen_person_ms) / 1000.0

            if (
                self._t.blind_spot_enabled
                and self._person_believed_in_room
                and not self._last_exit_was_doorway
                and not self._last_settled_on_furniture
                and not self._blind_spot_emitted
                and empty_sec >= self._t.blind_spot_disappearance_sec
            ):
                self._blind_spot_emitted = True
                events.append(
                    self._emit(
                        timestamp_ms=timestamp_ms,
                        event_type=TelemetryEventType.BLIND_SPOT_DISAPPEARANCE,
                        down_tier=DownTier.BLIND_SPOT_DISAPPEARANCE,
                        active_person_count=0,
                        details={
                            "seconds_since_last_seen": round(empty_sec, 1),
                            "reason": "vanished_mid_room_without_doorway_exit",
                        },
                    )
                )

            if self.state == CameraState.ACTIVE and empty_sec >= self._t.active_empty_cooldown_sec:
                if self._last_exit_was_doorway or self._last_settled_on_furniture:
                    self._person_believed_in_room = False
                    events.extend(
                        self._transition(
                            CameraState.COOLDOWN, timestamp_ms, "room_empty_after_exit"
                        )
                    )
                else:
                    # Person didn't exit through a doorway -> enter WATCH rather than going blind
                    events.extend(
                        self._transition(CameraState.WATCH, timestamp_ms, "vanished_mid_room_watch")
                    )
            elif self.state == CameraState.COOLDOWN:
                cooldown_elapsed = (timestamp_ms - self.state_entered_ms) / 1000.0
                if cooldown_elapsed >= self._t.cooldown_to_idle_sec:
                    events.extend(
                        self._transition(CameraState.IDLE, timestamp_ms, "cooldown_expired")
                    )

        return events

    def _confirm_duration_sec(self, tier: DownTier) -> float:
        if tier == DownTier.FALL_EVENT:
            return self._t.fall_event_confirm_sec
        if tier == DownTier.TIER1_OPEN_FLOOR:
            return self._t.tier1_confirm_sec
        return self._t.tier2_confirm_sec
