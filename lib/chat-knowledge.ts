import "server-only";
import { isIP } from "node:net";

export type ChatMessage = { role: "user" | "assistant"; content: string };
export type ChatSource = { id: string; title: string; url: string };
type Fact = { text: string; url: string; checked_at: string };
type Sale = {
  title: string; date: string; house: string; currency: string; amount: number;
  basis: "hammer" | "hammer_plus_premium"; url: string; checked_at: string;
};
export type KnowledgeArtist = { id: string; name: string; aliases: string[]; facts: Fact[]; sales: Sale[] };
export type ChatKnowledge = { version: 1; asof: string; artists: KnowledgeArtist[] };

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function isoDate(value: unknown): value is string {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

function checkedAt(value: unknown): value is string {
  if (isoDate(value)) return true;
  if (typeof value !== "string") return false;
  const match = value.match(/^(\d{4}-\d{2}-\d{2})T([01]\d|2[0-3]):([0-5]\d):([0-5]\d)(?:\.\d{1,9})?(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)$/);
  return !!match && isoDate(match[1]) && Number.isFinite(Date.parse(value));
}

export function safePublicUrl(value: unknown): string | null {
  if (typeof value !== "string" || value.length > 2048 || /[\s\\\u0000-\u001f\u007f]/.test(value)) return null;
  try {
    const url = new URL(value);
    const host = url.hostname.toLowerCase();
    if (url.protocol !== "https:" || url.username || url.password || url.port || host.endsWith(".")) return null;
    if (isIP(host.replace(/^\[|\]$/g, "")) || !host.includes(".")) return null;
    if (!/^(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}$/.test(host)) return null;
    if (/(^|\.)(localhost|local|localdomain|internal|intranet|lan|home|corp|test|invalid|onion|arpa)$/.test(host)) return null;
    for (const key of url.searchParams.keys()) {
      if (/(?:token|secret|password|credential|signature|api[-_]?key|authorization|^auth$)/i.test(key)) return null;
    }
    url.hash = "";
    return url.href;
  } catch {
    return null;
  }
}

function text(value: unknown, maximum: number): value is string {
  return typeof value === "string" && value.trim().length > 0 && value.length <= maximum &&
    !/[\u0000-\u001f\u007f-\u009f\u202a-\u202e\u2066-\u2069]|https?:\/\/|www\.|javascript:|data:|\[S\d+\]/i.test(value);
}

// Project the fixed DTO, never retaining arbitrary root, artist, fact, or sale fields.
// An invalid individual record is unusable evidence, not an invitation to guess it.
export function validateKnowledge(value: unknown): ChatKnowledge | null {
  if (!record(value) || value.version !== 1 || !isoDate(value.asof) || !Array.isArray(value.artists) || value.artists.length > 20000) return null;
  const artists: KnowledgeArtist[] = [];
  const ids = new Set<string>();
  for (const artist of value.artists) {
    if (!record(artist) || !text(artist.id, 120) || !text(artist.name, 160) ||
      !Array.isArray(artist.aliases) || artist.aliases.length > 40 || !artist.aliases.every((alias) => text(alias, 160)) ||
      !Array.isArray(artist.facts) || artist.facts.length > 40 || !Array.isArray(artist.sales) || artist.sales.length > 200) continue;
    if (ids.has(artist.id)) return null;
    ids.add(artist.id);
    const facts: Fact[] = [];
    for (const fact of artist.facts) {
      if (!record(fact) || !text(fact.text, 1000) || !checkedAt(fact.checked_at) || fact.checked_at.slice(0, 10) > value.asof) continue;
      const url = safePublicUrl(fact.url);
      if (url) facts.push({ text: fact.text.trim(), url, checked_at: fact.checked_at });
    }
    const sales: Sale[] = [];
    for (const sale of artist.sales) {
      if (!record(sale) || !text(sale.title, 300) || !text(sale.house, 160) || !isoDate(sale.date) || !checkedAt(sale.checked_at) ||
        sale.checked_at.slice(0, 10) > value.asof || sale.date > sale.checked_at.slice(0, 10) ||
        typeof sale.currency !== "string" || !/^[A-Z]{3}$/.test(sale.currency) || typeof sale.amount !== "number" ||
        !Number.isFinite(sale.amount) || sale.amount <= 0 || sale.amount > Number.MAX_SAFE_INTEGER ||
        (sale.basis !== "hammer" && sale.basis !== "hammer_plus_premium")) continue;
      const url = safePublicUrl(sale.url);
      if (url) sales.push({ title: sale.title.trim(), date: sale.date, house: sale.house.trim(), currency: sale.currency,
        amount: sale.amount, basis: sale.basis, url, checked_at: sale.checked_at });
    }
    artists.push({ id: artist.id, name: artist.name.trim(), aliases: [...new Set(artist.aliases.map((alias) => alias.trim()))], facts, sales });
  }
  return { version: 1, asof: value.asof, artists };
}

const FOLLOWUP_WORDS = new Set((
  "그 그거 그것 그건 그곳 그때 해당 앞서 방금 위 이 이거 이것 이건 거기 그럼 그러면 " +
  "전시 작가 사람 기사 뉴스 소식 자료 정보 날짜 기간 제목 유형 출처 링크 언제 어디 어디서 누구 무엇 뭐 " +
  "열려 열려요 하나요 있나요 알려줘 알려 주세요 줘 보여줘 더 자세히 자세한 설명 대해 대한 관해 와 " +
  "대표작 작품 주요 경매 경매기록 낙찰 기록 결과 시장 보고서 소개 정리 작성 써줘 해줘 부탁해 올해 작년 최근 요즘 " +
  "정리해줘 정리해주세요 정리해 설명해줘 설명해주세요 소개해줘 소개해주세요 알려줄래 알려주세요 보여줄래 보여주세요 작성해줘 작성해주세요 " +
  "이번 지난 달 이달 지난달 저번달 오늘 현재 지금 " +
  "it its that those these them they there this then and what when where who which about more " +
  "details detail date dates source sources link links title titles type types exhibition artist " +
  "tell me the a an one ones is are was were does do did please biography introduction report auction records market works his her he she " +
  "last past month year today current now recent years months days weeks"
).split(" "));
const PARTICLE = /(으로|에서|에게|까지|부터|인가요|인가|이야|이에요|은|는|이|가|을|를|의|에|도|와|과|로|랑|야)$/;

export function isFollowup(query: string): boolean {
  const words = query.normalize("NFKC").toLowerCase().replace(/[?!.,:;"'“”‘’()]/g, " ").trim().split(/\s+/);
  return words.length > 0 && words.every((word) => FOLLOWUP_WORDS.has(word) || FOLLOWUP_WORDS.has(word.replace(PARTICLE, "")) ||
    /^(?:\d{4}(?:-\d{2}){0,2}|\d{1,3}(?:년|개월|달|일|주)?|\d{4}년)$/.test(word));
}

export const normalizedName = (name: string) => name.normalize("NFKC").toLowerCase().replace(/\s+/g, "");
const escapeRegex = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");

function nameMatches(query: string, name: string): boolean {
  const normalized = query.normalize("NFKC").toLowerCase();
  const expression = name.normalize("NFKC").toLowerCase().trim().split(/\s+/).map(escapeRegex).join("\\s*");
  for (const match of normalized.matchAll(new RegExp(expression, "gu"))) {
    const start = match.index!;
    if (start > 0 && /[\p{L}\p{N}]/u.test(normalized[start - 1])) continue;
    const tail = normalized.slice(start + match[0].length);
    if (!tail || !/^[\p{L}\p{N}]/u.test(tail) ||
      /^(?:(?:으로|에서|에게|까지|부터|께서|한테|처럼|보다|하고|이랑|은|는|이|가|을|를|의|에|도|와|과|로|랑|야|요){1,2}|인가요|인가|이야|이에요|입니다|이라는|이란)(?=$|[^\p{L}\p{N}])/u.test(tail)) return true;
  }
  return false;
}

function namesInQuery(knowledge: ChatKnowledge, query: string): KnowledgeArtist[] {
  return knowledge.artists.filter((artist) => [artist.name, ...artist.aliases].some((name) => nameMatches(query, name)));
}

export function resolveArtists(knowledge: ChatKnowledge | null, messages: ChatMessage[]): { artists: KnowledgeArtist[]; queries: string[] } {
  const users = messages.filter((message) => message.role === "user").slice(-3);
  const latest = users[users.length - 1]?.content ?? "";
  if (!knowledge) return { artists: [], queries: [latest] };
  for (let i = users.length - 1; i >= 0; i--) {
    const artists = namesInQuery(knowledge, users[i].content);
    if (artists.length === 1 && /말고|아니고|instead of/i.test(users[i].content)) return { artists: [], queries: [latest] };
    if (artists.length) return { artists, queries: users.slice(i).map((message) => message.content) };
    // A new unmatched name/topic terminates the chain. Assistant text never selects an artist.
    if (!isFollowup(users[i].content)) break;
  }
  return { artists: [], queries: [latest] };
}

const TEMPORAL = /\d{4}|오늘|올해|작년|최근|요즘|이번|지난|이달|저번달|현재|지금|\b(?:today|this|last|past|current|now|recent)\b/i;
export function contextQuery(queries: string[]): string {
  return [...queries].reverse().find((query) => TEMPORAL.test(query)) ?? queries[queries.length - 1];
}

type DateScope = { label: string; constrained: boolean; accepts: (date: string) => boolean };
export function dateScope(query: string, asof: string): DateScope {
  const scope = (label: string, accepts: DateScope["accepts"]): DateScope => ({ label, constrained: true, accepts });
  const value = query.toLowerCase().replace(/(\d{4})년\s*(\d{1,2})월(?:\s*(\d{1,2})일)?/g,
    (_, year, month, day) => `${year}-${month.padStart(2, "0")}${day ? `-${day.padStart(2, "0")}` : ""}`);
  const dates = value.match(/\b\d{4}-\d{2}-\d{2}\b/g) ?? [];
  if (dates.length) {
    if (dates.some((date) => !isoDate(date)) || dates.length > 2) return scope("날짜 조건 확인 필요", () => false);
    if (dates.length === 2) {
      if (/~|–|—|부터|\bto\b|through|until/.test(value)) return scope(`${dates[0]}~${dates[1]}`, (date) => date >= dates[0] && date <= dates[1]);
      return scope(dates.join(" · "), (date) => dates.includes(date));
    }
    if (/이후|부터|since|after/.test(value)) return scope(`${dates[0]} 이후`, (date) => date >= dates[0] && date <= asof);
    if (/이전|까지|before|until/.test(value)) return scope(`${dates[0]} 이전`, (date) => date <= dates[0]);
    return scope(dates[0], (date) => date === dates[0]);
  }
  const months = value.match(/\b\d{4}-\d{2}\b/g) ?? [];
  if (months.length) {
    if (months.some((month) => !isoDate(`${month}-01`)) || months.length > 2) return scope("월 조건 확인 필요", () => false);
    if (months.length === 2) return scope(`${months[0]}~${months[1]}`, (date) => date.slice(0, 7) >= months[0] && date.slice(0, 7) <= months[1]);
    return scope(months[0], (date) => date.startsWith(months[0]));
  }
  if (/이번\s*달|이달|\bthis month\b/.test(value)) {
    const month = asof.slice(0, 7);
    return scope(`${month} (자료 기준일의 달)`, (date) => date.startsWith(month) && date <= asof);
  }
  if (/지난\s*달|저번\s*달|\blast month\b/.test(value)) {
    const previous = new Date(`${asof.slice(0, 7)}-01T00:00:00Z`);
    previous.setUTCMonth(previous.getUTCMonth() - 1);
    const month = previous.toISOString().slice(0, 7);
    return scope(`${month} (자료 기준일의 이전 달)`, (date) => date.startsWith(month));
  }
  const years = [...new Set(value.match(/\b(?:18|19|20|21)\d{2}\b/g) ?? [])];
  if (years.length) {
    if (/\d{1,2}\s*[월일]/.test(value)) return scope("세부 날짜 조건 확인 필요", () => false);
    if (years.length === 2 && /~|–|—|\d\s*-\s*\d|\bto\b|through|부터/.test(value)) {
      return scope(`${years[0]}~${years[1]}년`, (date) => date.slice(0, 4) >= years[0] && date.slice(0, 4) <= years[1]);
    }
    if (years.length === 1 && /이후|부터|since|after/.test(value)) return scope(`${years[0]}년 이후`, (date) => date.slice(0, 4) >= years[0] && date <= asof);
    if (years.length === 1 && /이전|까지|before|until/.test(value)) return scope(`${years[0]}년 이전`, (date) => date.slice(0, 4) <= years[0]);
    return scope(`${years.join("·")}년`, (date) => years.includes(date.slice(0, 4)));
  }
  if (/올해|this year/.test(value)) return scope(`${asof.slice(0, 4)}년 (자료 기준일 기준)`, (date) => date.startsWith(asof.slice(0, 4)) && date <= asof);
  if (/작년|last year/.test(value)) {
    const year = String(Number(asof.slice(0, 4)) - 1);
    return scope(`${year}년 (자료 기준일 기준)`, (date) => date.startsWith(year));
  }
  if (/오늘|현재|지금|today|\bcurrent\b|\bnow\b/.test(value)) return scope(`${asof} (실시간 아님)`, (date) => date === asof);
  const relative = value.match(/(?:최근|지난|last|past)\s*(\d{1,3})\s*(년|개월|달|일|주|years?|months?|days?|weeks?)/);
  if (relative) {
    const count = Number(relative[1]);
    if (count < 1 || count > 100) return scope("기간 조건 확인 필요", () => false);
    const start = new Date(`${asof}T00:00:00Z`);
    if (/년|year/.test(relative[2])) start.setUTCFullYear(start.getUTCFullYear() - count);
    else if (/개월|달|month/.test(relative[2])) start.setUTCMonth(start.getUTCMonth() - count);
    else start.setUTCDate(start.getUTCDate() - count * (/주|week/.test(relative[2]) ? 7 : 1));
    const since = start.toISOString().slice(0, 10);
    return scope(`${since}~${asof} (자료 기준일 기준)`, (date) => date >= since && date <= asof);
  }
  if (/최근|요즘|recent|지난\s*한\s*달/.test(value)) {
    const since = new Date(Date.parse(`${asof}T00:00:00Z`) - 30 * 864e5).toISOString().slice(0, 10);
    return scope(`${since}~${asof} (자료 기준일 전 30일)`, (date) => date >= since && date <= asof);
  }
  if (/이번|지난|\b(?:last|this)\s+\d|\d{1,2}\s*[월일]/.test(value)) return scope("기간 조건 확인 필요 (연·월·일을 지정해 주세요)", () => false);
  return { label: "등록된 전체 기간 (연도 미지정)", constrained: false, accepts: () => true };
}

const INTRO_QUESTION = /소개|누구|누군|뭐\s*하는|어떤\s*(?:사람|작가)|그\s*작가|대해\s*알려|who\b|introduc|biograph|tell me about|what.*(?:do|artist)/i;
const WORKS_QUESTION = /대표작|주요\s*작품|masterpiece|\bworks\b/i;
function intent(query: string): "report" | "intro" | "works" | null {
  if (/경매|낙찰|시세|가격|최고가|시장|보고서|auction|\bsales?\b|\bmarket\b|\breport\b/i.test(query)) return "report";
  if (WORKS_QUESTION.test(query)) return "works";
  if (INTRO_QUESTION.test(query)) return "intro";
  return null;
}

const METADATA_QUESTION = /전시|개인전|단체전|뉴스|소식|기사|갤러리|미술관|exhibition|\bshow\b|\bnews\b|\bgallery\b/i;
const RECENT_WORKS_QUESTION = /근황|신작|(?:최근|요즘|최신).*?(?:작품|작업|활동)|(?:작품|작업|활동).*?(?:최근|요즘|최신)|\b(?:recent|latest|new)\b.*?\b(?:works?|artworks?|activity)\b/i;

export function answerFromKnowledge(knowledge: ChatKnowledge | null, messages: ChatMessage[], fallbackAsof: string): { answer: string; sources: ChatSource[]; asof: string } | null {
  const resolved = resolveArtists(knowledge, messages);
  let artists = resolved.artists;
  const queries = resolved.queries;
  const latest = messages[messages.length - 1].content;
  const bareName = artists.some((artist) => [artist.name, ...artist.aliases].some((name) => normalizedName(name) === normalizedName(latest.replace(/[?!.]/g, ""))));
  const latestIntent = intent(latest);
  const inheritedIntent = isFollowup(latest) ? [...queries].reverse().map(intent).find((value) => value !== null) : null;
  const kind = METADATA_QUESTION.test(latest) || (RECENT_WORKS_QUESTION.test(latest) && latestIntent !== "report")
    ? null : latestIntent ?? inheritedIntent ?? (bareName ? "intro" : null);
  const combined = kind === "report" && (WORKS_QUESTION.test(latest) || /소개|누구|누군|뭐\s*하는|어떤\s*(?:사람|작가)|introduc|biograph|who\b/i.test(latest));
  const asof = knowledge?.asof ?? fallbackAsof;
  const limitation = "기사 본문이나 실시간 정보를 확인하지 않았습니다.";
  let sourceScope = "";
  if (artists.length > 1 && kind) {
    // Surface selection is allowed only for a shared name, not an explicit request
    // naming different artists. It never joins facts and sales across profiles.
    const sameName = [artists[0].name, ...artists[0].aliases].some((name) => nameMatches(queries[0], name) &&
      artists.every((artist) => [artist.name, ...artist.aliases].some((alias) => normalizedName(alias) === normalizedName(name))));
    const candidates = sameName ? artists.filter((artist) => combined ? artist.facts.length > 0 && artist.sales.length > 0 :
      kind === "report" ? artist.sales.length > 0 : artist.facts.length > 0) : [];
    if (candidates.length === 1) {
      artists = candidates;
      sourceScope = " 동명인 가능성이 있는 별도 출처의 소개·경매 자료와 연결하지 않았습니다.";
    }
  }
  if (artists.length > 1) {
    const sources: ChatSource[] = [];
    const names = [...new Set(artists.map((artist) => artist.name))];
    const lines = ["작가 확인 필요", "여러 등록 작가가 일치합니다. 서로 다른 인물의 사실·거래는 합치지 않습니다."];
    if (names.length > 1) lines.push("한 명의 전체 이름을 지정해 주세요.");
    else lines.push(`${names[0]}라는 이름이 별도 출처에 중복 등록되어 있습니다. 이름만으로 신원을 확정할 수 없어, 신원 연결이 검증된 추가 자료가 필요합니다.`);
    artists.slice(0, 4).forEach((artist, i) => {
      const evidence = artist.facts[0] ?? artist.sales[0];
      let citation = "";
      if (evidence) {
        let source = sources.find((source) => source.url === evidence.url);
        if (!source) { source = { id: `S${sources.length + 1}`, title: `${artist.name} · 후보 출처`, url: evidence.url }; sources.push(source); }
        citation = ` [${source.id}]`;
      }
      lines.push(`후보 ${i + 1}${names.length > 1 ? ` · ${artist.name}` : ""}${citation}`);
    });
    return { answer: lines.join("\n\n"), sources, asof };
  }
  // Unhandled local intents must reach the grounded provider path.
  // Ambiguous identities above still require clarification.
  if (!kind) return null;
  if (artists.length !== 1) return null;
  const artist = artists[0];
  if (kind !== "report" && artist.facts.length === 0) return null;
  const sources: ChatSource[] = [];
  const cite = (url: string, title: string) => {
    let source = sources.find((source) => source.url === url);
    if (!source) { source = { id: `S${sources.length + 1}`, title, url }; sources.push(source); }
    return `[${source.id}]`;
  };
  const scope = dateScope(contextQuery(queries), asof);
  if (kind === "report") {
    const sales = artist.sales.filter((sale) => scope.accepts(sale.date)).sort((a, b) => b.date.localeCompare(a.date));
    const lines = [
      `${artist.name} · 등록 경매 기록 보고서`,
      `범위: 출처로 확인한 일부 등록 거래만 다룹니다. 전수 조사나 세계·역대 최고 기록이 아닙니다. 요청 기간: ${scope.label}. 자료 기준일: ${asof}. ${limitation}${sourceScope}`,
    ];
    if (combined) {
      lines.push("확인된 기본 소개 (요청 기간의 활동·시장 추세를 뜻하지 않음)");
      if (!artist.facts.length) lines.push("소개를 뒷받침할 등록 출처 사실이 부족합니다.");
      artist.facts.slice(0, 2).forEach((fact) => lines.push(`${fact.text} (출처 확인: ${fact.checked_at}) ${cite(fact.url, `${artist.name} · 소개 출처`)}`));
    }
    lines.push("등록 경매 기록");
    if (!sales.length) lines.push("요청 기간에 맞는 검증 거래가 없습니다. 다른 연도 기록을 요청 연도의 시장 자료로 대체하지 않습니다. 정확한 기간을 지정하거나 추가 공식 출처가 필요합니다.");
    else {
      lines.push(`조건 일치 ${sales.length}건 중 ${Math.min(sales.length, 6)}건을 날짜순으로 표시합니다 (등록 전체 ${artist.sales.length}건).`);
      sales.slice(0, 6).forEach((sale, i) => {
        const basis = sale.basis === "hammer" ? "해머가 (구매자 수수료 제외)" : "해머가+구매자 수수료 포함";
        lines.push(`${i + 1}. ${sale.title} · ${sale.date}, ${sale.house}; ${sale.amount.toLocaleString("en-US", { maximumFractionDigits: 20 })} ${sale.currency}; ${basis}. 출처 확인: ${sale.checked_at}. ${cite(sale.url, sale.title)}`);
      });
    }
    lines.push("해석의 한계\n원통화와 가격 기준을 그대로 표시했습니다. 통화 간 환산·순위 비교, 연도별 시장 규모·추세·수익률은 산출하지 않았습니다. 등록 자료에 없는 거래·연도는 확인할 수 없습니다.");
    return { answer: lines.join("\n\n"), sources, asof };
  }
  const lines = [`${artist.name} · 기본 소개`];
  if (kind === "works") lines.push("대표작 확인\n등록 사실만으로 대표작의 완전한 목록이나 평가 순위를 확정할 수 없습니다. 아래는 출처로 확인되는 소개 사실입니다.");
  if (scope.constrained) lines.push(`요청 기간: ${scope.label}. 아래 기본 소개를 해당 기간의 활동·시장 보고서로 해석할 수 없습니다.`);
  lines.push("확인된 소개");
  {
    const works = artist.facts.filter((fact) => /〈|《|「|『|작품|제작|그렸|\b(?:painting|portrait|work|titled|pool|splash)\b/i.test(fact.text));
    const facts = kind === "works" && works.length ? works : artist.facts;
    if (kind === "works" && works.length) lines.push("출처에서 확인한 작품·작업");
    facts.slice(0, 8).forEach((fact) => lines.push(`${fact.text} (출처 확인: ${fact.checked_at}) ${cite(fact.url, `${artist.name} · 소개 출처`)}`));
  }
  lines.push(`범위: 출처가 있는 등록 사실만 정리했습니다. 자료 기준일: ${asof}. ${limitation}${sourceScope}`);
  return { answer: lines.join("\n\n"), sources, asof };
}

// Provenance flags from the client cannot make a previous answer safe. Drop complete
// user/assistant pairs whenever either turn can contain market-result material.
export function providerMessages(messages: ChatMessage[]): ChatMessage[] {
  const market = /경매|낙찰|해머|수수료|거래|시장|auction|hammer|premium|\bmarket\b|\b(?:USD|GBP|EUR|KRW|HKD|CNY|JPY|CHF)\b|\d[\d,.]*\s*(?:원|달러|파운드)/i;
  const safe: ChatMessage[] = [];
  for (let i = 0; i < messages.length - 1; i += 2) {
    if (!market.test(messages[i].content) && !market.test(messages[i + 1].content)) safe.push(messages[i], messages[i + 1]);
  }
  return [...safe, messages[messages.length - 1]];
}
