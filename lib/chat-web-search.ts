import "server-only";
import { isoDate, safePublicUrl } from "./chat-knowledge";

const MAX_BYTES = 256 * 1024;
const TIMEOUT_MS = 4000;
const MONTHS = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"];
const ENTITIES: Record<string, string> = {
  amp: "&", lt: "<", gt: ">", quot: '"', apos: "'", nbsp: " ",
  lsquo: "‘", rsquo: "’", ldquo: "“", rdquo: "”", ndash: "–", mdash: "—",
  middot: "·", hellip: "…", copy: "©", reg: "®", bull: "•",
};

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function newsTitle(value: unknown): string | null {
  if (typeof value !== "string") return null;
  const title = value.replace(/<\/?b\s*>/gi, "").replace(/&(#(?:x[0-9a-f]+|\d+)|[a-z][a-z0-9]+);/gi, (entity, name: string) => {
    const key = name.toLowerCase();
    if (!key.startsWith("#")) return Object.hasOwn(ENTITIES, key) ? ENTITIES[key] : entity;
    const hex = key.startsWith("#x");
    const code = Number.parseInt(key.slice(hex ? 2 : 1), hex ? 16 : 10);
    return code > 0 && code <= 0x10ffff && !(code >= 0xd800 && code <= 0xdfff) ? String.fromCodePoint(code) : "\u0000";
  }).trim();
  return title && !/[\p{Cc}\p{Cf}\p{Cs}<>]/u.test(title) ? title : null;
}

function newsDate(value: unknown, tomorrow: string): string | null {
  if (typeof value !== "string" || value.length > 100) return null;
  const input = value.trim();
  const iso = input.match(/^(\d{4}-\d{2}-\d{2})(?:T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,9})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d))?$/);
  const rfc = input.match(/^(?:(?:Mon|Tue|Wed|Thu|Fri|Sat|Sun),\s+)?(\d{1,2})\s+(Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)\s+(\d{4})\s+(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?\s+(?:GMT|UTC|UT|[+-](?:[01]\d|2[0-3])[0-5]\d)$/i);
  const calendar = iso?.[1] ?? (rfc ? `${rfc[3]}-${String(MONTHS.indexOf(rfc[2].toLowerCase()) + 1).padStart(2, "0")}-${rfc[1].padStart(2, "0")}` : null);
  if (!calendar || !isoDate(calendar)) return null;
  const timestamp = Date.parse(input);
  if (!Number.isFinite(timestamp)) return null;
  const date = new Date(timestamp).toISOString().slice(0, 10);
  return date <= tomorrow ? date : null;
}

async function readBody(body: ReadableStream<Uint8Array>, signal: AbortSignal): Promise<string> {
  const reader = body.getReader();
  const cancel = () => { void reader.cancel().catch(() => {}); };
  signal.addEventListener("abort", cancel, { once: true });
  const decoder = new TextDecoder("utf-8", { fatal: true });
  let bytes = 0;
  let text = "";
  try {
    while (true) {
      signal.throwIfAborted();
      const { done, value } = await reader.read();
      signal.throwIfAborted();
      if (done) break;
      bytes += value.byteLength;
      if (bytes > MAX_BYTES) throw new Error("News response exceeds its limit");
      text += decoder.decode(value, { stream: true });
    }
    return text + decoder.decode();
  } catch (error) {
    cancel();
    throw error;
  } finally {
    signal.removeEventListener("abort", cancel);
    reader.releaseLock();
  }
}

// The approved Naver API supplies public headline/date/link metadata only.
// Descriptions are discarded; article links and redirects are never fetched.
export async function searchPublicNews(
  query: string, signal: AbortSignal, fetcher: typeof globalThis.fetch = globalThis.fetch,
  credentials?: { clientId?: string; clientSecret?: string },
): Promise<Array<{ title: string; type: string; date: string; url: string }>> {
  signal.throwIfAborted();
  const config = credentials ?? { clientId: process.env.NAVER_CLIENT_ID, clientSecret: process.env.NAVER_CLIENT_SECRET };
  const clientId = config.clientId?.trim() ?? "";
  const clientSecret = config.clientSecret?.trim() ?? "";
  if (!clientId || !clientSecret || clientId.length > 1024 || clientSecret.length > 1024 ||
    /[^\x21-\x7e]/.test(clientId + clientSecret)) return [];
  const hasCredential = (value: string) => {
    if (value.includes(clientId) || value.includes(clientSecret)) return true;
    const decoded = value.replace(/%([0-9a-f]{2})/gi, (_, hex: string) => String.fromCharCode(Number.parseInt(hex, 16)));
    return decoded.includes(clientId) || decoded.includes(clientSecret);
  };
  const boundedQuery = query.replace(/[\p{Cc}\p{Cf}]/gu, " ").trim().slice(0, 250).trim();
  if (!boundedQuery || hasCredential(boundedQuery)) return [];
  const endpoint = new URL("https://openapi.naver.com/v1/search/news.json");
  endpoint.search = new URLSearchParams({ query: boundedQuery, display: "6", sort: "date" }).toString();
  const controller = new AbortController();
  const deadline = performance.now() + TIMEOUT_MS;
  const checkDeadline = () => {
    if (performance.now() >= deadline) controller.abort();
    controller.signal.throwIfAborted();
  };
  const cancelRequest = () => controller.abort(signal.reason);
  let onAbort: () => void;
  const aborted = new Promise<never>((_, reject) => {
    onAbort = () => reject(controller.signal.reason);
    controller.signal.addEventListener("abort", onAbort, { once: true });
  });
  signal.addEventListener("abort", cancelRequest, { once: true });
  const timer = setTimeout(() => controller.abort(), TIMEOUT_MS);
  const work = async () => {
    checkDeadline();
    const response = await fetcher(endpoint.href, {
      method: "GET", redirect: "error", credentials: "omit", cache: "no-store",
      headers: { Accept: "application/json", "X-Naver-Client-Id": clientId, "X-Naver-Client-Secret": clientSecret },
      signal: controller.signal,
    });
    if (controller.signal.aborted || response.redirected || !response.ok || !response.body ||
      Number(response.headers.get("content-length")) > MAX_BYTES) {
      void response.body?.cancel().catch(() => {});
      checkDeadline();
      return [];
    }
    const text = await readBody(response.body, controller.signal);
    checkDeadline();
    const parsed: unknown = JSON.parse(text);
    checkDeadline();
    if (!record(parsed) || !Array.isArray(parsed.items)) return [];
    const tomorrow = new Date(Date.now() + 86400000).toISOString().slice(0, 10);
    const seen = new Set<string>();
    const entries: Array<{ title: string; type: string; date: string; url: string }> = [];
    for (const item of parsed.items) {
      if (!record(item)) continue;
      const title = newsTitle(item.title);
      const url = safePublicUrl(item.originallink || item.link);
      const date = newsDate(item.pubDate, tomorrow);
      if (!title || !url || !date || seen.has(url) || hasCredential(title) || hasCredential(url) ||
        (typeof item.title === "string" && hasCredential(item.title))) continue;
      seen.add(url);
      entries.push({ title: title.slice(0, 300).replace(/[\uD800-\uDBFF]$/, "").trim(), type: "웹 뉴스 제목", date, url });
      if (entries.length === 6) break;
    }
    checkDeadline();
    return entries;
  };
  try {
    return await Promise.race([work(), aborted]);
  } catch {
    signal.throwIfAborted();
    return [];
  } finally {
    clearTimeout(timer);
    signal.removeEventListener("abort", cancelRequest);
    controller.signal.removeEventListener("abort", onAbort!);
  }
}
