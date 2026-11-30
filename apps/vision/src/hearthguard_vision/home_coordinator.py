"""Home-level occupancy coordinator across all cameras in a residence.

Maintains:
- HOME_OCCUPIED (solo resident): solo bathroom_door dwell & inactivity timers active
- AWAY: entry_door exit + >=3 min zero interior activity, with safety cap (`away_max_inferred_hours`)
  emitting AWAY_CHECKIN_DUE so inferred AWAY can never silently blind the home forever
- VISIT_ACTIVE: 2+ concurrent tracked people or unclosed entry_door arrival while occupied,
  recording non-biometric CaregiverVisitRecord entries and suppressing solo bathroom false alarms
"""

from __future__ import annotations

from dataclasses import dataclass

from hearthguard_core.config import HomeConfig
from hearthguard_core.schemas import (
    CameraState,
    HomeOccupancyState,
    TelemetryEvent,
    TelemetryEventType,
    ZoneType,
)


@dataclass
class CaregiverVisitRecord:
    """Strictly non-biometric visit log entry (no face recognition, no audio, no scoring)."""

    home_id: str
    arrived_at_ms: int
    departed_at_ms: int | None = None
    peak_concurrent_persons: int = 2

    @property
    def duration_minutes(self) -> float | None:
        if self.departed_at_ms is None:
            return None
        return max(0.0, (self.departed_at_ms - self.arrived_at_ms) / 60_000.0)


class HomeOccupancyCoordinator:
    """Coordinates cross-camera last-known room, AWAY safety bounds, visits, and bathroom dwell."""

    def __init__(self, config: HomeConfig) -> None:
        self.config = config
        self._t = config.thresholds

        self.state: HomeOccupancyState = HomeOccupancyState.HOME_OCCUPIED
        self.state_since_ms: int = 0
        self.last_known_camera_id: str | None = None
        self.last_known_room: str | None = None
        self.last_activity_ms: int | None = None

        self._manual_away_until_ms: int | None = None
        self._pending_entry_exit_ms: int | None = None
        self._away_checkin_emitted: bool = False

        self._bathroom_entered_ms: int | None = None
        self._bathroom_camera_id: str | None = None
        self._bathroom_alert_emitted: bool = False

        self._active_visit: CaregiverVisitRecord | None = None
        self.completed_visits: list[CaregiverVisitRecord] = []

    def set_manual_away(self, *, until_ms: int | None, now_ms: int) -> list[TelemetryEvent]:
        """Family one-tap PWA override ('Resident is with me until ...')."""
        self._manual_away_until_ms = until_ms
        if until_ms is not None and until_ms > now_ms:
            return self._transition(HomeOccupancyState.AWAY, now_ms, "manual_family_override")
        return self._transition(HomeOccupancyState.HOME_OCCUPIED, now_ms, "manual_away_cleared")

    def _emit(
        self,
        *,
        timestamp_ms: int,
        event_type: TelemetryEventType,
        camera_id: str = "home_coordinator",
        room_name: str = "home",
        details: dict[str, object] | None = None,
    ) -> TelemetryEvent:
        return TelemetryEvent(
            org_id=self.config.org_id,
            home_id=self.config.home_id,
            camera_id=camera_id,
            room_name=room_name,
            timestamp_ms=timestamp_ms,
            event_type=event_type,
            camera_state=CameraState.ACTIVE,
            details=details or {},
        )

    def _transition(
        self, new_state: HomeOccupancyState, timestamp_ms: int, reason: str
    ) -> list[TelemetryEvent]:
        if new_state == self.state:
            return []
        old = self.state
        self.state = new_state
        self.state_since_ms = timestamp_ms
        if new_state == HomeOccupancyState.AWAY:
            self._away_checkin_emitted = False
            self._bathroom_entered_ms = None
            self._bathroom_alert_emitted = False
        elif new_state == HomeOccupancyState.VISIT_ACTIVE:
            # Suspend solo bathroom dwell timer while 2+ people are present
            self._bathroom_entered_ms = None
            self._bathroom_alert_emitted = False
            if self._active_visit is None:
                self._active_visit = CaregiverVisitRecord(
                    home_id=self.config.home_id,
                    arrived_at_ms=timestamp_ms,
                )
        elif old == HomeOccupancyState.VISIT_ACTIVE and self._active_visit is not None:
            self._active_visit.departed_at_ms = timestamp_ms
            self.completed_visits.append(self._active_visit)
            self._active_visit = None

        return [
            self._emit(
                timestamp_ms=timestamp_ms,
                event_type=TelemetryEventType.HOME_OCCUPANCY_CHANGED,
                details={"from": old.value, "to": new_state.value, "reason": reason},
            )
        ]

    def ingest_camera_observation(
        self,
        *,
        camera_id: str,
        room_name: str,
        active_person_count: int,
        camera_events: list[TelemetryEvent],
        timestamp_ms: int,
    ) -> list[TelemetryEvent]:
        """Update home occupancy from one camera's frame step and emitted events."""
        out: list[TelemetryEvent] = []

        if active_person_count > 0:
            self.last_known_camera_id = camera_id
            self.last_known_room = room_name
            self.last_activity_ms = timestamp_ms
            self._pending_entry_exit_ms = None

            # Any interior motion cancels inferred AWAY immediately
            if self.state == HomeOccupancyState.AWAY and (
                self._manual_away_until_ms is None or timestamp_ms >= self._manual_away_until_ms
            ):
                out.extend(
                    self._transition(
                        HomeOccupancyState.HOME_OCCUPIED, timestamp_ms, "interior_motion"
                    )
                )

            # If solo person reappears in any room after entering bathroom, clear bathroom dwell timer
            if (
                self.state == HomeOccupancyState.HOME_OCCUPIED
                and self._bathroom_entered_ms is not None
            ) and (
                camera_id != self._bathroom_camera_id
                or not any(
                    e.event_type == TelemetryEventType.ZONE_TRANSITION
                    and e.zone_type == ZoneType.BATHROOM_DOOR
                    for e in camera_events
                )
            ):
                self._bathroom_entered_ms = None
                self._bathroom_alert_emitted = False

            # 2+ concurrent people -> VISIT_ACTIVE (caregiver or guest present)
            if active_person_count >= 2:
                if self.state != HomeOccupancyState.VISIT_ACTIVE:
                    out.extend(
                        self._transition(
                            HomeOccupancyState.VISIT_ACTIVE,
                            timestamp_ms,
                            "multiple_persons_detected",
                        )
                    )
                if self._active_visit is not None:
                    self._active_visit.peak_concurrent_persons = max(
                        self._active_visit.peak_concurrent_persons, active_person_count
                    )

        for ev in camera_events:
            if ev.event_type != TelemetryEventType.ZONE_TRANSITION:
                continue
            direction = ev.details.get("direction")

            if ev.zone_type == ZoneType.ENTRY_DOOR and direction == "exited_frame_via_doorway":
                if self.state == HomeOccupancyState.VISIT_ACTIVE and active_person_count <= 1:
                    out.extend(
                        self._transition(
                            HomeOccupancyState.HOME_OCCUPIED,
                            timestamp_ms,
                            "visitor_departed_entry_door",
                        )
                    )
                elif self.state == HomeOccupancyState.HOME_OCCUPIED:
                    self._pending_entry_exit_ms = timestamp_ms

            elif (
                ev.zone_type == ZoneType.BATHROOM_DOOR
                and direction == "exited_frame_via_doorway"
                and self.state == HomeOccupancyState.HOME_OCCUPIED
            ):
                self._bathroom_entered_ms = timestamp_ms
                self._bathroom_camera_id = camera_id
                self._bathroom_alert_emitted = False

        out.extend(self.tick(timestamp_ms))
        return out

    def tick(self, timestamp_ms: int) -> list[TelemetryEvent]:
        """Evaluate time-based transitions (AWAY confirmation, AWAY safety cap, bathroom dwell)."""
        out: list[TelemetryEvent] = []

        # Expire manual away window
        if (
            self._manual_away_until_ms is not None
            and timestamp_ms >= self._manual_away_until_ms
            and self.state == HomeOccupancyState.AWAY
        ):
            self._manual_away_until_ms = None
            out.extend(
                self._transition(
                    HomeOccupancyState.HOME_OCCUPIED, timestamp_ms, "manual_away_expired"
                )
            )

        # Confirm inferred AWAY after entry_door exit + away_confirm_silence_sec of zero motion
        if (
            self._pending_entry_exit_ms is not None
            and self.state == HomeOccupancyState.HOME_OCCUPIED
        ):
            silence_sec = (timestamp_ms - self._pending_entry_exit_ms) / 1000.0
            if silence_sec >= self._t.away_confirm_silence_sec:
                self._pending_entry_exit_ms = None
                out.extend(
                    self._transition(
                        HomeOccupancyState.AWAY, timestamp_ms, "entry_door_exit_silence"
                    )
                )

        # Safety cap on inferred AWAY: never stay silently blind indefinitely
        if (
            self.state == HomeOccupancyState.AWAY
            and self._manual_away_until_ms is None
            and not self._away_checkin_emitted
        ):
            away_hours = (timestamp_ms - self.state_since_ms) / 3_600_000.0
            if away_hours >= self._t.away_max_inferred_hours:
                self._away_checkin_emitted = True
                out.append(
                    self._emit(
                        timestamp_ms=timestamp_ms,
                        event_type=TelemetryEventType.AWAY_CHECKIN_DUE,
                        details={"inferred_away_hours": round(away_hours, 2)},
                    )
                )

        # Solo bathroom dwell alert (only when HOME_OCCUPIED)
        if (
            self.state == HomeOccupancyState.HOME_OCCUPIED
            and self._bathroom_entered_ms is not None
            and not self._bathroom_alert_emitted
        ):
            dwell_min = (timestamp_ms - self._bathroom_entered_ms) / 60_000.0
            if dwell_min >= self._t.bathroom_max_minutes:
                self._bathroom_alert_emitted = True
                out.append(
                    self._emit(
                        timestamp_ms=timestamp_ms,
                        event_type=TelemetryEventType.BATHROOM_DWELL_ALERT,
                        camera_id=self._bathroom_camera_id or "bathroom_door",
                        room_name="bathroom",
                        details={"dwell_minutes": round(dwell_min, 1)},
                    )
                )

        return out
