import type { Metadata } from "next";
import { CareAndAccessClient } from "@/components/CareAndAccessClient";

export const metadata: Metadata = {
  title: "Care Schedules, Escalation Contacts & Passkeys — HearthGuard",
  description: "Manage emergency contact ladders, caregiver visit schedules, and scoped family passkeys.",
};

export default function CarePage() {
  return <CareAndAccessClient />;
}
