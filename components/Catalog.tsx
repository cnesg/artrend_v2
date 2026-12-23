"use client";

import Link from "next/link";
import { useEffect, useMemo, useRef, useState, type MouseEvent, type ReactNode } from "react";
import styles from "@/app/catalog/catalog.module.css";

export type CatalogKind = "institution" | "artist" | "work";
export type CatalogStatus = "ready" | "not-collected" | "unavailable";
export type CatalogRecord = {
  id: string;
  kind: CatalogKind;
  title: string;
  source_url: string;
  checked_at: string | null;
  facts: { label: string; value: string }[];
  relations: { id: string; label: string; kind: string }[];
  missing: string[];
  image: null | { url: string; license: string; credit: string };
  description: string | null;
  rights_note: string;
  updates: { title: string; url: string; date: string | null }[];
};
export type CatalogData = {
  asof: string;
  source_url: string;
  coverage: { discovered: number; collected: number; pending: number; failed: number; complete: false };
  records: CatalogRecord[];
};
export type CatalogProps = {
  data: CatalogData | null;
  status?: CatalogStatus;
  initialQuery?: string;
  initialId?: string;
  initialKind?: CatalogKind | "all";
};

const KINDS: { value: CatalogKind | "all"; label: string }[] = [
  { value: "all", label: "전체" },
  { value: "institution", label: "기관" },
  { value: "artist", label: "작가" },
  { value: "work", label: "작품" },
];
const KIND_LABEL: Record<CatalogKind, string> = { institution: "기관", artist: "작가", work: "작품" };
const EMPTY_RECORDS: CatalogRecord[] = [];
const MISSING_LABEL: Record<string, string> = {
  official_url: "공식 홈페이지", location: "위치", current_exhibitions: "현재 전시",
  upcoming_exhibitions: "예정 전시", collection_focus: "소장 분야", featured_artists: "주요 작가",
  birth_date: "출생일", death_date: "사망일 또는 생존 여부", working_themes: "작업 주제",
  techniques: "작업 기법", representative_works: "대표작 선정 근거", exhibition_history: "전시 이력",
  award_history: "수상 이력", date: "제작연도", material: "재료", type: "작품 유형",
  dimensions: "크기", external_url: "소장기관 작품 페이지", creator: "제작자", holder: "소장처",
  rights_permission: "재사용 허가", image: "재사용 가능한 이미지", description: "재사용 가능한 해설",
  updates: "출처가 확인된 업데이트", refresh_failed: "최신 재확인 실패",
  collection_inventory: "기관 전체 작품 목록 탐색 완료 여부",
};

function safeHttpUrl(value: string): string | null {
  const text = value.trim();
  if (!/^https?:\/\//i.test(text) || /[\u0000-\u0020\u007f]/.test(text)) return null;
  try {
    const url = new URL(text);
    return (url.protocol === "https:" || url.protocol === "http:") && url.hostname && !url.username && !url.password
      ? url.href : null;
  } catch {
    return null;
  }
}

function recognizedImageLicense(value: string): boolean {
  const text = value.trim().replace(/\s+/g, " ");
  if (/^(?:CC0(?: 1\.0(?: Universal)?)?|Public Domain(?: Mark(?: 1\.0)?)?|퍼블릭 도메인)$/i.test(text)) return true;
  if (/^CC[ -]BY(?:[ -]SA)?(?: (?:1\.0|2\.0|2\.5|3\.0|4\.0))?$/i.test(text)) return true;
  const href = safeHttpUrl(text);
  if (!href) return false;
  const url = new URL(href);
  return /^(?:www\.)?creativecommons\.org$/i.test(url.hostname) && (
    /^\/publicdomain\/(?:zero|mark)\/1\.0(?:\/(?:deed\.[a-z_-]+|legalcode)?)?$/i.test(url.pathname) ||
    /^\/licenses\/by(?:-sa)?\/(?:1\.0|2\.0|2\.5|3\.0|4\.0)(?:\/(?:deed\.[a-z_-]+|legalcode)?)?$/i.test(url.pathname)
  );
}

function ExternalLink({ href, children }: { href: string; children: ReactNode }) {
  return <a href={href} target="_blank" rel="noopener noreferrer">{children}<span className={styles.srOnly}> (새 탭)</span></a>;
}

function displayDate(value: string): string {
  if (/^\d{4}-\d{2}-\d{2}$/.test(value)) return value.replace(/-/g, ".");
  if (/Z$/i.test(value) && !Number.isNaN(Date.parse(value))) {
    return `${new Intl.DateTimeFormat("ko-KR", {
      timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
    }).format(new Date(value))} (한국 표준시)`;
  }
  return value;
}

function catalogHref(query: string, kind: CatalogKind | "all", id = ""): string {
  const params = new URLSearchParams();
  if (query) params.set("q", query);
  if (kind !== "all") params.set("kind", kind);
  if (id) params.set("id", id);
  return `/catalog${params.size ? `?${params}` : ""}${id ? "#catalog-detail" : ""}`;
}

function normalize(value: string): string {
  return value.normalize("NFKC").toLocaleLowerCase("ko-KR");
}

export function Catalog({ data, status = data ? "ready" : "not-collected", initialQuery = "", initialId = "", initialKind = "all" }: CatalogProps) {
  const [query, setQuery] = useState(initialQuery);
  const [kind, setKind] = useState<CatalogKind | "all">(initialKind);
  const [selectedId, setSelectedId] = useState(initialId);
  const detailHeading = useRef<HTMLHeadingElement>(null);
  const resultsHeading = useRef<HTMLHeadingElement>(null);
  const records = data?.records ?? EMPTY_RECORDS;
  const recordsById = useMemo(() => new Map(records.map((record) => [record.id, record])), [records]);
  const selected = recordsById.get(selectedId);
  const counts = useMemo(() => {
    const result = { all: records.length, institution: 0, artist: 0, work: 0 };
    records.forEach((record) => result[record.kind]++);
    return result;
  }, [records]);
  const searchable = useMemo(() => records.map((record) => ({
    record,
    text: normalize([record.title, KIND_LABEL[record.kind], ...record.facts.flatMap((fact) => [fact.label, fact.value]),
      ...record.relations.map((relation) => relation.label), record.description || ""].join(" ")),
  })), [records]);
  const visible = useMemo(() => {
    const words = normalize(query).trim().split(/\s+/).filter(Boolean);
    return searchable.filter(({ record, text }) => (kind === "all" || record.kind === kind) && words.every((word) => text.includes(word)))
      .map(({ record }) => record);
  }, [searchable, query, kind]);
  const related = useMemo(() => {
    if (!selected) return [];
    const links = new Map(selected.relations.filter((relation) => relation.id !== selected.id).map((relation) => [relation.id, relation]));
    // Reverse only explicit ID relationships; matching names never imply identity.
    records.forEach((record) => {
      if (record.id !== selected.id && record.relations.some((relation) => relation.id === selected.id) && !links.has(record.id)) {
        links.set(record.id, { id: record.id, label: record.title, kind: record.kind });
      }
    });
    return Array.from(links.values());
  }, [records, selected]);

  useEffect(() => {
    const syncFromLocation = () => {
      const params = new URLSearchParams(window.location.search);
      const nextKind = params.get("kind");
      setQuery(params.get("q") || "");
      setSelectedId(params.get("id") || "");
      setKind(nextKind === "institution" || nextKind === "artist" || nextKind === "work" ? nextKind : "all");
    };
    window.addEventListener("popstate", syncFromLocation);
    return () => window.removeEventListener("popstate", syncFromLocation);
  }, []);

  useEffect(() => {
    setQuery(initialQuery);
    setSelectedId(initialId);
    setKind(initialKind);
  }, [initialQuery, initialId, initialKind]);

  useEffect(() => {
    if (selectedId) {
      detailHeading.current?.focus({ preventScroll: true });
      detailHeading.current?.scrollIntoView({ block: "start" });
    }
  }, [selectedId]);

  const changeQuery = (value: string) => {
    setQuery(value);
    window.history.replaceState(null, "", catalogHref(value, kind, selectedId));
  };
  const changeKind = (value: CatalogKind | "all") => {
    setKind(value);
    window.history.replaceState(null, "", catalogHref(query, value, selectedId));
  };
  const navigate = (event: MouseEvent<HTMLAnchorElement>, id: string) => {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    setSelectedId(id);
    window.history.pushState(null, "", catalogHref(query, kind, id));
    if (!id) requestAnimationFrame(() => resultsHeading.current?.focus());
  };
  const reset = () => {
    setQuery("");
    setKind("all");
    window.history.replaceState(null, "", catalogHref("", "all", selectedId));
  };
  const catalogSource = data && safeHttpUrl(data.source_url);
  const recordSource = selected && safeHttpUrl(selected.source_url);
  const externalFacts = selected?.facts.flatMap((fact) => {
    const href = safeHttpUrl(fact.value);
    return href ? [{ ...fact, href }] : [];
  }) ?? [];
  const imageUrl = selected?.image && recognizedImageLicense(selected.image.license) && selected.image.credit.trim()
    ? safeHttpUrl(selected.image.url) : null;
  const updates = selected?.updates.flatMap((update) => {
    const href = safeHttpUrl(update.url);
    return href ? [{ ...update, href }] : [];
  }) ?? [];

  return (
    <main className={styles.page}>
      <a href="#catalog-search" className={styles.skipLink}>자료 검색으로 건너뛰기</a>
      <nav className={styles.masthead} aria-label="도서관 탐색">
        <Link href="/" className={styles.brand}>.artrend</Link>
        <Link href="/">매거진으로 돌아가기 <span aria-hidden="true">↗</span></Link>
      </nav>
      <header className={styles.intro}>
        <p className={styles.eyebrow}>ARTREND CATALOG · REFERENCE</p>
        <h1>미술 도서관</h1>
        <p className={styles.lead}>기관에서 작품으로, 작품에서 작가로.<br />확인된 사실과 그 출처를 연결합니다.</p>
        <p className={styles.note}>뉴스 날짜가 아닌 메타데이터 확인 시점을 표시합니다. 수집되지 않은 정보는 추정해 채우지 않습니다.</p>
      </header>

      <section className={styles.coverage} aria-labelledby="catalog-coverage-title">
        <div className={styles.coverageHead}>
          <h2 id="catalog-coverage-title">수집 현황</h2>
          <strong>Google 전체 수집 완료 아님</strong>
        </div>
        <dl className={styles.metrics}>
          {([ ["discovered", "발견 항목"], ["collected", "수집 항목"], ["pending", "수집 대기"], ["failed", "수집 실패"] ] as const).map(([key, label]) => (
            <div key={key}><dt>{label}</dt><dd>{data ? <>{data.coverage[key].toLocaleString("ko-KR")}<span>건</span></> : "미집계"}</dd></div>
          ))}
        </dl>
        <div className={styles.coverageFoot}>
          <p>발견된 항목 범위의 집계이며 Google 전체 자료 수가 아닙니다. 수집된 기록에도 미확인 필드가 있을 수 있습니다.</p>
          <p>{data?.asof ? <>자료 기준 <time dateTime={data.asof}>{displayDate(data.asof)}</time></> : "자료 기준 시점 미제공"}
            {catalogSource && <> · <ExternalLink href={catalogSource}>수집 출처</ExternalLink></>}</p>
        </div>
      </section>

      <form className={styles.controls} action="/catalog" role="search" aria-label="카탈로그 검색" onSubmit={(event) => event.preventDefault()}>
        <label htmlFor="catalog-search" className={styles.searchLabel}>이름·작품명·확인된 사실 검색</label>
        <div className={styles.searchRow}>
          <input id="catalog-search" name="q" type="search" value={query} onChange={(event) => changeQuery(event.target.value)} placeholder="작가, 기관 또는 작품의 이름" autoComplete="off" spellCheck={false} aria-controls="catalog-results" />
          <button type="submit">검색</button>
        </div>
        <fieldset className={styles.filters}>
          <legend>자료 유형</legend>
          {KINDS.map((option) => (
            <label key={option.value} className={kind === option.value ? styles.activeFilter : ""}>
              <input type="radio" name="kind" value={option.value} checked={kind === option.value} onChange={() => changeKind(option.value)} aria-controls="catalog-results" />
              <span>{option.label}{data && <small>{counts[option.value].toLocaleString("ko-KR")}</small>}</span>
            </label>
          ))}
        </fieldset>
      </form>

      <div className={selectedId ? styles.browserWithDetail : styles.browser}>
        <section className={styles.directory} aria-labelledby="catalog-results-title">
          <div className={styles.resultsHead}>
            <h2 id="catalog-results-title" ref={resultsHeading} tabIndex={-1}>수집된 자료</h2>
            {(query || kind !== "all") && <button type="button" onClick={reset}>검색 초기화</button>}
          </div>
          <p className={styles.resultCount} role="status" aria-live="polite" aria-atomic="true">{status === "ready" ? `${visible.length.toLocaleString("ko-KR")}건 표시 · 현재 파일의 ${records.length.toLocaleString("ko-KR")}건에서 검색` : "수집 파일을 확인할 수 없어 검색 결과를 표시하지 않습니다."}</p>
          <div id="catalog-results">
            {status !== "ready" ? (
              <div className={styles.empty}>
                <h3>{status === "unavailable" ? "수집 자료를 읽지 못했습니다" : "아직 수집된 카탈로그 자료가 없습니다"}</h3>
                <p>{status === "unavailable" ? "수집 파일이 읽을 수 있는 카탈로그 형식인지 확인이 필요합니다. 확인되지 않은 정보를 대신 표시하지 않습니다." : "수집 파일이 아직 제공되지 않았습니다. 기관·작가·작품 정보는 자료가 수집된 뒤 표시됩니다."}</p>
              </div>
            ) : visible.length === 0 ? (
              <div className={styles.empty}>
                <h3>{records.length ? "조건에 맞는 수집 자료가 없습니다" : "현재 수집된 기록이 없습니다"}</h3>
                <p>{records.length ? "검색어 또는 자료 유형을 바꿔 보세요. 검색 결과가 없다고 Google에 해당 자료가 없는 것은 아닙니다." : "위의 수집 대기·실패 집계를 확인하세요. 기록이 없다고 해당 기관·작가·작품이 존재하지 않는다는 뜻은 아닙니다."}</p>
              </div>
            ) : (
              <ul className={styles.cards}>
                {visible.map((record) => (
                  <li key={record.id}>
                    <article className={selectedId === record.id ? styles.selectedCard : styles.card}>
                      <span className={styles.kind}>{KIND_LABEL[record.kind]}</span>
                      <h3><a href={catalogHref(query, kind, record.id)} onClick={(event) => navigate(event, record.id)} aria-current={selectedId === record.id ? "true" : undefined}>{record.title}<span aria-hidden="true"> ↗</span></a></h3>
                      {record.facts.length > 0 && <dl className={styles.cardFacts}>{record.facts.slice(0, 2).map((fact, index) => <div key={index}><dt>{fact.label}</dt><dd>{fact.value}</dd></div>)}</dl>}
                      <p className={styles.checked}>{record.checked_at ? <>확인 <time dateTime={record.checked_at}>{displayDate(record.checked_at)}</time></> : "확인 시점 미제공"}</p>
                    </article>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </section>

        {selectedId && (
          <section id="catalog-detail" className={styles.detail} aria-labelledby="catalog-detail-title">
            <a className={styles.backLink} href={catalogHref(query, kind)} onClick={(event) => navigate(event, "")}>목록만 보기 <span aria-hidden="true">×</span></a>
            {!selected ? (
              <>
                <h2 id="catalog-detail-title" ref={detailHeading} tabIndex={-1}>상세 자료를 찾지 못했습니다</h2>
                <p>이 식별자는 현재 수집 파일에 없습니다. 상세 수집이 대기 중이거나 기록이 변경되었을 수 있습니다.</p>
              </>
            ) : (
              <>
                <span className={styles.kind}>{KIND_LABEL[selected.kind]}</span>
                <h2 id="catalog-detail-title" ref={detailHeading} tabIndex={-1}>{selected.title}</h2>
                <p className={styles.checked}>{selected.checked_at ? <>메타데이터 확인 시점 <time dateTime={selected.checked_at}>{displayDate(selected.checked_at)}</time></> : "메타데이터 확인 시점 미제공"} · 뉴스 발생일 아님</p>
                {imageUrl && selected.image ? (
                  <figure className={styles.figure}>
                    <ExternalLink href={imageUrl}><img src={imageUrl} alt={selected.title} loading="lazy" referrerPolicy="no-referrer" /></ExternalLink>
                    <figcaption>이미지 제공·표기: {selected.image.credit}<br />라이선스: {safeHttpUrl(selected.image.license) ? <ExternalLink href={safeHttpUrl(selected.image.license)!}>{selected.image.license}</ExternalLink> : selected.image.license}</figcaption>
                  </figure>
                ) : <p className={styles.imageNote}>명시된 재사용 라이선스·출처 표기·안전한 주소가 확인된 이미지만 표시합니다. 이 기록에는 표시 가능한 이미지가 없습니다.</p>}
                {selected.description?.trim() && <div className={styles.description}><h3>제공된 설명</h3><p>{selected.description}</p></div>}

                <div className={styles.detailSection}>
                  <h3>확인된 사실</h3>
                  {selected.facts.length ? <dl className={styles.facts}>{selected.facts.map((fact, index) => <div key={index}><dt>{fact.label}</dt><dd>{safeHttpUrl(fact.value) ? <ExternalLink href={safeHttpUrl(fact.value)!}>{fact.value}</ExternalLink> : fact.value}</dd></div>)}</dl> : <p className={styles.note}>별도로 수집된 사실 항목이 없습니다. 이름만으로 이력이나 속성을 추정하지 않습니다.</p>}
                </div>

                <div className={styles.detailSection}>
                  <h3>원문·공식 링크</h3>
                  <ul className={styles.linkList}>
                    <li>{recordSource ? <ExternalLink href={recordSource}>수집 원문에서 확인 <span aria-hidden="true">↗</span></ExternalLink> : "안전한 원문 링크가 제공되지 않았습니다."}</li>
                    {externalFacts.map((fact, index) => <li key={index}><ExternalLink href={fact.href}>{fact.label} · {new URL(fact.href).hostname} <span aria-hidden="true">↗</span></ExternalLink></li>)}
                  </ul>
                  {!externalFacts.length && <p className={styles.note}>별도로 수집된 공식·외부 링크가 없습니다.</p>}
                </div>

                <div className={styles.detailSection}>
                  <h3>기관·작품·작가 연결</h3>
                  {related.length ? <ul className={styles.relations}>{related.map((relation) => {
                    const target = recordsById.get(relation.id);
                    const label = target ? KIND_LABEL[target.kind] : KINDS.find((option) => option.value !== "all" && option.value === relation.kind)?.label || "연결 자료";
                    return <li key={relation.id}><span className={styles.kind}>{label}</span>{target ? <a href={catalogHref(query, kind, target.id)} onClick={(event) => navigate(event, target.id)}>{target.title} <span aria-hidden="true">→</span></a> : <span>{relation.label}<small>상세 수집 대기</small></span>}</li>;
                  })}</ul> : <p className={styles.note}>출처로 확인된 연결 관계가 아직 수집되지 않았습니다.</p>}
                </div>

                <div className={styles.detailSection}>
                  <h3>누락·미확인 항목</h3>
                  {selected.missing.length ? <ul className={styles.missing}>{selected.missing.map((field, index) => <li key={index}>{MISSING_LABEL[field] || field}</li>)}</ul> : <p className={styles.note}>별도 목록이 제공되지 않았습니다. 모든 정보가 수집되었다는 뜻은 아닙니다.</p>}
                </div>

                <div className={styles.detailSection}>
                  <h3>출처로 확인된 업데이트</h3>
                  {updates.length ? <ul className={styles.updates}>{updates.map((update, index) => <li key={index}><ExternalLink href={update.href}>{update.title}</ExternalLink><span>{update.date ? <>발표일 <time dateTime={update.date}>{displayDate(update.date)}</time></> : "발표일 미확인"}</span></li>)}</ul> : <p className={styles.note}>출처로 확인된 업데이트가 아직 수집되지 않았습니다. 소식이 없다는 뜻은 아닙니다.</p>}
                </div>

                <div className={styles.rights}>
                  <h3>이용·권리 제한</h3>
                  {selected.rights_note.trim() && <p>{selected.rights_note}</p>}
                  <p>메타데이터 수집은 이미지·본문의 재사용 허락을 뜻하지 않습니다. 원문 및 개별 라이선스 조건을 확인하세요. 설명은 이용이 허용되어 제공된 경우에만 표시하며, 권리가 불명확한 이미지나 미리보기 이미지를 대신 사용하지 않습니다.</p>
                </div>
              </>
            )}
          </section>
        )}
      </div>
      <footer className={styles.footer}>ARTREND · 확인된 사실만, 확인한 출처와 함께.</footer>
    </main>
  );
}
