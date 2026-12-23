import fs from "node:fs";
import path from "node:path";

// The search box's data, written by the Python export next to the pages. Built once as a static file.
export const dynamic = "force-static";

export function GET() {
  const file = path.join(process.cwd(), "data", "search_index.json");
  const body = fs.existsSync(file) ? fs.readFileSync(file, "utf-8") : '{"docs":[],"lots":[],"aliases":{}}';
  return new Response(body, { headers: { "content-type": "application/json; charset=utf-8", "cache-control": "public, max-age=3600" } });
}
