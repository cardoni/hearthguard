"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import {
  type LiveCameraFrame,
  closeCameraWhepStream,
  ingestLiveCameraFrame,
  startCameraWhepStream,
} from "@/lib/api";

interface WhepLiveStreamPanelProps {
  homeId: string;
  cameraId: string;
  cameraName: string;
  accessToken: string;
  onFrameIngested?: (frame: LiveCameraFrame) => void;
  onClose?: () => void;
}

function waitForIceGathering(pc: RTCPeerConnection, timeoutMs: number): Promise<void> {
  if (pc.iceGatheringState === "complete") {
    return Promise.resolve();
  }
  return new Promise((resolve) => {
    const timer = window.setTimeout(() => {
      pc.removeEventListener("icegatheringstatechange", check);
      resolve();
    }, timeoutMs);
    function check() {
      if (pc.iceGatheringState === "complete") {
        window.clearTimeout(timer);
        pc.removeEventListener("icegatheringstatechange", check);
        resolve();
      }
    }
    pc.addEventListener("icegatheringstatechange", check);
  });
}

export function WhepLiveStreamPanel({
  homeId,
  cameraId,
  cameraName,
  accessToken,
  onFrameIngested,
  onClose,
}: WhepLiveStreamPanelProps) {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const pcRef = useRef<RTCPeerConnection | null>(null);
  const sessionUrlRef = useRef<string | null>(null);
  const autoCapturedRef = useRef<boolean>(false);

  const [streamState, setStreamState] = useState<
    "idle" | "connecting" | "live" | "disconnected" | "error"
  >("idle");
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [capturing, setCapturing] = useState(false);
  const [autoPose, setAutoPose] = useState(true);
  const [lastCaptureNote, setLastCaptureNote] = useState<string | null>(null);

  const stopStream = useCallback(async () => {
    const pc = pcRef.current;
    const sessionUrl = sessionUrlRef.current;
    pcRef.current = null;
    sessionUrlRef.current = null;
    if (pc) {
      try {
        for (const receiver of pc.getReceivers()) {
          receiver.track?.stop();
        }
        pc.close();
      } catch {
        // ignore close errors
      }
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    if (sessionUrl) {
      await closeCameraWhepStream(homeId, cameraId, sessionUrl, accessToken);
    }
    setStreamState("idle");
  }, [homeId, cameraId, accessToken]);

  const captureAndIngestFrame = useCallback(async () => {
    const video = videoRef.current;
    if (!video || video.videoWidth <= 0 || video.videoHeight <= 0 || capturing) {
      return;
    }
    setCapturing(true);
    try {
      const targetW = Math.min(960, video.videoWidth);
      const scale = targetW / video.videoWidth;
      const targetH = Math.max(1, Math.round(video.videoHeight * scale));
      const canvas = document.createElement("canvas");
      canvas.width = targetW;
      canvas.height = targetH;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.drawImage(video, 0, 0, targetW, targetH);
      const dataUrl = canvas.toDataURL("image/jpeg", 0.82);
      const lf = await ingestLiveCameraFrame(homeId, cameraId, dataUrl, accessToken);
      setLastCaptureNote(
        `Pose check: ${lf.person_count} person(s), ${lf.inference_ms.toFixed(1)} ms (faces blurred)`
      );
      onFrameIngested?.(lf);
    } catch (err: unknown) {
      setErrorMsg(err instanceof Error ? err.message : "Frame pose check failed.");
    } finally {
      setCapturing(false);
    }
  }, [homeId, cameraId, accessToken, capturing, onFrameIngested]);

  const startStream = useCallback(async () => {
    await stopStream();
    setErrorMsg(null);
    setLastCaptureNote(null);
    autoCapturedRef.current = false;
    setStreamState("connecting");

    const pc = new RTCPeerConnection({
      iceServers: [{ urls: "stun:stun.l.google.com:19302" }],
    });
    pcRef.current = pc;

    // Strictly video-only transceiver (CA Penal Code §632: zero audio tracks requested)
    pc.addTransceiver("video", { direction: "recvonly" });

    const remoteStream = new MediaStream();
    if (videoRef.current) {
      videoRef.current.srcObject = remoteStream;
    }
    pc.ontrack = (ev) => {
      if (ev.track.kind === "video") {
        remoteStream.addTrack(ev.track);
      } else {
        ev.track.stop();
      }
    };

    pc.onconnectionstatechange = () => {
      const st = pc.connectionState;
      if (st === "connected") {
        setStreamState("live");
      } else if (st === "failed" || st === "disconnected") {
        setStreamState("disconnected");
      }
    };

    try {
      const offer = await pc.createOffer();
      await pc.setLocalDescription(offer);
      await waitForIceGathering(pc, 4000);
      const offerSdp = pc.localDescription?.sdp ?? offer.sdp ?? "";
      const resp = await startCameraWhepStream(homeId, cameraId, offerSdp, accessToken);
      sessionUrlRef.current = resp.session_url;
      await pc.setRemoteDescription({ type: "answer", sdp: resp.answer_sdp });
    } catch (err: unknown) {
      await stopStream();
      setStreamState("error");
      setErrorMsg(err instanceof Error ? err.message : "Could not connect to Ring camera WHEP stream.");
    }
  }, [homeId, cameraId, accessToken, stopStream]);

  useEffect(() => {
    void startStream();
    return () => {
      void stopStream();
    };
  }, [startStream, stopStream]);

  useEffect(() => {
    if (streamState !== "live" || !autoPose) return;
    const id = window.setInterval(() => {
      void captureAndIngestFrame();
    }, 2800);
    return () => window.clearInterval(id);
  }, [streamState, autoPose, captureAndIngestFrame]);

  return (
    <div
      className="card-elevated"
      style={{ border: "1.5px solid var(--brand-terracotta-border)", marginBottom: "1.1rem" }}
    >
      <div className="card-header-row">
        <div>
          <h3 style={{ margin: 0 }}>Live Video-Only Stream: {cameraName}</h3>
          <div className="small-dim">
            WebRTC WHEP (HTTPS 443) &bull; Strictly video-only (zero audio) &bull; Status:{" "}
            <strong>{streamState.toUpperCase()}</strong>
            {lastCaptureNote ? ` • ${lastCaptureNote}` : ""}
          </div>
        </div>
        <div className="inline-actions">
          <button
            type="button"
            className={`btn btn-sm btn-pill ${autoPose ? "btn-ok" : "btn-secondary"}`}
            onClick={() => setAutoPose((v) => !v)}
          >
            {autoPose ? "Live Pose Sampling: ON" : "Live Pose Sampling: OFF"}
          </button>
          <button
            type="button"
            className="btn btn-primary btn-sm btn-pill"
            onClick={() => void captureAndIngestFrame()}
            disabled={streamState !== "live" || capturing}
          >
            {capturing ? "Analyzing..." : "Capture & Run Pose Check"}
          </button>
          {streamState !== "live" && streamState !== "connecting" && (
            <button
              type="button"
              className="btn btn-secondary btn-sm btn-pill"
              onClick={() => void startStream()}
            >
              Reconnect
            </button>
          )}
          <button
            type="button"
            className="btn btn-secondary btn-sm btn-pill"
            onClick={() => {
              void stopStream();
              onClose?.();
            }}
          >
            Stop Stream
          </button>
        </div>
      </div>

      {errorMsg && (
        <div className="banner banner-danger" role="alert" style={{ marginTop: "0.5rem" }}>
          {errorMsg}
        </div>
      )}

      <div
        style={{
          marginTop: "0.75rem",
          background: "var(--media-bg)",
          borderRadius: "12px",
          overflow: "hidden",
        }}
      >
        <video
          ref={videoRef}
          muted
          playsInline
          autoPlay
          onLoadedData={() => {
            if (!autoCapturedRef.current) {
              autoCapturedRef.current = true;
              window.setTimeout(() => {
                void captureAndIngestFrame();
              }, 350);
            }
          }}
          style={{ width: "100%", maxHeight: "420px", display: "block", objectFit: "contain" }}
        />
      </div>
    </div>
  );
}
