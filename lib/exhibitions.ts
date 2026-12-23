import { getPage, getSite, type Edition } from "./data";

export type ExhibitionKind = "exhibition" | "fair" | "biennial";
export type ExhibitionStatus = "open" | "upcoming" | "closing" | "closed" | "unknown" | "invalid";
export type ExhibitionDate = {
  value: string | null;
  precision: "day" | "month" | "year" | "unknown";
  sourcePrecision: string | null;
  day: string | null;
  invalid: boolean;
};
export type ExhibitionTimestamp = {
  field: string;
  label: string;
  value: string;
  scope: "event" | "edition" | "site";
};
export type ExhibitionRecord = {
  id: string;
  sourceId: string | null;
  kind: ExhibitionKind;
  title: string;
  regions: { code: string; label: string }[];
  country: string | null;
  city: string | null;
  venue: string | null;
  venueBasis: string | null;
  artists: string[];
  start: ExhibitionDate;
  end: ExhibitionDate;
  dateIssue: "invalid_start" | "invalid_end" | "reversed" | null;
  status: ExhibitionStatus;
  sourceUrls: string[];
  timestamps: ExhibitionTimestamp[];
};
export type ExhibitionPage = { edition: Edition; page: unknown };

type Row = Record<string, unknown>;

function object(value: unknown): Row {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Row : {};
}

function text(value: unknown): string | null {
  return typeof value === "string" && value.trim() ? value.trim() : null;
}

function exactDay(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

export function normalizeExhibitionDate(value: unknown, precision?: unknown): ExhibitionDate {
  const raw = text(value);
  const sourcePrecision = text(precision);
  const day = raw !== null && exactDay(raw);
  const month = raw !== null && /^\d{4}-(?:0[1-9]|1[0-2])$/.test(raw) && !raw.startsWith("0000");
  const year = raw !== null && /^\d{4}$/.test(raw) && raw !== "0000";
  const inferred = day ? "day" : month ? "month" : year ? "year" : "unknown";
  const declared = sourcePrecision?.toLowerCase();
  const resolved = declared === undefined ? inferred : declared === "day" || declared === "month" || declared === "year" ? declared : "unknown";
  const malformedIso = raw !== null && /^\d{4}(?:-\d{2}){0,2}$/.test(raw) && inferred === "unknown";
  return {
    value: raw,
    precision: resolved,
    sourcePrecision,
    day: day && resolved === "day" ? raw : null,
    invalid: malformedIso || (raw !== null && resolved === "day" && !day),
  };
}

function dateIssue(start: ExhibitionDate, end: ExhibitionDate): ExhibitionRecord["dateIssue"] {
  if (start.invalid) return "invalid_start";
  if (end.invalid) return "invalid_end";
  return start.day && end.day && start.day > end.day ? "reversed" : null;
}

export function getExhibitionStatus(start: ExhibitionDate, end: ExhibitionDate, asof: string): ExhibitionStatus {
  if (dateIssue(start, end)) return "invalid";
  if (!exactDay(asof)) return "unknown";
  if (start.day && start.day > asof) return "upcoming";
  if (end.day && end.day < asof) return "closed";
  if (!start.day || !end.day) return "unknown";
  const remaining = (Date.parse(`${end.day}T00:00:00Z`) - Date.parse(`${asof}T00:00:00Z`)) / 86400000;
  return remaining <= 7 ? "closing" : "open";
}

function sourceUrl(value: unknown): string | null {
  const raw = text(value);
  if (!raw || !/^https?:\/\//i.test(raw) || /[\u0000-\u0020\u007f]/.test(raw)) return null;
  try {
    const url = new URL(raw);
    return (url.protocol === "https:" || url.protocol === "http:") && url.hostname && !url.username && !url.password ? raw : null;
  } catch {
    return null;
  }
}

const TIMESTAMP_LABELS: Record<string, string> = {
  source_date: "출처 기준일",
  source_published_at: "출처 게시 시각",
  published_at: "게시 시각",
  source_updated_at: "출처 수정 시각",
  updated_at: "기록 수정 시각",
  source_checked_at: "출처 확인 시각",
  checked_at: "확인 시각",
  last_checked_at: "최근 확인 시각",
  collected_at: "수집 시각",
  fetched_at: "가져온 시각",
  generated_at: "자료 생성 시각",
};

function timestamps(row: Row, scope: ExhibitionTimestamp["scope"]): ExhibitionTimestamp[] {
  return Object.entries(TIMESTAMP_LABELS).flatMap(([field, label]) => {
    const value = text(row[field]);
    return value ? [{ field, label, value, scope }] : [];
  });
}

function kindOf(row: Row, fair: boolean): ExhibitionKind {
  if (row.type === "biennial_edition") return "biennial";
  if (row.type === "fair_edition" || row.kind === "fair") return "fair";
  return fair && !text(row.type) ? "fair" : "exhibition";
}

/** Only explicit source IDs establish identity; absent IDs remain separate observations. */
export function collectExhibitionRecords(pages: ExhibitionPage[], asof: string, generatedAt: string | null = null): ExhibitionRecord[] {
  const records = new Map<string, ExhibitionRecord>();
  for (const { edition, page: rawPage } of pages) {
    const page = object(rawPage);
    const all = object(object(page.exhibitions).all);
    const groups: [string, unknown, boolean][] = [
      ["open_now", all.open_now, false],
      ["opened", all.opened, false],
      ["upcoming", all.upcoming, false],
      ["closing", all.closing, false],
      ["fairs", page.fairs, true],
    ];
    for (const [group, rows, fair] of groups) {
      if (!Array.isArray(rows)) continue;
      rows.forEach((raw, index) => {
        if (raw === null || typeof raw !== "object" || Array.isArray(raw)) return;
        const row = object(raw);
        const kind = kindOf(row, fair);
        const sourceId = text(row.id);
        const id = sourceId
          ? `${kind}:id:${sourceId}`
          : `${kind}:observation:${encodeURIComponent(edition.code)}:${group}:${index}`;
        const start = normalizeExhibitionDate(row.start, row.start_precision);
        const end = normalizeExhibitionDate(row.end, row.end_precision);
        const urls = [row.url, row.official_url, row.source_url].map(sourceUrl).filter((url): url is string => url !== null);
        const times = [...timestamps(row, "event"), ...timestamps(page, "edition")];
        if (generatedAt) times.push({ field: "generated_at", label: "자료 생성 시각", value: generatedAt, scope: "site" });
        const record: ExhibitionRecord = {
          id,
          sourceId,
          kind,
          title: text(row.title) || "제목 미제공",
          regions: [{ code: edition.code, label: edition.ko }],
          country: text(row.country),
          city: text(row.city),
          venue: text(row.venue),
          venueBasis: text(row.venue_basis),
          artists: Array.isArray(row.artists) ? row.artists.map(text).filter((name): name is string => name !== null) : [],
          start,
          end,
          dateIssue: dateIssue(start, end),
          status: getExhibitionStatus(start, end, asof),
          sourceUrls: [...new Set(urls)],
          timestamps: times,
        };
        const existing = records.get(id);
        if (!existing) {
          records.set(id, record);
          return;
        }
        if (!existing.regions.some((region) => region.code === edition.code)) existing.regions.push(record.regions[0]);
        existing.sourceUrls = [...new Set([...existing.sourceUrls, ...record.sourceUrls])];
        existing.artists = [...new Set([...existing.artists, ...record.artists])];
        for (const time of record.timestamps) {
          if (!existing.timestamps.some((item) => item.field === time.field && item.scope === time.scope && item.value === time.value)) {
            existing.timestamps.push(time);
          }
        }
      });
    }
  }
  return [...records.values()];
}

/** Server-only loader. Client components must import the record types with `import type`. */
export function getExhibitionRecords(date?: string): ExhibitionRecord[] {
  const site = getSite();
  const asof = date ?? site.asof;
  if (!exactDay(asof) || !site.dates.includes(asof)) throw new Error("수집된 발행일이 아닙니다.");
  return collectExhibitionRecords(
    site.editions.map((edition) => ({ edition, page: getPage(edition.code, asof) })),
    asof,
    // site.generated_at describes the latest feed, not an archived edition's check time.
    asof === site.asof ? site.generated_at : null,
  );
}
