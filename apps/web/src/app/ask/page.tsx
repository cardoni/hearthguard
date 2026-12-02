import type { Metadata } from "next";
import { AskHearthGuardClient } from "@/components/AskHearthGuardClient";

export const metadata: Metadata = {
  title: "Ask HearthGuard",
  description:
    "Ask plain-language questions about today, last night, caregiver visits, and safety alerts.",
};

export default function AskPage() {
  return <AskHearthGuardClient />;
}
