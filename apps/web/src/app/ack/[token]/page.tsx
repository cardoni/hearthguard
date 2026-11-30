import { IncidentAckClient } from "@/components/IncidentAckClient";

export default async function AckPage({
  params,
}: {
  params: Promise<{ token: string }>;
}) {
  const { token } = await params;
  return <IncidentAckClient token={token} />;
}
