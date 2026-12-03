import { PlatformAdminClient } from "@/components/PlatformAdminClient";

export const metadata = {
  title: "Platform Admin — HearthGuard",
  description:
    "Platform owner reprocessing controls for re-classifying Ring cloud clips and re-summarizing daily activity.",
};

export default function PlatformAdminPage() {
  return <PlatformAdminClient />;
}
