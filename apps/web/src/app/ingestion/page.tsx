import type { Metadata } from "next";
import { LiveIngestionClient } from "@/components/LiveIngestionClient";

export const metadata: Metadata = {
  title: "Live Video Ingestion & Pose Pipeline — HearthGuard",
  description: "Real-time Ring webhook intake, Postgres vision job queue, and face-blurred ONNX pose overlays.",
};

export default function IngestionPage() {
  return <LiveIngestionClient />;
}
