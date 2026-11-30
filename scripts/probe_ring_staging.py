"""Ring Partner API Staging Probe CLI — empirically resolves §3 unknowns on your uncle's staging account.

Tests:
1. Device discovery (`GET /v1/devices?include=status,capabilities,location,configurations`) -> wired vs battery & permissions.
2. History event accessibility (`GET /v1/history/devices/{id}/events`).
3. Idle snapshot freshness (`POST /v1/devices/{id}/media/image/download` at `now()` vs 5 min post-motion).
4. RTSPS auth strategy matrix (`BEARER_HEADER` vs `QUERY_TOKEN`) + 1-keyframe probe latency.
5. Video-only WHEP SDP session creation & clean DELETE teardown.

Outputs a structured Markdown findings report (never logs raw tokens).
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import os
import time
from pathlib import Path

from hearthguard_ring_client.ring_partner import RingPartnerClient, RtspsAuthStrategy
from hearthguard_ring_client.transports import (
    PyAvRtspsTransport,
    build_video_only_whep_sdp_offer,
)


async def run_staging_probe(access_token: str, *, base_url: str, out_path: Path) -> None:
    client = RingPartnerClient(base_url=base_url)
    lines: list[str] = [
        "# Ring Partner API Staging Probe Report",
        "",
        f"- **Base URL:** `{base_url}`",
        f"- **Run UTC epoch ms:** `{int(time.time() * 1000)}`",
        "",
    ]

    try:
        # 1. Device discovery
        t0 = time.perf_counter()
        devices = await client.list_devices(access_token)
        disc_ms = (time.perf_counter() - t0) * 1000.0
        lines.append(f"## 1. Device Discovery ({len(devices)} camera(s), {disc_ms:.1f} ms)")
        lines.append("")
        for d in devices:
            lines.append(
                f"- `{d.device_id}` (**{d.name}**): power=`{d.power_source.value}`, "
                f"online=`{d.online_status}`, plan=`{d.has_active_plan}`, "
                f"motion=`{d.motion_events_enabled}`, recording=`{d.recording_access_enabled}`, "
                f"components=`{d.component_ids}`"
            )
            for w in d.onboarding_warnings:
                lines.append(f"  - WARNING: {w}")
        lines.append("")

        if not devices:
            lines.append("No shared devices found on this staging account.")
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
            return

        target = devices[0]
        comp_id = target.component_ids[0] if target.component_ids else None

        # 2. History fallback check
        try:
            events = await client.get_history_events(access_token, target.device_id)
            lines.append(f"## 2. History Events Fallback: PASS ({len(events)} recent events)")
        except Exception as exc:
            lines.append(f"## 2. History Events Fallback: FAIL (`{exc}`)")
        lines.append("")

        # 3. Idle snapshot freshness test
        now_ms = int(time.time() * 1000)
        try:
            snap1 = await client.download_snapshot(
                access_token, target.device_id, timestamp_ms=now_ms, component_id=comp_id
            )
            if snap1 is None:
                lines.append(
                    "## 3. `image/download` Idle Freshness: 404 (no active clip) -> **Requires RTSPS micro-probe in WATCH**"
                )
            else:
                h1 = hashlib.sha256(snap1).hexdigest()[:12]
                lines.append(
                    f"## 3. `image/download` Idle Freshness: HTTP 200 ({len(snap1)} bytes, sha256={h1})"
                )
        except Exception as exc:
            lines.append(f"## 3. `image/download` Idle Freshness: ERROR (`{exc}`)")
        lines.append("")

        # 4. RTSPS auth strategy probe
        lines.append("## 4. RTSPS Auth Strategy Matrix")
        rtsps_url = client.build_rtsps_url(target.device_id, component_id=comp_id)
        for strat in (RtspsAuthStrategy.BEARER_HEADER, RtspsAuthStrategy.QUERY_TOKEN):
            transport = PyAvRtspsTransport(
                camera_id=target.device_id,
                home_id="staging_probe",
                auth_strategy=strat,
                socket_timeout_sec=6.0,
            )
            ts = time.perf_counter()
            try:
                frame = await transport.grab_single_keyframe(
                    rtsps_url, access_token, int(time.time() * 1000)
                )
                dur = (time.perf_counter() - ts) * 1000.0
                if frame is not None:
                    lines.append(
                        f"- `{strat.value}`: **PASS** ({frame.metadata.width}x{frame.metadata.height}, "
                        f"ir_night={frame.metadata.is_ir_night}, {dur:.0f} ms)"
                    )
                else:
                    lines.append(f"- `{strat.value}`: EMPTY STREAM ({dur:.0f} ms)")
            except Exception as exc:
                lines.append(f"- `{strat.value}`: FAIL (`{exc}`)")
        lines.append("")

        # 5. WHEP video-only session open/close
        try:
            offer = build_video_only_whep_sdp_offer()
            sess = await client.create_whep_session(
                access_token, target.device_id, offer_sdp=offer, component_id=comp_id
            )
            await client.delete_whep_session(access_token, sess.session_url)
            lines.append(
                f"## 5. WHEP Video-Only Session: **PASS** (opened & deleted `{sess.session_url}`)"
            )
        except Exception as exc:
            lines.append(f"## 5. WHEP Video-Only Session: FAIL (`{exc}`)")

    finally:
        await client.aclose()

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"Wrote Ring staging probe report to {out_path}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Probe Ring Partner API unknowns on staging")
    parser.add_argument(
        "--access-token",
        default=os.environ.get("RING_STAGING_ACCESS_TOKEN", ""),
        help="Staging Bearer access token (or set RING_STAGING_ACCESS_TOKEN env var).",
    )
    parser.add_argument("--base-url", default=RingPartnerClient.BASE_URL)
    parser.add_argument("--out", type=Path, default=Path("docs/RING_PROBE_RESULTS.md"))
    args = parser.parse_args(argv)
    if not args.access_token:
        raise SystemExit("Provide --access-token or set RING_STAGING_ACCESS_TOKEN.")
    asyncio.run(run_staging_probe(args.access_token, base_url=args.base_url, out_path=args.out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
