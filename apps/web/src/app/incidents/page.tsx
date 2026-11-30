import type { Metadata } from "next";
import { IncidentsManagerClient } from "@/components/IncidentsManagerClient";

export const metadata: Metadata = {
  title: "Safety Incidents & Response — HearthGuard",
  description: "Inspect face-blurred incident frames and acknowledge safety escalations.",
};

export default function IncidentsPage() {
  return <IncidentsManagerClient />;
}
