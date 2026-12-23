// Self-contained, no emitted files: node --experimental-strip-types tests/exhibitions.test.ts
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { createRequire } from "node:module";
import path from "node:path";
import { test } from "node:test";
import { fileURLToPath } from "node:url";
import { createElement } from "react";
import { renderToStaticMarkup } from "react-dom/server";
import ts from "typescript";

// The existing TypeScript dependency handles TSX and the server loader without a new test runner.
const require = createRequire(import.meta.url);
const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
function load(relativePath: string): any {
  const js = ts.transpileModule(readFileSync(path.join(root, relativePath), "utf8"), {
    compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2020, jsx: ts.JsxEmit.ReactJSX, esModuleInterop: true },
  }).outputText;
  const module = { exports: {} };
  const localRequire = (id: string) => id === "./data" ? load("lib/data.ts") : require(id);
  new Function("require", "module", "exports", js)(localRequire, module, module.exports);
  return module.exports;
}

const { collectExhibitionRecords, normalizeExhibitionDate, getExhibitionStatus } = load("lib/exhibitions.ts");
const { ExhibitionExplorer, exhibitionOverlap, filterExhibitionRecords, getExhibitionDateRangeError } = load("components/ExhibitionExplorer.tsx");
const KR = { code: "KR", slug: "kr", ko: "한국", en: "Korea" };
const JP = { code: "JP", slug: "jp", ko: "일본", en: "Japan" };
const ASOF = "2026-12-17";
function event(overrides: Record<string, unknown> = {}) {
  return {
    id: "one", title: "Artist Exhibition", type: "exhibition", kind: "museum", venue: "Source Institution",
    venue_basis: "organizer_or_source", city: "Seoul", country: "KR", start: "2026-12-01", end: "2026-12-31",
    start_precision: "day", artists: ["Example Artist"], url: "https://example.org/exhibitions/one", ...overrides,
  };
}
function page(all: Record<string, unknown[]> = {}, fairs: unknown[] = []) {
  return { exhibitions: { all }, fairs };
}
function record(overrides: Record<string, unknown> = {}) {
  return collectExhibitionRecords([{ edition: KR, page: page({ open_now: [event(overrides)] }) }], ASOF)[0];
}

test("interval overlap includes both endpoints and exhibitions spanning the entire query", () => {
  const item = record();
  assert.equal(exhibitionOverlap(item, "2026-12-01", "2026-12-01"), "match");
  assert.equal(exhibitionOverlap(item, "2026-12-31", "2026-12-31"), "match");
  assert.equal(exhibitionOverlap(item, "2026-12-10", "2026-12-15"), "match");
  assert.equal(exhibitionOverlap(item, "2027-01-01", "2027-01-02"), "outside");
  assert.equal(exhibitionOverlap(item, "2026-11-01", "2026-11-30"), "outside");
  assert.equal(exhibitionOverlap(item, "2026-12-31"), "match");
  assert.equal(exhibitionOverlap(item, "", "2026-12-01"), "match");
});

test("date precision never fabricates days or slices timestamps into event dates", () => {
  assert.equal(normalizeExhibitionDate("2026-12-17").day, "2026-12-17");
  assert.equal(normalizeExhibitionDate("2026-12", "month").day, null);
  assert.equal(normalizeExhibitionDate("2026", "year").day, null);
  assert.equal(normalizeExhibitionDate("2026-12-01", "month").day, null);
  assert.equal(normalizeExhibitionDate("2026-12-17", "approximate").day, null);
  assert.equal(normalizeExhibitionDate("2026-12-17T00:00:00Z").day, null);
  assert.equal(normalizeExhibitionDate("2026-02-30").invalid, true);
  assert.equal(normalizeExhibitionDate("2025-02-29").invalid, true);
  assert.equal(normalizeExhibitionDate("2028-02-29").day, "2028-02-29");
  assert.equal(normalizeExhibitionDate("2026-13").invalid, true);
  assert.equal(normalizeExhibitionDate(null).day, null);
});

test("partial or missing bounds remain visible without a range but cannot claim overlap", () => {
  const missing = record({ end: null });
  const partial = record({ end: "2026-12", end_precision: "month" });
  assert.equal(exhibitionOverlap(missing), "match");
  assert.equal(exhibitionOverlap(missing, "2026-12-10", "2026-12-20"), "unknown");
  assert.equal(exhibitionOverlap(partial, "2026-12-10", "2026-12-20"), "unknown");
  assert.equal(exhibitionOverlap(missing, "2026-11-01", "2026-11-30"), "outside");
  const result = filterExhibitionRecords([missing, partial], { start: "2026-12-10", end: "2026-12-20" });
  assert.equal(result.records.length, 0);
  assert.equal(result.unknownDates, 2);
});

test("invalid query ranges and impossible source ranges are explicit, never swapped", () => {
  assert.ok(getExhibitionDateRangeError("2026-12-20", "2026-12-10"));
  assert.ok(getExhibitionDateRangeError("2026-02-30", "2026-12-10"));
  assert.ok(getExhibitionDateRangeError("2026-12", ""));
  const reversed = record({ start: "2026-12-12", end: "2026-12-11" });
  assert.equal(reversed.dateIssue, "reversed");
  assert.equal(reversed.start.value, "2026-12-12");
  assert.equal(reversed.end.value, "2026-12-11");
  assert.equal(reversed.status, "invalid");
  const invalidSource = filterExhibitionRecords([reversed], { start: "2026-12-01", end: "2026-12-31" });
  assert.equal(invalidSource.invalidDates, 1);
  assert.equal(invalidSource.records.length, 0);
  const invalidQuery = filterExhibitionRecords([record()], { start: "2026-12-20", end: "2026-12-10" });
  assert.ok(invalidQuery.rangeError);
  assert.equal(invalidQuery.records.length, 0);
});

test("status uses the selected edition date and only supported day-precision bounds", () => {
  assert.equal(record({ end: "2026-12-24" }).status, "closing");
  assert.equal(record({ end: "2026-12-25" }).status, "open");
  assert.equal(record({ end: ASOF }).status, "closing");
  assert.equal(record({ end: "2026-12-16" }).status, "closed");
  assert.equal(record({ start: "2026-12-18", end: null }).status, "upcoming");
  assert.equal(record({ end: null }).status, "unknown");
  assert.equal(record({ start: null }).status, "unknown");
  assert.equal(record({ start: "2026-12", start_precision: "month" }).status, "unknown");
  const item = record();
  assert.equal(getExhibitionStatus(item.start, item.end, "not-a-day"), "unknown");
});

test("all four collected buckets and fairs are gathered, deduplicating stable IDs only", () => {
  const same = event();
  const result = collectExhibitionRecords([{ edition: KR, page: page({
    open_now: [same], opened: [same, event({ id: "opened" })],
    upcoming: [event({ id: "upcoming" })], closing: [same, event({ id: "closing" })],
  }, [event({ id: "one", type: "fair_edition", kind: "fair" }), event({ id: "biennial", type: "biennial_edition" })]) }], ASOF);
  assert.equal(result.length, 6);
  assert.equal(result.filter((item: any) => item.sourceId === "one").length, 2);
  assert.ok(result.some((item: any) => item.id === "exhibition:id:one"));
  assert.ok(result.some((item: any) => item.id === "fair:id:one"));
  assert.ok(result.some((item: any) => item.kind === "biennial"));
  assert.equal(result.filter((item: any) => item.title === same.title).length, 6);
});

test("the same title or source URL never merges distinct or unidentified events", () => {
  const result = collectExhibitionRecords([{ edition: KR, page: page({ open_now: [
    event({ id: "first" }), event({ id: "second" }), event({ id: null }), event({ id: null }),
  ] }) }], ASOF);
  assert.equal(result.length, 4);
  assert.equal(new Set(result.map((item: any) => item.id)).size, 4);
});

test("cross-region duplicates retain regional membership and available source timestamps", () => {
  const result = collectExhibitionRecords([
    { edition: KR, page: page({ open_now: [event({ checked_at: "2026-12-17T00:10:00Z" })] }) },
    { edition: JP, page: page({ closing: [event({ url: "https://example.org/ja/one", source_published_at: "2026-12-01T09:00:00+09:00" })] }) },
  ], ASOF, "2026-12-17T09:07:45+09:00");
  assert.equal(result.length, 1);
  assert.deepEqual(result[0].regions.map((item: any) => item.code), ["KR", "JP"]);
  assert.deepEqual(result[0].sourceUrls, ["https://example.org/exhibitions/one", "https://example.org/ja/one"]);
  assert.ok(result[0].timestamps.some((item: any) => item.field === "checked_at" && item.scope === "event" && item.value === "2026-12-17T00:10:00Z"));
  assert.ok(result[0].timestamps.some((item: any) => item.field === "source_published_at"));
  assert.equal(result[0].timestamps.filter((item: any) => item.scope === "site").length, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(result)), result);
});

test("missing country and city are not inferred from edition, organizer, or event name", () => {
  const item = record({ country: null, city: null, venue: "Tokyo Organizer" });
  assert.equal(item.country, null);
  assert.equal(item.city, null);
  assert.equal(item.venue, "Tokyo Organizer");
  assert.equal(item.venueBasis, "organizer_or_source");
  assert.equal(filterExhibitionRecords([item], { country: "JP" }).records.length, 0);
  assert.equal(filterExhibitionRecords([item], { country: null, city: null }).records.length, 1);
});

test("region, country, city, name, kind, and status filters intersect", () => {
  const result = collectExhibitionRecords([
    { edition: KR, page: page({ open_now: [event({ end: "2026-12-20" }), event({ id: "busan", city: "Busan" })] }) },
    { edition: JP, page: page({ upcoming: [event({ id: "japan", city: "Tokyo", country: "JP", start: "2026-12-19" })] }) },
  ], ASOF);
  const filtered = filterExhibitionRecords(result, { region: "KR", country: "KR", city: "Seoul", query: "ＡＲＴＩＳＴ source", kind: "exhibition", status: "open" });
  assert.equal(filtered.records.length, 1);
  assert.equal(filtered.records[0].sourceId, "one");
  assert.equal(filtered.records[0].status, "closing");
  assert.equal(filterExhibitionRecords(result, { region: "JP", status: "upcoming" }).records.length, 1);
  assert.equal(filterExhibitionRecords(result, { city: "Tokyo", country: "KR" }).records.length, 0);
  assert.equal(filterExhibitionRecords(result, { kind: "fair" }).records.length, 0);
});

test("source URL text is preserved while non-HTTP and credentialed URLs are not linked", () => {
  const url = "https://example.org/data/../exhibitions/one?lang=ko&view=full";
  assert.deepEqual(record({ url }).sourceUrls, [url]);
  assert.deepEqual(record({ url: "javascript:alert(1)" }).sourceUrls, []);
  assert.deepEqual(record({ url: "https://user:secret@example.org/one" }).sourceUrls, []);
});

test("server rendering exposes honest venue/date metadata, labeled controls, and an empty state", () => {
  const item = record({ country: null, city: null, end: "2026-12", end_precision: "month" });
  const html = renderToStaticMarkup(createElement(ExhibitionExplorer, { records: [item], asof: ASOF })).replace(/<!--.*?-->/g, "");
  assert.match(html, /주최·출처 기관: Source Institution/);
  assert.match(html, /행사장 미확인/);
  assert.match(html, /국가 표기: 미확인 · 도시 표기: 미확인/);
  assert.match(html, /2026-12 \(월 단위 · 일자 미확인\)/);
  assert.match(html, /모든 전시·행사의 목록이 아니며/);
  assert.match(html, /행사별 출처 확인 시각은 제공되지 않았습니다/);
  assert.match(html, /<label[^>]*>조회 시작일 \(포함\)<input type="date"/);
  assert.match(html, /aria-live="polite"/);
  const empty = renderToStaticMarkup(createElement(ExhibitionExplorer, { records: [], asof: ASOF }));
  assert.match(empty, /조건과 일치하는 수집 일정이 없습니다/);
});
