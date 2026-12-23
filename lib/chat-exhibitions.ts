import "server-only";
import { isoDate, safePublicUrl, type ChatMessage } from "./chat-knowledge";

const PLACES = [
  { name: "서울", edition: "KR", aliases: ["서울", "서울특별시", "Seoul"] },
  { name: "부산", edition: "KR", aliases: ["부산", "부산광역시", "Busan"] },
  { name: "대전", edition: "KR", aliases: ["대전", "대전광역시", "Daejeon"] },
  { name: "광주", edition: "KR", aliases: ["광주", "광주광역시", "Gwangju"] },
  { name: "도쿄", edition: "JP", aliases: ["도쿄", "Tokyo", "東京"] },
  { name: "뉴욕", edition: "AMERICAS", aliases: ["뉴욕", "New York", "New York City"] },
  { name: "런던", edition: "EUROPE", aliases: ["런던", "London"] },
  { name: "파리", edition: "EUROPE", aliases: ["파리", "Paris"] },
  { name: "베를린", edition: "EUROPE", aliases: ["베를린", "Berlin"] },
] as const;
type Place = typeof PLACES[number];

export function exhibitionRequest(messages: ChatMessage[]): Place | null {
  const question = messages.at(-1)?.content ?? "";
  if (!/전시/.test(question)) return null;
  const place = PLACES.find(p => question.includes(p.name));
  if (!place) return null;
  // Only a generic city/current-exhibition request qualifies. Artist names, historical
  // dates, prices, multiple cities and other constraints must keep their normal route.
  const rest = question.replace(place.name, "")
    .replace(/추천해주세요|추천해줘|추천해|알려주세요|알려줘|보여주세요|보여줘|찾아주세요|찾아줘|추천|주세요|해줘|전시회|전시|볼\s*만한|어떤|있는|있어|있나요|있나|지금|현재|오늘|요즘|미술|에서|으로|좀|뭐가|뭐|어디|가볼|갈만한/g, "")
    .replace(/[\s?!.,]/g, "");
  return rest ? null : place;
}

const record = (value: unknown): value is Record<string, unknown> =>
  value !== null && typeof value === "object" && !Array.isArray(value);
const text = (value: unknown): value is string => typeof value === "string" && !!value.trim() &&
  value.length <= 300 && !/[\p{Cc}\p{Cf}]|https?:\/\/|www\.|\[S\d+\]/iu.test(value);

export function answerFromExhibitions(value: unknown, place: Place, asof: string) {
  if (!isoDate(asof) || !record(value) || value.date !== asof || value.edition !== place.edition || !record(value.exhibitions) ||
      !record(value.exhibitions.all) || !Array.isArray(value.exhibitions.all.open_now)) return null;
  const seen = new Set<string>();
  const rows: { title: string; venue: string; start: string; end: string; url: string }[] = [];
  for (const row of value.exhibitions.all.open_now) {
    if (!record(row) || !text(row.title) || !text(row.venue) || typeof row.city !== "string" ||
        !place.aliases.some(alias => alias.toLowerCase() === row.city!.toString().trim().toLowerCase()) ||
        row.type !== "exhibition" || row.start_precision !== "day" ||
        !isoDate(row.start) || !isoDate(row.end) || row.start > asof || row.end < asof) continue;
    const url = safePublicUrl(row.url);
    if (!url || seen.has(url)) continue;
    seen.add(url);
    rows.push({ title: row.title.trim(), venue: row.venue.trim(), start: row.start, end: row.end, url });
    if (rows.length === 5) break;
  }
  const sources = rows.map((row, i) => ({ id: `S${i + 1}`, title: row.title, url: row.url }));
  const answer = [
    `${place.name} 전시 · 수록 일정 기준 (${asof})`,
    rows.length ? "수집된 일정에서 기준일에 진행 중인 전시 일부입니다. 인기순 추천이나 전체 전시 목록은 아닙니다."
      : "수록 자료에서 이 도시의 진행 중 전시를 확인하지 못했습니다. 전시가 없다는 뜻은 아닙니다.",
    ...rows.map((row, i) => `${i + 1}. ${row.title}\n   ${row.venue} · ${row.start} ~ ${row.end} [S${i + 1}]`),
    "실시간 운영·휴관·예약 여부는 확인하지 않았습니다. 방문 전에 연결된 공식 안내에서 확인해 주세요.",
  ].join("\n\n");
  return { answer, sources, asof };
}
