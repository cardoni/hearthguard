import type { Metadata } from "next";
import { CareAndAccessClient } from "@/components/CareAndAccessClient";

export const metadata: Metadata = {
  title: "Care Rules, Family Call List & Invites — HearthGuard",
  description:
    "Choose what's worth interrupting you, set up your family call list, and manage private caregiver visit schedules.",
};

export default function CarePage() {
  return <CareAndAccessClient />;
}
