import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

export function GET() {
  return NextResponse.json(
    { status: "ok", service: "hearthguard-web" },
    {
      status: 200,
      headers: { "Cache-Control": "no-store" },
    }
  );
}
