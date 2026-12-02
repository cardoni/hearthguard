import type { Metadata } from "next";
import { TrendsClient } from "@/components/TrendsClient";

export const metadata: Metadata = {
  title: "Changes Over Time",
  description:
    "Multi-week morning routine, overnight activity, movement trends, and printable 8-week Doctor's-Visit Summary.",
};

export default function TrendsPage() {
  return <TrendsClient />;
}
