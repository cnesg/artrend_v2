import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import test from "node:test";
import { runInThisContext } from "node:vm";

// Match pipeline/tests/chat_web_search.mjs: use the app's installed TypeScript,
// transpile in memory, and exercise actual rendered output without new packages.
const appRequire = createRequire(new URL("../package.json", import.meta.url));
const ts = appRequire("typescript");
const { createElement } = appRequire("react");
const { renderToStaticMarkup } = appRequire("react-dom/server");
const filename = new URL("../components/Market.tsx", import.meta.url);
const compiled = ts.transpileModule(readFileSync(filename, "utf8"), {
  fileName: filename.pathname,
  compilerOptions: {
    target: ts.ScriptTarget.ES2022,
    module: ts.ModuleKind.CommonJS,
    jsx: ts.JsxEmit.ReactJSX,
    esModuleInterop: true,
  },
  reportDiagnostics: true,
});
const errors = compiled.diagnostics?.filter((d: any) => d.category === ts.DiagnosticCategory.Error) ?? [];
assert.deepEqual(errors.map((d: any) => ts.flattenDiagnosticMessageText(d.messageText, "\n")), []);
const loaded = { exports: {} as any };
// Only the unrelated shared heading is isolated from Next's import graph.
const requireModule = (name: string) => name === "./Front" ? {
  SectionTitle: ({ title, aside }: { title: string; aside?: string }) =>
    createElement("header", null, createElement("h2", null, title), aside),
} : appRequire(name);
const wrapper = runInThisContext(`(function(module, exports, require) {\n${compiled.outputText}\n})`, { filename: filename.pathname });
wrapper(loaded, loaded.exports, requireModule);
const { MarketBoard } = loaded.exports;
const render = (m: any, props: Record<string, unknown> = {}) =>
  renderToStaticMarkup(createElement(MarketBoard, { m, ...props }));
const row = (html: string, title: string) => {
  const found = html.match(/<tr>[\s\S]*?<\/tr>/g)?.find((value) => value.includes(title));
  assert.ok(found, `Rendered transaction row missing: ${title}`);
  return found;
};

// Synthetic fixtures describe the export contract, not real auction claims.
const lot = (changes: Record<string, unknown> = {}) => ({
  artist: "Example Artist",
  title: "Documented example",
  made: "1998",
  medium: "Oil on canvas",
  size: "50 × 70 cm",
  house: "Example House",
  sale: "Example Sale",
  date: "2026-01-06",
  location: "Hong Kong",
  lot_number: "42",
  price_native: 12345.67,
  currency: "HKD",
  price_usd: 1500.25,
  estimate: [10000, 15000],
  status: "sold",
  price_basis: "hammer",
  source: "Example House",
  url: "https://auction.example.org/lot/42",
  ...changes,
});

test("public examples precede news and expose native facts, source limitations and bounded selection", () => {
  const html = render({
    public_lots: [lot()],
    lots_scope: "Example region",
    records_until: "2026-01-06",
    reported: [{ title: "Auction article", url: "https://news.example.org/story", date: "2026-01-07", kind: "경매 예정" }],
  });
  const record = row(html, "Documented example");
  for (const value of ["Example Artist", "제작연도: 1998", "Oil on canvas", "50 × 70 cm", "Example House", "Example Sale", "경매일: 2026-01-06", "Hong Kong", "Lot: 42", "기록 금액: HKD 12,345.67", "HKD 10,000", "HKD 15,000", "낙찰가(수수료 제외)", "수집 기록의 상태"]) {
    assert.ok(record.includes(value), value);
  }
  assert.match(record, /참고 환산: USD 1,500\.25/);
  assert.match(record, /href="https:\/\/auction\.example\.org\/lot\/42" target="_blank" rel="noreferrer"/);
  assert.match(record, /수집 출처 링크/);
  assert.ok(html.indexOf("Documented example") < html.indexOf("Auction article"));
  for (const value of ["수집 기록 최신일: 해외 2026-01-06", "최근 120일", "작가별 해외 사례는 1년", "각 묶음 최대 60건", "절반을 수집 상태가 sold가 아닌 기록에 배정", "부족한 자리는 다른 상태 기록으로", "통계 표본이나 낙찰률 자료가 아니며", "전체 경매나 유찰·비공개 결과를 망라하지 않습니다", "수집 기록의 상태는 독립 검증 결과가 아니며", "금액으로 판정된 상태가 포함될 수 있어 원문 확인이 필요", "출처 링크는 경매사·경매 안내 페이지일 수 있어", "개별 작품을 입증하지 않을 수 있습니다", "금액을 직접 비교할 수 없습니다", "작가의 일반 시세나 작품의 가치를 뜻하지 않습니다"]) {
    assert.ok(html.includes(value), value);
  }
  assert.doesNotMatch(html, /고가 낙찰 위주/);
});

test("raw artist and untruncated work descriptions take precedence when present", () => {
  const rawTitle = `Complete source work description ${"with original detail ".repeat(8)}`.trim();
  const record = row(render({ public_lots: [lot({ artist_raw: "Original source artist", title_raw: rawTitle })] }), rawTitle);
  assert.match(record, /Original source artist/);
  assert.doesNotMatch(record, /Example Artist|Documented example/);
  const normalized = row(render({ public_lots: [lot({ artist_raw: " ", title_raw: null })] }), "Documented example");
  assert.match(normalized, /Example Artist/);
});

test("artist medians and aggregate highest-price comparison tables are not presented", () => {
  const html = render({
    public_lots: [lot()],
    artist_prices: [{ name: "Aggregate-only artist", median_usd: 999999, max_usd: 9999999, n: 20, years: [{ year: "2026", median_usd: 888888, n: 5 }] }],
    sales: [{ sale: "Aggregate-only sale", total_usd: 999999999 }],
  });
  assert.doesNotMatch(html, /Aggregate-only|중간값|연도별|최고가 작품|수집 자료 중 최고가|경매·시세/);
  assert.match(html, /Documented example/);
});

test("missing or empty public arrays never silently fall back to obsolete sold samples", () => {
  const obsolete = {
    lots: [lot({ title: "Obsolete foreign sample" })],
    kr_lots: [lot({ title: "Obsolete domestic sample" })],
    scene_lots: [lot({ title: "Obsolete scene sample" })],
  };
  for (const compact of [false, true]) {
    for (const publicArrays of [{}, { public_lots: [], public_kr_lots: [], public_scene_lots: [] }]) {
      const html = render({ ...obsolete, ...publicArrays }, { compact, edition: "KR" });
      assert.match(html, /제공된 작품별 경매 기록이 없습니다/);
      assert.doesNotMatch(html, /Obsolete|<table/);
    }
    const html = render({ ...obsolete, public_lots: [lot()] }, { compact, edition: "KR" });
    assert.match(html, /Documented example/);
    assert.doesNotMatch(html, /Obsolete/);
  }
});

test("positive amounts do not imply sold status and missing metadata remains explicit", () => {
  const html = render({ public_lots: [lot({
    made: null, medium: null, size: null, status: null, price_basis: null,
    source: null, url: null, lot_number: null, estimate: null,
  })] });
  const record = row(html, "Documented example");
  for (const value of ["제작연도: 자료 없음", "재료: 자료 없음", "크기: 자료 없음", "Lot: 자료 없음", "추정가 자료 없음", "상태 미확인", "수수료 기준 미확인", "출처명 자료 없음", "원문 링크 자료 없음", "기록 금액: HKD 12,345.67", "낙찰가로 확인되지 않은 금액"]) {
    assert.ok(record.includes(value), value);
  }
  assert.doesNotMatch(record, /class="tag red"|class="mk-price"|수수료 포함가|결과 금액 비공개|>유찰<|참고 환산/);
});

test("a sold record with missing money is not called undisclosed or rendered as zero", () => {
  const html = render({ public_lots: [lot({ price_native: null, price_usd: null, estimate: null })] });
  const record = row(html, "Documented example");
  assert.match(record, /class="tag red">낙찰</);
  assert.match(record, /기록 금액: HKD · 금액 자료 없음/);
  assert.doesNotMatch(record, /결과 금액 비공개|HKD 0|>유찰<|class="mk-price"/);
});

test("zero is preserved without presenting it as a valid positive sale result", () => {
  for (const status of ["unknown", "sold"]) {
    const html = render({ public_lots: [lot({ price_native: 0, price_usd: null, estimate: null, status, price_basis: "unknown" })] });
    const record = row(html, "Documented example");
    assert.match(record, /기록 금액: HKD 0/);
    assert.match(record, /0 입력값 · 유효 낙찰가 미확인/);
    assert.match(record, /수수료 기준 미확인/);
    assert.doesNotMatch(record, /class="mk-price"|결과 금액 비공개|수수료 포함가/);
    if (status === "unknown") assert.match(record, /상태 미확인/);
  }
});

test("stored unsold, bought-in and withdrawn states quote amounts only as unconfirmed record amounts", () => {
  for (const [status, label] of [["unsold", "유찰"], ["bought_in", "유찰"], ["withdrawn", "출품 철회"]]) {
    for (const price_native of [0, 12345.67]) {
      const html = render({ public_lots: [lot({ status, price_native })] });
      const record = row(html, "Documented example");
      assert.ok(record.includes(label));
      assert.match(record, /수집 기록의 상태/);
      assert.match(record, /기록 금액: HKD/);
      assert.match(record, /낙찰가로 확인되지 않은 금액/);
      assert.doesNotMatch(record, /class="tag red"|class="mk-price"|참고 환산/);
    }
  }
});

test("KR not_sold is not proof of an unsold lot, including positive, zero and missing money", () => {
  for (const price_native of [12345.67, 0, null]) {
    const html = render({ public_kr_lots: [lot({
      status: "not_sold", currency: "KRW", price_native, price_usd: null,
      location: null, url: "https://auction.example.org/", source: "Example House",
    })] });
    const record = row(html, "Documented example");
    assert.match(record, /판매 완료로 확인되지 않음/);
    assert.match(record, /장소: 자료 없음/);
    assert.match(record, /수집 출처 링크/);
    assert.doesNotMatch(record, />유찰<|class="tag red"|class="mk-price"|낙찰가 없음|서울/);
    if (price_native === null) {
      assert.match(record, /기록 금액: KRW · 금액 자료 없음/);
      assert.doesNotMatch(record, /결과 금액 비공개/);
    } else {
      assert.match(record, /기록 금액: KRW/);
      assert.match(record, /낙찰가로 확인되지 않은 금액/);
    }
  }
});

test("only an explicit undisclosed state labels a missing amount undisclosed", () => {
  const html = render({ public_lots: [lot({ status: "undisclosed", price_native: null, price_usd: null })] });
  const record = row(html, "Documented example");
  assert.match(record, /결과 비공개/);
  assert.match(record, /결과 금액 비공개/);
  assert.doesNotMatch(record, /class="tag red"|금액 자료 없음|참고 환산/);
});

test("a numeric amount conflicting with an undisclosed state is flagged rather than validated", () => {
  const record = row(render({ public_lots: [lot({ status: "undisclosed" })] }), "Documented example");
  assert.match(record, /결과 금액 비공개/);
  assert.match(record, /기록 금액: HKD 12,345\.67/);
  assert.match(record, /낙찰가로 확인되지 않은 금액 · 비공개 상태와 상충, 원문 확인 필요/);
  assert.doesNotMatch(record, /class="mk-price"|참고 환산/);
});

test("invalid numeric values are missing information, not prices or free works", () => {
  for (const price_native of [-1, Number.NaN, Number.POSITIVE_INFINITY, "12000"]) {
    const record = row(render({ public_lots: [lot({ price_native, price_usd: null, estimate: null, status: null })] }), "Documented example");
    assert.match(record, /금액 자료 없음/);
    assert.doesNotMatch(record, /NaN|Infinity|HKD -1|HKD 12,000|class="tag red"/);
  }
});

test("estimates preserve zero and partial bounds but reject an inverted range", () => {
  const cases: [unknown, RegExp][] = [
    [[0, 100], /HKD 0 ~ HKD 100/],
    [[null, 100], /하한 자료 없음 ~ HKD 100/],
    [[100, null], /HKD 100 ~ 상한 자료 없음/],
    [[200, 100], /추정가 범위 오류 · 원문 확인 필요/],
    [[null, null], /추정가 자료 없음/],
  ];
  for (const [estimate, expected] of cases) {
    const record = row(render({ public_lots: [lot({ estimate })] }), "Documented example");
    assert.match(record, expected);
  }
});

test("only documented basis values imply inclusion and unknown values stay unknown", () => {
  for (const price_basis of ["premium", "buyers_premium", "hammer_plus_premium"]) {
    assert.match(row(render({ public_lots: [lot({ price_basis })] }), "Documented example"), /수수료 포함가/);
  }
  const localized = row(render({ public_lots: [lot({ price_basis: null, basis: "낙찰가(수수료 제외)" })] }), "Documented example");
  assert.match(localized, /낙찰가\(수수료 제외\)/);
  for (const price_basis of ["unmapped", "constructor", "__proto__", "unknown"]) {
    const record = row(render({ public_lots: [lot({ status: "constructor", price_basis, basis: "수수료 포함가" })] }), "Documented example");
    assert.match(record, /상태 미확인 \(constructor\)/);
    assert.match(record, /수수료 기준 미확인/);
    assert.doesNotMatch(record, /수수료 포함가/);
  }
});

test("public KRW records show exact native amounts rather than rounded price shorthand", () => {
  const html = render({ public_kr_lots: [lot({
    price_native: 123456789, currency: "KRW", price_usd: null,
    estimate: [100000000, 150000000], location: null,
  })] });
  const record = row(html, "Documented example");
  assert.match(record, /기록 금액: KRW 123,456,789/);
  assert.match(record, /KRW 100,000,000 ~ KRW 150,000,000/);
  assert.match(record, /낙찰가\(수수료 제외\)/);
  assert.match(record, /장소: 자료 없음/);
  assert.doesNotMatch(record, /억 원|만 원/);
});

test("a reference conversion or obsolete price field never fills missing native data", () => {
  const record = row(render({ public_lots: [lot({ currency: null, price_native: null, estimate: null, price_krw: 99999 })] }), "Documented example");
  assert.match(record, /기록 금액: 금액 자료 없음/);
  assert.match(record, /원통화: 자료 없음/);
  assert.match(record, /참고 환산: USD 1,500\.25/);
  assert.doesNotMatch(record, /KRW|99,999/);
});

test("compact usage caps date-ordered public examples and news at five without mutating inputs", () => {
  const public_lots = Object.freeze(Array.from({ length: 6 }, (_, i) => lot({ title: `Work ${i}`, date: `2026-01-0${i + 1}` })));
  const reported = Array.from({ length: 6 }, (_, i) => ({ title: `News ${i}`, date: "2026-01-07", url: `https://news.example.org/${i}`, kind: "경매 예정" }));
  const html = render({ public_lots, reported, reports: [{ title: "Full-only report" }] }, { compact: true, link: "/kr/market" });
  assert.equal((html.match(/<tr>/g) || []).length, 6);
  assert.ok(html.indexOf("Work 5") < html.indexOf("Work 4"));
  assert.doesNotMatch(html, /Work 0|News 5|Full-only report/);
  assert.match(html, /News 4/);
  assert.match(html, /href="\/kr\/market"/);
  assert.match(html, /통계 표본이나 낙찰률 자료가 아니며/);
  assert.match(html, /수집 기록의 상태는 독립 검증 결과가 아니며/);
  assert.match(html, /금액을 직접 비교할 수 없습니다/);
  assert.equal(public_lots[0].title, "Work 0");
});

test("compact examples combine public domestic and foreign records and support scene-only evidence", () => {
  const html = render({
    public_kr_lots: [lot({ title: "Domestic newer", date: "2026-01-07", currency: "KRW", price_native: 10000, price_usd: null })],
    public_lots: [lot({ title: "Overseas older", date: "2026-01-06", price_native: 9999999 })],
  }, { compact: true, edition: "KR" });
  assert.ok(html.indexOf("Domestic newer") >= 0);
  assert.ok(html.indexOf("Domestic newer") < html.indexOf("Overseas older"));
  assert.match(row(html, "Domestic newer"), /KRW 10,000/);
  const sceneOnly = render({ public_scene_lots: [lot({ title: "Scene-only example" })] }, { compact: true, edition: "KR" });
  assert.match(sceneOnly, /Scene-only example/);
  assert.doesNotMatch(sceneOnly, /제공된 작품별 경매 기록이 없습니다/);
});

test("the full view preserves all sixty status-balanced exported examples instead of recapping to thirty", () => {
  const public_lots = Array.from({ length: 60 }, (_, i) => lot({
    title: `Balanced example ${i}`,
    date: i < 30 ? "2026-01-07" : "2026-01-06",
    status: i < 30 ? "sold" : "unsold",
  }));
  const html = render({ public_lots });
  assert.equal((html.match(/<tr>/g) || []).length, 61);
  assert.equal((html.match(/class="tag red">낙찰</g) || []).length, 30);
  assert.equal((html.match(/>유찰</g) || []).length, 30);
  assert.match(html, /Balanced example 59/);
  assert.match(html, /제공 60건/);
});

test("public scene records, acquisitions, acquisition news and reports retain their links", () => {
  const html = render({
    public_scene_lots: [lot({ title: "Scene example" })],
    acquisitions: [{ title: "Museum acquisition", url: "https://museum.example.org/acquisition", source: "Museum", date: "2026-01-01" }],
    acquisition_news: [{ title: "Acquisition headline", url: "https://news.example.org/acquisition", date: "2026-01-02" }],
    reports: [{ title: "Market report", url: "https://report.example.org/annual", publisher: "Report publisher", date: "2026-01-03" }],
  }, { edition: "KR" });
  for (const value of ["한국 작가 해외 경매 사례", "Scene example", "Museum acquisition", "Acquisition headline", "Market report", "Report publisher", "https://museum.example.org/acquisition", "https://news.example.org/acquisition", "https://report.example.org/annual"]) {
    assert.ok(html.includes(value), value);
  }
});

test("invalid source links remain unlinked and raw source text is escaped", () => {
  const html = render({ public_lots: [lot({ title_raw: "Safe example", artist_raw: "<script>unsafe()</script>", url: "javascript:alert(1)", source: null })] });
  const record = row(html, "Safe example");
  assert.match(record, /원문 링크 자료 없음/);
  assert.match(record, /출처명 자료 없음/);
  assert.doesNotMatch(record, /href=|<script>|javascript:/);
  assert.match(record, /&lt;script&gt;/);
});

test("empty public records do not manufacture transactions and a missing board remains absent", () => {
  const html = render({ reported: [{ title: "News remains available", date: "2026-01-01", kind: "경매 예정", url: "https://news.example.org/story" }] });
  assert.match(html, /제공된 작품별 경매 기록이 없습니다/);
  assert.match(html, /News remains available/);
  assert.doesNotMatch(html, /undefined|NaN|<table/);
  assert.equal(render(null), "");
});
