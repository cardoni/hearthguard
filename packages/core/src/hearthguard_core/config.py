"""Per-home and per-camera configuration models (config, not code)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from hearthguard_core.schemas import CameraProvider, PowerSource, ZonePolygon


class DetectionThresholds(BaseModel):
    """Tunable thresholds stored per home/camera in Postgres."""

    # Pose & posture thresholds
    min_person_confidence: float = Field(default=0.35, ge=0.05, le=0.95)
    min_keypoint_confidence: float = Field(default=0.25, ge=0.05, le=0.95)
    torso_horizontal_deg: float = Field(default=52.0, ge=25.0, le=85.0)
    foreshortening_collapsed_ratio: float = Field(default=0.48, ge=0.15, le=0.85)
    compact_height_ratio: float = Field(default=0.48, ge=0.15, le=0.85)
    low_hip_height_ratio: float = Field(default=0.36, ge=0.10, le=0.75)
    bbox_horizontal_aspect_ratio: float = Field(default=1.18, ge=0.8, le=3.0)

    # Rapid descent (FALL_EVENT)
    rapid_descent_vel_per_sec: float = Field(default=0.42, ge=0.1, le=3.0)
    rapid_descent_min_drop_ratio: float = Field(default=0.28, ge=0.1, le=0.9)
    rapid_descent_window_sec: float = Field(default=1.8, ge=0.5, le=4.0)

    # Two-tier DOWN_STATE timers (solving the 4-8s Ring pre-roll gap)
    fall_event_confirm_sec: float = Field(default=5.0, ge=1.0, le=20.0)
    tier1_fast_down_sec: float = Field(default=14.0, ge=5.0, le=35.0)
    tier1_confirm_sec: float = Field(default=4.0, ge=1.0, le=15.0)
    tier2_sustained_down_sec: float = Field(default=45.0, ge=15.0, le=120.0)
    tier2_confirm_sec: float = Field(default=4.0, ge=1.0, le=15.0)

    # Recovery & slow-senior false-alarm protection
    upward_recovery_vel_threshold: float = Field(default=0.06, ge=0.01, le=0.5)
    upward_recovery_grace_sec: float = Field(default=10.0, ge=0.0, le=30.0)
    recovered_standing_sec: float = Field(default=2.0, ge=0.5, le=10.0)

    # Blind-spot conservation of person (vanished mid-room without doorway exit)
    blind_spot_enabled: bool = True
    blind_spot_disappearance_sec: float = Field(default=240.0, ge=30.0, le=1800.0)

    # Per-camera state transitions & WATCH budget
    active_empty_cooldown_sec: float = Field(default=20.0, ge=3.0, le=120.0)
    cooldown_to_idle_sec: float = Field(default=10.0, ge=2.0, le=60.0)
    watch_initial_poll_sec: float = Field(default=30.0, ge=10.0, le=120.0)
    watch_max_poll_sec: float = Field(default=120.0, ge=30.0, le=300.0)
    battery_watch_poll_sec: float = Field(default=180.0, ge=60.0, le=600.0)

    # Static false-positive rejection (TV screens, posters, mirrors)
    static_person_reject_sec: float = Field(default=180.0, ge=30.0, le=600.0)
    static_person_max_jitter: float = Field(default=0.008, ge=0.001, le=0.05)

    # Home-level occupancy & inactivity rules (Phase 3 scheduler — config, not code)
    away_confirm_silence_sec: float = Field(default=180.0, ge=30.0, le=900.0)
    away_max_inferred_hours: float = Field(default=6.0, ge=1.0, le=24.0)
    bathroom_max_minutes: float = Field(default=40.0, ge=5.0, le=180.0)
    morning_deadline_local: str = Field(default="10:00", pattern=r"^\d{2}:\d{2}$")
    morning_window_start_local: str = Field(default="04:00", pattern=r"^\d{2}:\d{2}$")
    waking_start_local: str = Field(default="08:00", pattern=r"^\d{2}:\d{2}$")
    waking_end_local: str = Field(default="21:00", pattern=r"^\d{2}:\d{2}$")
    max_quiet_hours: float = Field(default=5.0, ge=1.0, le=16.0)
    night_window_start_local: str = Field(default="22:00", pattern=r"^\d{2}:\d{2}$")
    night_window_end_local: str = Field(default="06:30", pattern=r"^\d{2}:\d{2}$")
    night_out_of_bed_max_minutes: float = Field(default=25.0, ge=5.0, le=180.0)
    night_restlessness_threshold: int = Field(default=4, ge=2, le=20)
    device_offline_alert_minutes: float = Field(default=10.0, ge=2.0, le=120.0)
    webhook_silence_alert_hours: float = Field(default=24.0, ge=2.0, le=72.0)
    daily_digest_local: str = Field(default="20:00", pattern=r"^\d{2}:\d{2}$")

    # Per-category alert preferences ("Alerts that matter" — family-tunable)
    morning_deadline_enabled: bool = True
    max_quiet_hours_enabled: bool = True
    bathroom_dwell_enabled: bool = True
    night_out_of_bed_enabled: bool = True
    night_door_alert_enabled: bool = True
    night_restlessness_enabled: bool = True
    caregiver_schedule_alerts_enabled: bool = True
    daily_digest_enabled: bool = True

    # Phase 2 passive pose mobility (CPU-only, zero video egress)
    mobility_tracking_enabled: bool = True
    mobility_reference_height_m: float = Field(default=1.65, ge=1.2, le=2.1)

    # Optional VLM second opinion & scene hazards (disabled by default until Partner Agreement verified)
    vlm_enabled: bool = False
    scene_hazards_enabled: bool = False
    vlm_ask_enabled: bool = False
    vlm_monthly_cap_per_home: int = Field(default=30, ge=0, le=500)


class CameraConfig(BaseModel):
    """Per-camera settings, zones, and power/provider capabilities."""

    camera_id: str
    home_id: str
    org_id: str = "family_default"
    room_name: str
    provider: CameraProvider = CameraProvider.RING_PARTNER
    power_source: PowerSource = PowerSource.WIRED
    target_fps: float = Field(default=5.0, ge=1.0, le=15.0)
    max_session_sec: float = Field(default=300.0, ge=30.0, le=3600.0)
    zones: list[ZonePolygon] = Field(default_factory=list)
    thresholds: DetectionThresholds = Field(default_factory=DetectionThresholds)


class HomeConfig(BaseModel):
    """Top-level home configuration."""

    home_id: str
    org_id: str = "family_default"
    display_name: str
    timezone: str = "America/Los_Angeles"
    blur_faces_default: bool = True
    incident_retention_days: int = Field(default=30, ge=1, le=90)
    cameras: list[CameraConfig] = Field(default_factory=list)
    thresholds: DetectionThresholds = Field(default_factory=DetectionThresholds)
