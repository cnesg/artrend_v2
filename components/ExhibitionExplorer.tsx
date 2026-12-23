"use client";

import { useId, useMemo, useState } from "react";
import type { ExhibitionDate, ExhibitionKind, ExhibitionRecord, ExhibitionStatus } from "@/lib/exhibitions";

export type ExhibitionExplorerProps = { records: ExhibitionRecord[]; asof: string };
export type ExhibitionFilters = {
  query?: string;
  region?: string;
  country?: string | null;
  city?: string | null;
  kind?: ExhibitionKind | "all";
  status?: ExhibitionStatus | "all";
  start?: string;
  end?: string;
};

const KIND_LABEL: Record<ExhibitionKind, string> = { exhibition: "전시", fair: "아트페어", biennial: "비엔날레·트리엔날레" };
const STATUS_LABEL: Record<ExhibitionStatus, string> = {
  open: "진행 중", upcoming: "개막 예정", closing: "종료 임박", closed: "종료", unknown: "일정 확인 필요", invalid: "날짜 오류",
};
const ISSUE_LABEL = {
  invalid_start: "시작일 값이 유효한 날짜가 아닙니다.",
  invalid_end: "종료일 값이 유효한 날짜가 아닙니다.",
  reversed: "종료일이 시작일보다 빠릅니다.",
};

function exactFilterDay(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(date.getTime()) && date.toISOString().slice(0, 10) === value;
}

export function getExhibitionDateRangeError(start = "", end = ""): string | null {
  if ((start && !exactFilterDay(start)) || (end && !exactFilterDay(end))) return "날짜를 연-월-일 형식의 유효한 날짜로 입력해 주세요.";
  return start && end && start > end ? "조회 시작일은 조회 종료일보다 늦을 수 없습니다." : null;
}

export function exhibitionOverlap(record: ExhibitionRecord, start = "", end = ""): "match" | "outside" | "unknown" | "invalid" {
  if (!start && !end) return "match";
  if (getExhibitionDateRangeError(start, end) || record.dateIssue) return "invalid";
  if ((start && record.end.day && record.end.day < start) || (end && record.start.day && record.start.day > end)) return "outside";
  // Missing or month/year-only bounds are not infinite bounds or invented first/last days.
  if (!record.start.day || !record.end.day) return "unknown";
  return "match";
}

function normalized(value: string): string {
  return value.normalize("NFKC").toLocaleLowerCase("ko-KR");
}

export function filterExhibitionRecords(records: ExhibitionRecord[], filters: ExhibitionFilters = {}) {
  const rangeError = getExhibitionDateRangeError(filters.start, filters.end);
  const result = { records: [] as ExhibitionRecord[], unknownDates: 0, invalidDates: 0, rangeError };
  if (rangeError) return result;
  const words = normalized(filters.query || "").trim().split(/\s+/).filter(Boolean);
  for (const record of records) {
    if (filters.region && !record.regions.some((region) => region.code === filters.region)) continue;
    if (filters.country !== undefined && record.country !== filters.country) continue;
    if (filters.city !== undefined && record.city !== filters.city) continue;
    if (filters.kind && filters.kind !== "all" && record.kind !== filters.kind) continue;
    if (filters.status && filters.status !== "all") {
      if (filters.status === "open" ? record.status !== "open" && record.status !== "closing" : record.status !== filters.status) continue;
    }
    const names = normalized([record.title, record.venue || "", ...record.artists].join(" "));
    if (!words.every((word) => names.includes(word))) continue;
    const overlap = exhibitionOverlap(record, filters.start, filters.end);
    if (overlap === "unknown") result.unknownDates++;
    else if (overlap === "invalid") result.invalidDates++;
    else if (overlap === "match") result.records.push(record);
  }
  return result;
}

function eventDate(date: ExhibitionDate): string {
  if (!date.value) return "미확인";
  if (date.invalid) return `${date.value} (날짜 오류)`;
  if (date.day) return date.day;
  if (date.precision === "month") return `${date.value} (월 단위 · 일자 미확인)`;
  if (date.precision === "year") return `${date.value} (연도 단위 · 일자 미확인)`;
  return `${date.value} (일자 미확인${date.sourcePrecision ? ` · 원문 정밀도: ${date.sourcePrecision}` : ""})`;
}

function timestamp(value: string): string {
  if (/(?:Z|[+-]00:?00)$/i.test(value) && !Number.isNaN(Date.parse(value))) {
    return `${new Intl.DateTimeFormat("ko-KR", {
      timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
    }).format(new Date(value))} (한국 표준시)`;
  }
  return value;
}

function locationOptions(records: ExhibitionRecord[], field: "country" | "city"): (string | null)[] {
  return [...new Set(records.map((record) => record[field]))].sort((a, b) => {
    if (a === null) return 1;
    if (b === null) return -1;
    return a.localeCompare(b, "ko");
  });
}

const CONTROL_STYLE = { display: "grid", gap: 4 } as const;

export function ExhibitionExplorer({ records, asof }: ExhibitionExplorerProps) {
  const id = useId();
  const [query, setQuery] = useState("");
  const [region, setRegion] = useState("");
  const [country, setCountry] = useState<string | null | undefined>(undefined);
  const [city, setCity] = useState<string | null | undefined>(undefined);
  const [kind, setKind] = useState<ExhibitionKind | "all">("all");
  const [status, setStatus] = useState<ExhibitionStatus | "all">("all");
  const [start, setStart] = useState("");
  const [end, setEnd] = useState("");
  const regions = useMemo(() => [...new Map(records.flatMap((record) => record.regions).map((item) => [item.code, item])).values()], [records]);
  const regional = useMemo(() => records.filter((record) => !region || record.regions.some((item) => item.code === region)), [records, region]);
  const countries = useMemo(() => locationOptions(regional, "country"), [regional]);
  const cities = useMemo(() => locationOptions(regional.filter((record) => country === undefined || record.country === country), "city"), [regional, country]);
  const result = useMemo(() => filterExhibitionRecords(records, { query, region, country, city, kind, status, start, end }), [records, query, region, country, city, kind, status, start, end]);
  const reset = () => {
    setQuery(""); setRegion(""); setCountry(undefined); setCity(undefined);
    setKind("all"); setStatus("all"); setStart(""); setEnd("");
  };

  return (
    <section aria-labelledby={`${id}-heading`}>
      <div className="section-title">
        <span className="kicker">EXHIBITION EXPLORER</span>
        <h2 id={`${id}-heading`}>날짜와 지역으로 전시·행사 찾기</h2>
        <span className="rule" />
        <span className="aside">수집 기준일 {asof}</span>
      </div>
      <p id={`${id}-coverage`} className="fine">
        이 발행일에 수집된 {records.length}건만 탐색합니다. 모든 전시·행사의 목록이 아니며, 검색 결과가 없다고 해당 지역에 전시가 없는 것은 아닙니다.
        방문 전 공식·원문 출처에서 행사장·운영일·예약 정보를 확인해 주세요.
      </p>
      <p id={`${id}-dates`} className="fine">
        기간은 양 끝 날짜를 포함한 행사 기간의 겹침으로 찾습니다. 시작일과 종료일이 모두 일 단위로 확인된 일정만 기간 검색에 포함됩니다.
        월·연도 단위 날짜나 미확인 날짜를 임의로 보완하지 않습니다. 진행 상태는 수집 기준일 기준이며 종료 임박은 7일 이내입니다.
      </p>
      <form onSubmit={(event) => event.preventDefault()} onReset={reset} aria-describedby={`${id}-coverage ${id}-dates`}>
        <fieldset>
          <legend>수집 일정 필터</legend>
          <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(160px, 1fr))", gap: 12, marginBottom: 12 }}>
            <label style={CONTROL_STYLE}>전시·행사·작가·기관 이름
              <input type="search" value={query} onChange={(event) => setQuery(event.target.value)} />
            </label>
            <label style={CONTROL_STYLE}>지역판
              <select value={region} onChange={(event) => { setRegion(event.target.value); setCountry(undefined); setCity(undefined); }}>
                <option value="">모든 지역판</option>
                {regions.map((item) => <option key={item.code} value={item.code}>{item.label}</option>)}
              </select>
            </label>
            <label style={CONTROL_STYLE}>국가 표기
              <select value={country === undefined ? "" : JSON.stringify(country)} onChange={(event) => { setCountry(event.target.value ? JSON.parse(event.target.value) : undefined); setCity(undefined); }}>
                <option value="">모든 국가</option>
                {countries.map((value) => <option key={JSON.stringify(value)} value={JSON.stringify(value)}>{value ?? "국가 미확인"}</option>)}
              </select>
            </label>
            <label style={CONTROL_STYLE}>도시 표기
              <select value={city === undefined ? "" : JSON.stringify(city)} onChange={(event) => setCity(event.target.value ? JSON.parse(event.target.value) : undefined)}>
                <option value="">모든 도시</option>
                {cities.map((value) => <option key={JSON.stringify(value)} value={JSON.stringify(value)}>{value ?? "도시 미확인"}</option>)}
              </select>
            </label>
            <label style={CONTROL_STYLE}>행사 구분
              <select value={kind} onChange={(event) => setKind(event.target.value as ExhibitionKind | "all")}>
                <option value="all">전시·행사 전체</option>
                {Object.entries(KIND_LABEL).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
              </select>
            </label>
            <label style={CONTROL_STYLE}>기준일 진행 상태
              <select value={status} onChange={(event) => setStatus(event.target.value as ExhibitionStatus | "all")}>
                <option value="all">모든 상태</option>
                <option value="open">진행 중 (종료 임박 포함)</option>
                {(["upcoming", "closing", "closed", "unknown", "invalid"] as const).map((value) => <option key={value} value={value}>{STATUS_LABEL[value]}</option>)}
              </select>
            </label>
            <label style={CONTROL_STYLE}>조회 시작일 (포함)
              <input type="date" value={start} onChange={(event) => setStart(event.target.value)} aria-invalid={!!result.rangeError} aria-describedby={`${id}-dates${result.rangeError ? ` ${id}-error` : ""}`} />
            </label>
            <label style={CONTROL_STYLE}>조회 종료일 (포함)
              <input type="date" value={end} onChange={(event) => setEnd(event.target.value)} aria-invalid={!!result.rangeError} aria-describedby={`${id}-dates${result.rangeError ? ` ${id}-error` : ""}`} />
            </label>
          </div>
          <button type="reset">필터 초기화</button>
        </fieldset>
      </form>
      {result.rangeError && <p id={`${id}-error`} role="alert">{result.rangeError}</p>}
      <p role="status" aria-live="polite" aria-atomic="true" className="fine">
        {result.rangeError ? "날짜 범위를 수정하면 결과를 볼 수 있습니다." : `수집 ${records.length}건 중 ${result.records.length}건 표시`}
        {!result.rangeError && (start || end) && ` · 날짜 겹침 미확인 ${result.unknownDates}건, 날짜 오류 ${result.invalidDates}건 제외`}
      </p>
      {!result.rangeError && !result.records.length && <p>조건과 일치하는 수집 일정이 없습니다. 필터를 줄이거나 다른 발행일의 수집 자료를 확인해 주세요.</p>}
      <div className="ex-grid">
        {result.records.map((record) => (
          <article className="ex-card" key={record.id}>
            <div className="ex-body">
              <div className="meta"><span className="tag">{KIND_LABEL[record.kind]}</span><span>{STATUS_LABEL[record.status]}</span></div>
              <h3>{record.title}</h3>
              <p className="fine">지역판: {record.regions.map((item) => item.label).join(" · ")}</p>
              <p>국가 표기: {record.country ?? "미확인"} · 도시 표기: {record.city ?? "미확인"}</p>
              <p>{record.venueBasis === "organizer_or_source" ? "주최·출처 기관" : "장소 표기"}: {record.venue ?? "미확인"}</p>
              {record.venueBasis === "organizer_or_source" && <p className="fine">행사장 미확인 — 기관명을 실제 개최 장소로 단정하지 않습니다.</p>}
              {record.artists.length > 0 && <p>참여 작가 표기: {record.artists.join(", ")}</p>}
              <p>행사 시작일: {record.start.day ? <time dateTime={record.start.day}>{eventDate(record.start)}</time> : eventDate(record.start)}</p>
              <p>행사 종료일: {record.end.day ? <time dateTime={record.end.day}>{eventDate(record.end)}</time> : eventDate(record.end)}</p>
              {record.dateIssue && <p className="ex-why">날짜 오류: {ISSUE_LABEL[record.dateIssue]} 원문 확인이 필요합니다.</p>}
              {record.sourceUrls.length ? (
                <ul style={{ paddingLeft: 18, overflowWrap: "anywhere" }}>
                  {record.sourceUrls.map((url, index) => <li key={url}><a href={url} target="_blank" rel="noopener noreferrer">공식·원문 출처{record.sourceUrls.length > 1 ? ` ${index + 1}` : ""} (새 탭): {url}</a></li>)}
                </ul>
              ) : <p className="fine">공식·원문 URL 미확인</p>}
              <details>
                <summary>출처·확인 시각</summary>
                {!record.timestamps.some((item) => item.scope === "event" && ["checked_at", "last_checked_at", "source_checked_at"].includes(item.field)) && <p className="fine">행사별 출처 확인 시각은 제공되지 않았습니다.</p>}
                {record.timestamps.length > 0 && <ul style={{ paddingLeft: 18 }}>{record.timestamps.map((item, index) => <li key={index} className="fine">{item.scope === "site" ? "사이트" : item.scope === "edition" ? "지역판" : "행사"} {item.label}: {timestamp(item.value)}</li>)}</ul>}
                <p className="fine">자료 생성·수집 시각은 행사 날짜나 최신 재확인을 뜻하지 않습니다.</p>
              </details>
            </div>
          </article>
        ))}
      </div>
    </section>
  );
}
