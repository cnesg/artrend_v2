// Keyword and structured search over the site's own data, entirely in the browser: no AI API, no server, no cost.
// A question is read with fixed word lists (what kind of thing, which edition, which auction house, which period,
// how to sort) and the remaining words are matched against titles, names and the auction lots.

// Doc[3] is a record date: publication, opening or sale date depending on kind, never an event interval.
export type Doc = [string, string, string, string, string, string, string, string]; // type,title,sub,date,url,href,editions,extra
export type Lot = [string, string, string, string, number, string, number | null, string, string]; // artist,title,house,date,native,ccy,usd,basis(H/P; U or other = unknown),loc
export type Index = { asof: string; min_usd: number; lot_days: number; docs: Doc[]; lots: Lot[]; aliases: Record<string, string[]> };
export type SearchFilters = { kind?: string; region?: string; location?: string; dateFrom?: string; dateTo?: string };

const fullDate = (value: string) => /^\d{4}-\d{2}-\d{2}$/.test(value) &&
  Number.isFinite(Date.parse(value + "T00:00:00Z")) && new Date(value + "T00:00:00Z").toISOString().slice(0, 10) === value;
const amountKnown = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value) && value > 0;

export function isSearchIndex(value: unknown): value is Index {
  if (!value || typeof value !== "object" || Array.isArray(value)) return false;
  const idx = value as Index;
  return typeof idx.asof === "string" && fullDate(idx.asof) &&
    typeof idx.min_usd === "number" && Number.isFinite(idx.min_usd) && idx.min_usd >= 0 &&
    typeof idx.lot_days === "number" && Number.isFinite(idx.lot_days) && idx.lot_days >= 0 &&
    Array.isArray(idx.docs) && idx.docs.every((d) => Array.isArray(d) && d.length === 8 && d.every((s) => typeof s === "string")) &&
    Array.isArray(idx.lots) && idx.lots.every((l) => Array.isArray(l) && l.length === 9 &&
      [0, 1, 2, 3, 5, 7, 8].every((i) => typeof l[i] === "string") &&
      typeof l[4] === "number" && Number.isFinite(l[4]) && l[4] >= 0 &&
      (l[6] === null || (typeof l[6] === "number" && Number.isFinite(l[6]) && l[6] >= 0))) &&
    !!idx.aliases && typeof idx.aliases === "object" && !Array.isArray(idx.aliases) &&
    Object.values(idx.aliases).every((names) => Array.isArray(names) && names.every((s) => typeof s === "string"));
}

export const hasSearchFilters = (filters: SearchFilters) => Object.values(filters).some((value) => !!value?.trim());

const KINDS: [string, RegExp][] = [
  ["경매", /경매|낙찰|시세|가격|얼마|팔렸|팔린|최고가|비싼|호가|auction|price|sold/],
  ["전시", /전시|개인전|단체전|展|exhibition|show/],
  ["신진", /신진|루키|신인|젊은\s?작가|rookie|emerging/],
  ["상·선정", /수상|선정|어워드|award|prize|작가상|미술상|[가-힣]{2,}상(?=\s|$)/],
  ["비평", /비평|리뷰|평론|review|critic/],
  ["갤러리", /갤러리|화랑|gallery/],
  ["아트페어·비엔날레", /페어|비엔날레|트리엔날레|fair|biennale|biennial/],
  ["소장·구입", /소장|구입|매입|기증|acquisition/],
  ["뉴스", /뉴스|기사|소식|news/],
];
const KIND_DOCS: Record<string, string[]> = {
  경매: ["경매 결과", "경매 기사"], 전시: ["전시"], 신진: ["신진"], "상·선정": ["상·선정", "신진"], 비평: ["비평"],
  갤러리: ["갤러리"], "아트페어·비엔날레": ["아트페어·비엔날레"], "소장·구입": ["소장·구입"], 뉴스: ["뉴스", "기관 소식"],
  작가: ["작가"], "시장 보고서": ["시장 보고서"],
};
export const SEARCH_KINDS = Object.keys(KIND_DOCS);
const EDITIONS: [string, RegExp][] = [
  ["KR", /한국|국내|서울|부산|korea/], ["JP", /일본|도쿄|오사카|japan|tokyo/],
  ["AMERICAS", /미국|미주|뉴욕|로스앤젤레스|americas?|new york/], ["EUROPE", /유럽|런던|파리|베를린|europe|london|paris/],
];
const LOT_PLACE: Record<string, RegExp> = {
  KR: /서울|부산|한국|seoul|busan|korea|\bkr\b/i, JP: /도쿄|오사카|교토|일본|tokyo|osaka|kyoto|japan|\bjp\b/i,
  AMERICAS: /new york|united states|los angeles|chicago|canada|usa|\bus\b/i,
  EUROPE: /london|paris|united kingdom|france|germany|belgium|\bgb\b|\bfr\b|geneva|milan|monaco|cologne|amsterdam|\bmc\b|munich|münchen|berlin|stockholm|lyngby|bruxelles|brussels|copenhagen/i,
};
const HOUSES: [string, RegExp][] = [
  ["서울옥션", /서울옥션|seoul auction/], ["케이옥션", /케이옥션|k-?auction/], ["아이옥션", /아이옥션/],
  ["Christie's", /크리스티|christie/], ["Sotheby", /소더비|sotheby/], ["Phillips", /필립스|phillips/],
  ["Bonhams", /본햄스|bonhams/], ["Poly Auction", /폴리|poly/], ["Artcurial", /아르퀴리알|아트큐리얼|artcurial/],
  ["SBI Art Auction", /sbi/], ["Shinwa Auction", /신와|shinwa/], ["Ravenel", /라베넬|ravenel/], ["Ketterer Kunst", /케테러|ketterer/],
  ["Lempertz", /렘페르츠|lempertz/], ["Grisebach", /그리제바흐|grisebach/], ["Bukowskis", /부코스키|bukowskis/],
  ["Bruun Rasmussen", /브룬|bruun/], ["Piasa", /피아사|piasa/], ["Heffel", /헤펠|heffel/], ["Wright", /라이트옥션|wright/],
  ["Deutscher and Hackett", /도이처|deutscher/],
];
const STOP = new Set(("알려줘 알려 알려주세요 줘 주세요 보여줘 보여 보여주세요 찾아줘 찾아 찾아주세요 뭐야 뭐 뭐가 뭔가 어때 어떤 어떻게 있어 있나 있는 있었 했어 했나 해줘 좀 요즘 최근 지금 현재 오늘 만한 볼만한 추천 추천해줘 추천해주세요 " +
  "최신 이번 주 이번주 이번달 달 올해 작년 지난 가장 제일 제일로 비싼 높은 최고 순 순서 목록 리스트 정리 관련 대한 대해 얼마나 얼마에 몇 " +
  "작가 작품 그림 the a of in what who which show me list 그리고 및 또는 기록 결과 정보 위주 중 중에 중에서 거래 시장").split(" "));
const PARTICLE = /(으로|에서|에게|까지|부터|이랑|하고|이야|이에요|은|는|이|가|을|를|의|에|도|와|과|로|랑|야)$/;

export type Query = {
  raw: string; words: string[]; kinds: string[]; edition?: string; abroad: boolean; house?: string; houseRe?: RegExp; sortPrice: boolean; sortDate: boolean;
  lotSince?: string;
  since?: string; until?: string; year?: string; location?: string; minKrw?: number; minUsd?: number;
};

const AMOUNT = /\d+(?:\.\d+)?\s?(억|만|백만|천만)?\s?(원|달러|불|\$)?\s?(이상|넘는|넘은|넘게|초과|이하|미만)/g;

export function parse(raw: string, asof: string): Query {
  let q = raw.toLowerCase().replace(/[?!.,"'“”‘’「」『』《》〈〉()]/g, " ");
  // amounts and house names first: '10억 이상' is not an award (~상), '서울옥션' is not the Seoul edition
  const amounts = q.match(AMOUNT) || [];
  q = q.replace(AMOUNT, " ");
  const [house, houseRe] = HOUSES.find(([, re]) => re.test(q)) || [];
  for (const [, re] of HOUSES) q = q.replace(new RegExp(re.source, "g"), " ");
  const abroad = /해외|외국|국외|글로벌|overseas/.test(q);
  q = q.replace(/해외|외국|국외|글로벌|overseas/g, " ");
  const kinds = KINDS.filter(([, re]) => re.test(q)).map(([k]) => k);
  const edition = EDITIONS.find(([, re]) => re.test(q))?.[0];
  const sortDate = /최근|최신|요즘|새로/.test(q);
  const sortPrice = /비싼|최고가|최고|높은|비싸|top|가장 높|가장 비/.test(q);
  const day = new Date(asof + "T00:00:00Z");
  const back = (n: number) => new Date(day.getTime() - n * 864e5).toISOString().slice(0, 10);
  // stories move by the week, auctions by the season: '요즘' is a month of news but four months of sales
  let since: string | undefined, lotSince: string | undefined;
  if (/오늘/.test(q)) since = lotSince = asof;
  else if (/이번\s?주|일주일/.test(q)) since = lotSince = back(7);
  else if (/요즘|최근/.test(q)) [since, lotSince] = [back(30), back(120)];
  else if (/이번\s?달|한\s?달/.test(q)) since = lotSince = back(31);
  else if (/올해/.test(q)) since = lotSince = `${asof.slice(0, 4)}-01-01`;
  const ym = q.match(/(20\d\d)\s?년/);
  const year = ym?.[1];
  let minKrw: number | undefined, minUsd: number | undefined;
  for (const a of amounts) {
    if (/이하|미만/.test(a)) continue;
    const m = a.match(/(\d+(?:\.\d+)?)\s?(억|만|백만|천만)?\s?(원|달러|불|\$)?/)!;
    const n = parseFloat(m[1]) * (({ 억: 1e8, 만: 1e4, 백만: 1e6, 천만: 1e7 } as any)[m[2] || ""] || 1);
    if (/달러|불|\$/.test(m[3] || "")) minUsd = n;
    else minKrw = n;
  }
  // strip what was understood, keep the rest as names and words
  for (const [, re] of KINDS) q = q.replace(new RegExp(re.source, "g"), " ");
  // Consume particles attached to a recognized region: "서울에서" must not leave
  // "에서" as a mandatory title keyword. Unknown names remain untouched.
  for (const [, re] of EDITIONS) q = q.replace(new RegExp(`(?:${re.source})(?:으로|에서|에게|까지|부터|은|는|을|를|의|에|도|와|과|로)?`, "g"), " ");
  q = q.replace(/(20\d\d)\s?년/g, " ");
  const words = q.split(/\s+/).filter((w) => w.length >= 2 && !STOP.has(w) && !STOP.has(w.replace(PARTICLE, "")));
  return { raw, words, kinds, edition, abroad, house, houseRe, sortPrice, sortDate, since, lotSince, year, minKrw, minUsd };
}

const norm = (s: string) => s.toLowerCase().replace(/\s+/g, "");

// A word matches as written or without its trailing particle ('김환기의'), and through the name aliases the
// auction tables use ('이우환' -> 'lee ufan'). Particles are never forced off: '야요이' must stay '야요이'.
function variants(word: string, aliases: Record<string, string[]>): string[] {
  const w = norm(word);
  const bare = w.replace(PARTICLE, "");
  const out = new Set([w]);
  if (bare.length >= 2) out.add(bare);
  for (const k of [...out]) if (Object.hasOwn(aliases, k)) aliases[k].forEach((a) => out.add(norm(a)));
  return [...out];
}

// Neighbouring words that together are one known name ('쿠사마 야요이', either order) become one search word.
function joinNames(words: string[], aliases: Record<string, string[]>): string[][] {
  const out: string[][] = [];
  for (let i = 0; i < words.length; i++) {
    const a = norm(words[i]), b = i + 1 < words.length ? norm(words[i + 1]) : "";
    const b0 = b.replace(PARTICLE, "");
    const hit = b && [a + b, a + b0, b + a, b0 + a].find((k) => Object.hasOwn(aliases, k));
    if (hit) {
      out.push([a + b0, b0 + a, ...aliases[hit].map(norm)]);
      i++;
    } else out.push(variants(words[i], aliases));
  }
  return out;
}

export type Result = {
  answer: string[];
  lots: Lot[];
  stats?: { artist: string; groups: { currency: "KRW" | "USD"; basis: "H" | "P"; value: Stat }[] };
  docs: Doc[];
  query: Query;
  counts: { docs: number; lots: number };
  filterError?: string;
};
type Stat = { n: number; median: number; max: number; maxLot: Lot; first: string; last: string; undated: number };

function stat(lots: Lot[], val: (l: Lot) => number): Stat | undefined {
  if (!lots.length) return undefined;
  const v = lots.map(val).sort((a, b) => a - b);
  const maxLot = lots.reduce((a, b) => (val(b) > val(a) ? b : a));
  const dates = lots.map((l) => l[3]).filter(fullDate).sort();
  return { n: lots.length, median: v[Math.floor(v.length / 2)], max: v[v.length - 1], maxLot, first: dates[0] || "", last: dates[dates.length - 1] || "", undated: lots.length - dates.length };
}

export const won = (krw: number) =>
  krw >= 1e8 ? `${(krw / 1e8).toFixed(krw >= 1e9 ? 0 : 1).replace(/\.0$/, "")}억 원` : `${Math.round(krw / 1e4).toLocaleString()}만 원`;
export const usd = (v: number) => (v >= 1e6 ? `$${(v / 1e6).toFixed(1)}M` : `$${Math.round(v).toLocaleString()}`);
const lotUsd = (l: Lot): number | undefined => amountKnown(l[6]) ? l[6] : l[5] === "USD" && amountKnown(l[4]) ? l[4] : undefined;
const lotKrw = (l: Lot): number | undefined => {
  if (l[5] === "KRW") return amountKnown(l[4]) ? l[4] : undefined;
  const value = lotUsd(l);
  return value === undefined ? undefined : value * 1400;
};
export const lotPrice = (l: Lot) => {
  if (l[5] === "KRW") return amountKnown(l[4]) ? won(l[4]) : "가격 미상";
  const value = lotUsd(l);
  if (value !== undefined) return usd(value);
  return amountKnown(l[4]) && l[5] ? `${l[4].toLocaleString()} ${l[5]}` : "가격 미상";
};
export const priceBasis = (basis: string) => basis === "H" ? "해머가·수수료 제외" : basis === "P" ? "수수료 포함" : "가격 기준 미상";

export function search(idx: Index, raw: string, current?: string, filters: SearchFilters = {}): Result {
  const q = parse(raw, idx.asof);
  const structured = hasSearchFilters(filters);
  if (filters.kind) q.kinds = [filters.kind];
  if (filters.region) { q.edition = filters.region; q.abroad = false; }
  if (filters.location?.trim()) q.location = filters.location.trim();
  // Explicit dates replace inferred relative dates/years. These are inclusive record-date bounds, not visits.
  if (filters.dateFrom || filters.dateTo) {
    q.since = q.lotSince = filters.dateFrom || undefined;
    q.until = filters.dateTo || undefined;
    q.year = undefined;
  }
  const filterError = [filters.dateFrom, filters.dateTo].some((date) => date && !fullDate(date))
    ? "날짜는 YYYY-MM-DD 형식의 실제 날짜를 입력하세요."
    : filters.dateFrom && filters.dateTo && filters.dateFrom > filters.dateTo ? "시작 날짜는 끝 날짜보다 늦을 수 없습니다." : undefined;
  if (filterError) return { answer: [filterError], docs: [], lots: [], query: q, counts: { docs: 0, lots: 0 }, filterError };
  const wv = joinNames(q.words, idx.aliases);
  const matchAll = (hay: string) => wv.every((vs) => vs.some((v) => hay.includes(v)));
  const location = norm(q.location || "");
  const matchesDate = (date: string, since?: string) => {
    if (!since && !q.until && !q.year) return true;
    if (!fullDate(date)) return false;
    return (!since || date >= since) && (!q.until || date <= q.until) && (!q.year || date.startsWith(q.year));
  };

  // auction lots: asked about prices, or a word names a lot's artist
  const allowLots = !filters.kind || filters.kind === "경매";
  const market = allowLots && (q.kinds.includes("경매") || !!q.house || !!q.minKrw || !!q.minUsd);
  const lotMatches = (l: Lot, withAmount = true) => {
    if (q.house && !l[2].toLowerCase().includes(q.house.toLowerCase())) return false;
    if (q.edition && !LOT_PLACE[q.edition]?.test(l[8])) return false;
    if (q.abroad && l[5] === "KRW") return false;
    if (location && !norm(l[8]).includes(location)) return false;
    if (!matchesDate(l[3], q.lotSince)) return false;
    if (withAmount && q.minKrw) {
      const value = lotKrw(l);
      if (value === undefined || value < q.minKrw) return false;
    }
    if (withAmount && q.minUsd) {
      const value = l[5] === "KRW" && amountKnown(l[4]) ? l[4] / 1400 : lotUsd(l);
      if (value === undefined || value < q.minUsd) return false;
    }
    return !wv.length || matchAll(norm(l[0]) + "|" + norm(l[1]));
  };
  let lots: Lot[] = [];
  if (allowLots && (market || wv.length || (structured && !q.kinds.length))) {
    lots = idx.lots.filter((l) => lotMatches(l));
    if (!market && wv.length && !lots.some((l) => wv.every((vs) => vs.some((v) => norm(l[0]).includes(v))))) lots = [];
    const krwOf = (l: Lot) => lotKrw(l) ?? -1;
    lots.sort(q.sortDate && !q.sortPrice ? (a, b) => (a[3] < b[3] ? 1 : a[3] > b[3] ? -1 : krwOf(b) - krwOf(a)) : (a, b) => krwOf(b) - krwOf(a));
  }

  // one artist named: price summary in each currency
  let stats: Result["stats"];
  const byArtist = lots.filter((l) => wv.length && wv.every((vs) => vs.some((v) => norm(l[0]).includes(v))));
  const artists = new Set(byArtist.map((l) => l[0]));
  if (byArtist.length >= 2 && byArtist.length * 2 >= lots.length) {
    const groups: NonNullable<Result["stats"]>["groups"] = [];
    for (const currency of ["KRW", "USD"] as const) {
      for (const basis of ["P", "H"] as const) {
        const rows = byArtist.filter((l) => l[7] === basis && (currency === "KRW" ? l[5] === "KRW" && amountKnown(l[4]) : l[5] !== "KRW" && lotUsd(l) !== undefined));
        const value = stat(rows, (l) => currency === "KRW" ? l[4] : lotUsd(l)!);
        if (value) groups.push({ currency, basis, value });
      }
    }
    if (groups.length) stats = { artist: artists.size === 1 ? [...artists][0] : q.words.join(" "), groups };
  }

  // pages: stories, shows, people, sales
  const types = q.kinds.flatMap((k) => KIND_DOCS[k] || [k]);
  const scored: [number, Doc][] = [];
  const seen = new Set<string>();
  for (const d of idx.docs) {
    if (!wv.length && !types.length && !q.houseRe && !structured) continue;
    if (types.length && !types.includes(d[0])) continue;
    if (q.houseRe && !q.houseRe.test(d[1].toLowerCase())) continue;
    const editions = d[6].split(",").filter(Boolean);
    if (q.edition && !editions.includes(q.edition)) continue;
    if (q.abroad && (!editions.length || editions.every((edition) => edition === "KR"))) continue;
    if (location && !norm(d[1] + "|" + d[2] + "|" + d[7]).includes(location)) continue;
    if (!matchesDate(d[3], q.since)) continue;
    const key = [d[0], d[1], d[2], d[3], d[4] || d[5]].join("\0");
    if (seen.has(key)) continue;
    seen.add(key);
    const title = norm(d[1]), rest = norm(d[2] + "|" + d[7]);
    let s = 0;
    for (const vs of wv) {
      if (vs.some((v) => title.includes(v))) s += 3;
      else if (vs.some((v) => rest.includes(v))) s += 1;
      else { s = -1; break; }
    }
    if (s < 0 || (wv.length && s === 0)) continue;
    if (current && editions.includes(current)) s += 0.5;
    scored.push([s, d]);
  }
  scored.sort((a, b) => b[0] - a[0] || b[1][3].localeCompare(a[1][3]));
  const docs = scored.slice(0, 60).map(([, d]) => d);

  const answer: string[] = [];
  if (stats) {
    const p = (s: Stat, f: (n: number) => string) =>
      `${s.n}건(${s.first ? `${s.first.slice(0, 7)}~${s.last.slice(0, 7)}` : "날짜 미상"}${s.undated && s.first ? `, 날짜 미상 ${s.undated}건 포함` : ""}), 중간값 ${f(s.median)}, 수집 자료 중 최고 ${f(s.max)} — ${s.maxLot[1] || "제목 없음"}, ${s.maxLot[2]} ${s.maxLot[3] || "날짜 미상"}`;
    for (const group of stats.groups) {
      answer.push(`${group.currency === "KRW" ? "원화" : "USD 환산"} · ${group.basis === "H" ? "해머가" : "수수료 포함"}: ${p(group.value, group.currency === "KRW" ? won : usd)}`);
    }
  } else if (lots.length && (market || structured)) {
    const top = lots[0];
    answer.push(`수집 자료에서 조건에 맞는 낙찰 ${lots.length.toLocaleString()}건. ${q.sortDate && !q.sortPrice ? "최근 기록" : "표시금액순 첫 기록"}: ${top[0]} 〈${top[1]}〉 ${lotPrice(top)} (${top[2]}, ${top[3] || "날짜 미상"}, ${priceBasis(top[7])})`);
  }
  if (market && !lots.length) {
    // A lower-priced reference must obey every other filter and must not become a matching result.
    const near = (q.minKrw || q.minUsd) ? idx.lots.filter((l) => lotMatches(l, false) && lotKrw(l) !== undefined) : [];
    const krw = (l: Lot) => lotKrw(l)!;
    const top = near.sort((a, b) => krw(b) - krw(a))[0];
    if (top) {
      answer.push(`그 금액 이상 낙찰은 없습니다. 금액 조건만 제외한 참고 기록(검색 결과 아님): ${top[0]} 〈${top[1]}〉 ${lotPrice(top)} (${top[2]}, ${top[3] || "날짜 미상"}, ${priceBasis(top[7])}). ` +
        `다른 조건에 맞는 ${near.length.toLocaleString()}건 중 최대 표시금액입니다.`);
    } else
      answer.push(`조건에 맞는 낙찰 기록이 없습니다. 국내 경매는 수집한 기간, 해외 경매는 최근 ${Math.round(idx.lot_days / 365)}년 ${usd(idx.min_usd)} 이상 낙찰과 공식 근거로 보완한 일부 과거 기록을 검색합니다.`);
  }
  if (lots.length) {
    answer.push("수집 범위의 결과이며 작가의 역대 최고가를 보장하지 않습니다. 해머가와 수수료 포함 가격은 따로 집계합니다.");
    const unknownBasis = lots.filter((l) => l[7] !== "H" && l[7] !== "P").length;
    if (unknownBasis) answer.push(`가격 기준 미상 ${unknownBasis}건은 해머가·수수료 포함 통계에서 제외했습니다.`);
  }
  if (docs.length) {
    const c: Record<string, number> = {};
    docs.forEach((d) => (c[d[0]] = (c[d[0]] || 0) + 1));
    answer.push("표시한 문서: " + Object.entries(c).map(([k, n]) => `${k} ${n}건`).join(", "));
  }
  if (!answer.length) answer.push("ARTREND가 가진 자료에서 맞는 항목을 찾지 못했습니다. 작가 이름이나 전시 제목처럼 고유한 낱말로 물어보세요.");
  return { answer, lots: lots.slice(0, 50), stats, docs, query: q, counts: { docs: scored.length, lots: lots.length } };
}
