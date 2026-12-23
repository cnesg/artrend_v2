import fs from "node:fs";
import path from "node:path";
import { Catalog, type CatalogData, type CatalogKind, type CatalogRecord, type CatalogStatus } from "@/components/Catalog";

export const metadata = {
  title: "ARTREND 도서관 — 기관·작가·작품 카탈로그",
  description: "기관·작가·작품의 확인된 사실과 원문 출처를 연결하는 수집 진행형 디렉터리입니다.",
};

function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function isKind(value: unknown): value is CatalogKind {
  return value === "institution" || value === "artist" || value === "work";
}

function isRecord(value: unknown): value is CatalogRecord {
  if (!isObject(value)) return false;
  return (
    typeof value.id === "string" && value.id.trim().length > 0 &&
    isKind(value.kind) &&
    typeof value.title === "string" && value.title.trim().length > 0 &&
    typeof value.source_url === "string" &&
    (value.checked_at === null || typeof value.checked_at === "string") &&
    Array.isArray(value.facts) && value.facts.every((fact) =>
      isObject(fact) && typeof fact.label === "string" && typeof fact.value === "string") &&
    Array.isArray(value.relations) && value.relations.every((relation) =>
      isObject(relation) && typeof relation.id === "string" && relation.id.trim().length > 0 &&
      typeof relation.label === "string" && typeof relation.kind === "string") &&
    Array.isArray(value.missing) && value.missing.every((field) => typeof field === "string") &&
    (value.image === null || (isObject(value.image) &&
      typeof value.image.url === "string" && typeof value.image.license === "string" &&
      typeof value.image.credit === "string")) &&
    (value.description === null || typeof value.description === "string") &&
    typeof value.rights_note === "string" &&
    Array.isArray(value.updates) && value.updates.every((update) =>
      isObject(update) && typeof update.title === "string" && typeof update.url === "string" &&
      (update.date === null || typeof update.date === "string"))
  );
}

function loadCatalog(): { data: CatalogData | null; status: CatalogStatus } {
  try {
    // The daily data export lives beside the feeds read by lib/data.ts.
    const value: unknown = JSON.parse(fs.readFileSync(path.join(process.cwd(), "data", "catalog.json"), "utf-8"));
    if (!isObject(value) || typeof value.asof !== "string" || typeof value.source_url !== "string" ||
      !isObject(value.coverage) || value.coverage.complete !== false ||
      ![value.coverage.discovered, value.coverage.collected, value.coverage.pending, value.coverage.failed]
        .every((count) => typeof count === "number" && Number.isSafeInteger(count) && count >= 0) ||
      !Array.isArray(value.records) || !value.records.every(isRecord) ||
      new Set(value.records.map((record) => record.id)).size !== value.records.length) {
      return { data: null, status: "unavailable" };
    }
    return { data: value as CatalogData, status: "ready" };
  } catch (error) {
    const missing = isObject(error) && error.code === "ENOENT";
    return { data: null, status: missing ? "not-collected" : "unavailable" };
  }
}

type SearchParams = { q?: string | string[]; id?: string | string[]; kind?: string | string[] };

export default async function CatalogPage({ searchParams }: { searchParams: Promise<SearchParams> }) {
  const params = await searchParams;
  const { data, status } = loadCatalog();
  return (
    <Catalog
      data={data}
      status={status}
      initialQuery={typeof params.q === "string" ? params.q : ""}
      initialId={typeof params.id === "string" ? params.id : ""}
      initialKind={isKind(params.kind) ? params.kind : "all"}
    />
  );
}
