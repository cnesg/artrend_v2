import { createChatHandler } from "../../../lib/gemini";

export const runtime = "nodejs";
export const dynamic = "force-dynamic";

const handleChat = createChatHandler();

export async function POST(request: Request): Promise<Response> {
  return handleChat(request);
}
