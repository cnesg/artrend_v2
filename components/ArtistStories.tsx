"use client";

import { useCallback, useEffect, useState } from "react";

// Instagram-story style artist viewer: a row of rings; tapping one opens a full-screen card that says why the name is up,
// with the official exhibition images and public-collection works (shown from their source URLs, internal preview only).
// Any link to "#artist-<n>" on the page opens the same viewer.

type Show = { title: string; venue: string; city?: string; start?: string; end?: string; url?: string; image?: string | null; status: string };
type Work = { title: string; date?: string; url?: string; image: string; holder?: string; first_seen_at?: string | null };
type Press = { title: string; url: string; outlet: string; date: string; source_kind?: string | null; n_outlets?: number; excerpt?: string | null };
type Career = { year: string; kind: string; title: string; venue?: string | null; url?: string | null };
type Residency = {
  event_id: string;
  title: string;
  type: string;
  role: string;
  start: string | null;
  end: string | null;
  start_precision?: string | null;
  end_precision?: string | null;
  country?: string | null;
  city?: string | null;
  venue: string | null;
  venue_basis: "venue" | "organizer" | null;
  url: string | null;
  source_id: string | null;
  source: string | null;
  source_kind: string | null;
};
type ResidencyCoverage = { asof: string; total: number; returned: number; limit: number; truncated: boolean; undated: number; scope: string; order: string };
type Selection = {
  basis: "ranked_channels" | "editorial_exhibition";
  reason: string;
  asof: string;
  window: { exhibitions: { start: string; end: string }; press: { start: string; end: string } };
  counts: { exhibition_sources: number | null; press_outlets: number | null; channels: number | null };
  score?: number;
};
type ReasonEvidence = { kind: "exhibition" | "press"; title: string; url: string | null; date: string | null; venue?: string; outlet?: string };
export type Artist = {
  name: string;
  entity_id?: string | null;
  catalog_id?: string | null;
  cats?: string[];
  where?: string;
  image?: string | null;
  summary?: string[];
  shows?: Show[];
  works?: Work[];
  press?: Press[];
  why?: [string, string];
  profile?: string | null;
  record?: string | null;
  career?: Career[];
  residencies?: Residency[];
  residencies_coverage?: ResidencyCoverage;
  selection?: Selection;
  reason_evidence?: ReasonEvidence[];
};

const SWATCH = ["#c8371f", "#1f2f4a", "#2f4a3a", "#6b2a3a", "#d9a441", "#3c3c3c", "#8aa1b1"];
function swatch(seed: string) {
  let h = 0;
  for (const ch of seed) h = (h * 31 + ch.charCodeAt(0)) >>> 0;
  return SWATCH[h % SWATCH.length];
}
function initials(name: string) {
  const t = name.trim();
  if (/^[\u3131-\uD79D]/.test(t)) return t.slice(0, 1);
  return t
    .split(/\s+/)
    .map((w) => w[0])
    .join("")
    .slice(0, 2)
    .toUpperCase();
}
function sourceDate(value?: string | null) {
  if (!value) return "자료 없음";
  if (/Z$/i.test(value) && !Number.isNaN(Date.parse(value))) {
    return `${new Intl.DateTimeFormat("ko-KR", {
      timeZone: "Asia/Seoul", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false,
    }).format(new Date(value))} (한국 표준시)`;
  }
  return value;
}

const SOURCE_KIND: Record<string, string> = {
  media: "언론·매체", gallery: "갤러리 발행", museum: "미술관 발행",
  foundation: "재단 발행", residency: "레지던시 기관 발행",
};
function sourceKind(kind?: string | null) {
  return kind ? Object.hasOwn(SOURCE_KIND, kind) ? SOURCE_KIND[kind] : `기타 유형 (${kind})` : "출처 유형 자료 없음";
}

type Frame = { image?: string | null; caption?: string; href?: string };
function framesOf(a: Artist): Frame[] {
  const f: Frame[] = [];
  for (const s of a.shows || []) if (s.image) f.push({ image: s.image, caption: `${s.venue} · ${s.title}`, href: s.url });
  for (const w of a.works || []) f.push({ image: w.image, caption: [w.title, w.date, w.holder].filter(Boolean).join(" · "), href: w.url });
  return f.length ? f : [{ image: null }];
}

export function ArtistStoryDetails({ artist: a }: { artist: Artist }) {
  const catalogId = a.catalog_id?.trim();
  const catalogParams = new URLSearchParams(catalogId ? { kind: "artist", id: catalogId } : { q: a.name });
  const residencies = (a.residencies || []).filter((r) => r.role === "resident" || (r.type === "residency" && (r.role === "artist" || r.role === "exhibitor")));

  return (
    <div className="story-body">
      <div className="story-cats">
        {(a.cats || []).map((c, i) => <span key={i}>{c}</span>)}
      </div>
      <h3>{a.name}</h3>
      <p className="story-record"><b>자동 리서치 후보 · 전문가 검토 대기</b></p>
      <p className="story-record">노출·일정 자료를 모은 자동 후보입니다. 유망 작가 인증이나 전문가 추천, 예술적 가치 평가가 아닙니다.</p>
      <p className="story-record">작가 식별자 · {a.entity_id ? <code>{a.entity_id}</code> : "자료 없음"}</p>
      <p className="story-record">
        <a href={`/catalog?${catalogParams}${catalogId ? "#catalog-detail" : ""}`}>
          {catalogId ? "도서관의 연결된 작가 ID 자료 보기" : "도서관에서 이름으로 작가·작품 자료 검색"}
        </a>
        {!catalogId && " · 이름 검색 결과는 동일인 확인이 아닙니다. 동명이인일 수 있으니 출처를 확인해 주세요."}
      </p>
      {a.profile && <p className="story-profile">수집된 프로필 · {a.profile}</p>}
      <p className="story-record">
        발행일과 전시 일정은 출처에 기록된 날짜이며 수집·사실 확인 시점이 아닙니다.
        <br />기사·공지 수집 시점 · 자료 없음 / 출처 사실 확인 시점 · 자료 없음 / 전문가 검토 시점 · 자료 없음
      </p>
      <h4>선정 근거 원문 · 날짜</h4>
      {(a.reason_evidence || []).length > 0 ? (
        <ul className="story-list">
          {a.reason_evidence!.map((e, i) => (
            <li key={`${e.url || e.title}-${i}`}>
              <span className="tag">{e.kind === "exhibition" ? "전시 정보" : "기사·공지"}</span>{" "}
              {e.url && /^https?:\/\//i.test(e.url)
                ? <a href={e.url} target="_blank" rel="noreferrer">{e.title}</a>
                : e.title}
              <small> · {e.venue || e.outlet || "출처 이름 자료 없음"} · {e.kind === "exhibition" ? "전시 시작일" : "발행일"} {sourceDate(e.date)}</small>
            </li>
          ))}
        </ul>
      ) : <p className="story-record">구체적인 선정 근거 링크·날짜 자료 없음</p>}
      <h4>자동 해석 · 선정 배경</h4>
      <p className="story-record">아래 문장은 자료를 바탕으로 만든 자동 해석이며 원문 사실이나 전문가의 판단과 구분해 읽어 주세요.</p>
      {a.record && <p className="story-record">이력 요약 (자동 집계) · {a.record}</p>}
      <div className="story-why">
        {(a.summary || []).map((s, i) => <p key={i}>{s}</p>)}
      </div>
      {a.selection && (
        <details>
          <summary>자동 선정 집계 · {a.selection.reason}</summary>
          <p className="story-record">
            {a.selection.basis === "editorial_exhibition"
              ? "전시 일정에서 자동으로 추가한 리서치 후보입니다. 여러 매체의 독립된 보도로 검증된 선정이 아닙니다."
              : "전시 정보와 기사·공지의 노출을 자동 집계한 리서치 후보입니다."}
            <br />표시된 전시 {(a.shows || []).length}건 · 기사·공지 {(a.press || []).length}건
            <br />표시된 자료 건수이며 전체 보도량이나 독립 언론사 수, 작품의 가치를 뜻하지 않습니다.
          </p>
          <p className="story-record">
            자동 선정 기준일 {sourceDate(a.selection.asof)}
            <br />전시 자료 범위 {sourceDate(a.selection.window?.exhibitions?.start)}~{sourceDate(a.selection.window?.exhibitions?.end)}
            <br />기사·공지 범위 {sourceDate(a.selection.window?.press?.start)}~{sourceDate(a.selection.window?.press?.end)}
          </p>
        </details>
      )}
      {(a.shows || []).length > 0 && (
        <>
          <h4>전시 · 수집된 일정</h4>
          <ul className="story-list">
            {a.shows!.map((s, i) => (
              <li key={i}>
                <span className="tag">{s.status}</span>{" "}
                {s.url ? <a href={s.url} target="_blank" rel="noreferrer">{s.title}</a> : s.title}
                <small> · {s.venue} · 시작일 {sourceDate(s.start)} · 종료일 {sourceDate(s.end)}</small>
              </li>
            ))}
          </ul>
        </>
      )}
      {(a.career || []).length > 0 && (
        <>
          <h4>이력 · 수집된 기록</h4>
          <ul className="story-list story-career">
            {a.career!.map((c, i) => (
              <li key={i}>
                <span className="yr">{c.year}</span> <span className="tag">{c.kind}</span>{" "}
                {c.url ? <a href={c.url} target="_blank" rel="noreferrer">{c.title}</a> : c.title}
                {c.venue && <small> · {c.venue}</small>}
              </li>
            ))}
          </ul>
        </>
      )}
      <h4>레지던시 이력 · 명시된 참여 관계</h4>
      {residencies.length > 0 ? (
        <ul className="story-list story-career">
          {residencies.map((r) => (
            <li key={r.event_id}>
              <span className="tag">{r.role === "resident" ? "입주 작가" : "참여 작가"}</span>{" "}
              {r.url && /^https?:\/\//i.test(r.url) ? <a href={r.url} target="_blank" rel="noreferrer">{r.title}</a> : r.title}
              <small>
                {" · "}시작일 {sourceDate(r.start)} · 종료일 {sourceDate(r.end)}
                {" · "}{r.venue_basis === "venue" && r.venue ? `장소 ${r.venue}` : r.venue_basis === "organizer" && r.venue ? `주최 기관 ${r.venue} (장소 미확인)` : "장소 자료 없음"}
                {r.city && ` · ${r.city}`}{r.country && ` · ${r.country}`}
                {" · "}출처 {r.source || "자료 없음"} · {sourceKind(r.source_kind)}
              </small>
            </li>
          ))}
        </ul>
      ) : <p className="story-record">명시된 참여 관계에 근거한 레지던시 자료 없음. 이력이 없다는 뜻은 아닙니다.</p>}
      {a.residencies_coverage && (
        <p className="story-record">
          참여 관계 자료 기준일 {sourceDate(a.residencies_coverage.asof)} · 수집 관계 {a.residencies_coverage.total}건 중 {a.residencies_coverage.returned}건 제공
          {a.residencies_coverage.truncated && ` · 제공 한도 ${a.residencies_coverage.limit}건으로 일부 생략`}
          {a.residencies_coverage.undated > 0 && ` · 날짜 없는 관계 ${a.residencies_coverage.undated}건`}
          <br />수집된 명시적 참여 관계에 한정되며 전체 경력을 보장하지 않습니다. 연도·월만 있는 날짜는 그대로 표시합니다.
        </p>
      )}
      {(a.works || []).length > 0 && (
        <>
          <h4>소장 작품</h4>
          <div className="story-works">
            {a.works!.map((w, i) => (
              <a key={i} href={w.url || w.image} target="_blank" rel="noreferrer" title={w.title}>
                {/* eslint-disable-next-line @next/next/no-img-element */}
                <img src={w.image} alt={w.title} referrerPolicy="no-referrer" loading="lazy" />
              </a>
            ))}
          </div>
          <ul className="story-list">
            {a.works!.map((w, i) => (
              <li key={i}>
                {w.title}
                <small> · 제작연도 표기 {sourceDate(w.date)} · 소장처 {w.holder || "자료 없음"} · 최초 수집 시점 {sourceDate(w.first_seen_at)}</small>
              </li>
            ))}
          </ul>
          <p className="story-record">최초 수집 시점은 작품 제작일이나 출처 사실을 재확인한 시점이 아닙니다.</p>
        </>
      )}
      {(a.press || []).length > 0 && (
        <>
          <h4>관련 기사·공지 · 출처 메타데이터</h4>
          <ul className="story-list">
            {a.press!.map((p, i) => (
              <li key={i}>
                <span className="tag">{sourceKind(p.source_kind)}</span>{" "}
                <a href={p.url} target="_blank" rel="noreferrer">{p.title}</a>
                <small> · {p.outlet} · 발행일 {sourceDate(p.date)}</small>
                {p.excerpt && <p className="story-ex">수집된 발췌 · {p.excerpt}</p>}
              </li>
            ))}
          </ul>
        </>
      )}
    </div>
  );
}

export function ArtistStories({ artists, kicker = "AUTOMATIC RESEARCH CANDIDATES", title = "이번 주 자동 리서치 후보" }: { artists: Artist[]; kicker?: string; title?: string }) {
  const [open, setOpen] = useState<number | null>(null);
  const [frame, setFrame] = useState(0);
  const list = artists || [];

  const show = useCallback((i: number | null) => {
    setOpen(i);
    setFrame(0);
  }, []);

  useEffect(() => {
    const fromHash = () => {
      const m = window.location.hash.match(/^#artist-(\d+)$/);
      if (m && Number(m[1]) < list.length) show(Number(m[1]));
    };
    fromHash();
    window.addEventListener("hashchange", fromHash);
    return () => window.removeEventListener("hashchange", fromHash);
  }, [list.length, show]);

  const close = useCallback(() => {
    setOpen(null);
    if (window.location.hash.startsWith("#artist-")) history.replaceState(null, "", window.location.pathname + window.location.search);
  }, []);

  const step = useCallback(
    (dir: 1 | -1) => {
      if (open === null) return;
      const n = framesOf(list[open]).length;
      if (frame + dir >= 0 && frame + dir < n) return setFrame(frame + dir);
      const next = open + dir;
      if (next < 0 || next >= list.length) return close();
      setOpen(next);
      setFrame(dir === 1 ? 0 : framesOf(list[next]).length - 1);
    },
    [open, frame, list, close],
  );

  useEffect(() => {
    if (open === null) return;
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") close();
      if (e.key === "ArrowRight") step(1);
      if (e.key === "ArrowLeft") step(-1);
    };
    window.addEventListener("keydown", key);
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", key);
      document.body.style.overflow = "";
    };
  }, [open, step, close]);

  if (!list.length) return null;
  const a = open !== null ? list[open] : null;
  const frames = a ? framesOf(a) : [];
  const fr = frames[frame];

  return (
    <section id="artists">
      <div className="section-title">
        <span className="kicker">{kicker}</span>
        <h2>{title}</h2>
        <span className="rule" />
        <span className="aside">자동 후보 · 전문가 검토 대기</span>
      </div>
      <div className="stories-row">
        {list.map((p, i) => (
          <button key={i} className="story-ring" onClick={() => show(i)} aria-label={`${p.name} 작가 이야기 읽기`}>
            <span className="ring">
              {p.image ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={p.image} alt="" referrerPolicy="no-referrer" loading="lazy" />
              ) : (
                <span className="ring-ini" style={{ background: swatch(p.name) }}>
                  {initials(p.name)}
                </span>
              )}
            </span>
            <b>{p.name}</b>
            <small>{p.why ? p.why[0] : (p.cats || []).join(" · ")}</small>
          </button>
        ))}
      </div>

      {a && (
        <div className="story-overlay" role="dialog" aria-modal="true" aria-label={`${a.name} — 작가 이야기`}>
          <div className="story-card">
            <div className="story-bars">
              {list.map((_, i) => (
                <span key={i} className={i < (open as number) ? "done" : i === open ? "on" : ""} />
              ))}
            </div>
            <button className="story-x" onClick={close} aria-label="닫기">
              ×
            </button>
            <div className="story-media">
              {fr?.image ? (
                // eslint-disable-next-line @next/next/no-img-element
                <img src={fr.image} alt="" referrerPolicy="no-referrer" />
              ) : (
                <div className="story-ph" style={{ background: swatch(a.name) }}>
                  {initials(a.name)}
                </div>
              )}
              {frames.length > 1 && (
                <div className="story-dots">
                  {frames.map((_, i) => (
                    <span key={i} className={i === frame ? "on" : ""} />
                  ))}
                </div>
              )}
              {fr?.caption && (
                <div className="story-cap">
                  {fr.href ? (
                    <a href={fr.href} target="_blank" rel="noreferrer">
                      {fr.caption}
                    </a>
                  ) : (
                    fr.caption
                  )}
                  <span> · 이미지: 기관 공식 페이지</span>
                </div>
              )}
              <button className="story-tap l" onClick={() => step(-1)} aria-label="이전" />
              <button className="story-tap r" onClick={() => step(1)} aria-label="다음" />
            </div>
            <ArtistStoryDetails artist={a} />
          </div>
          <button className="story-backdrop" onClick={close} aria-label="닫기" />
        </div>
      )}
    </section>
  );
}
