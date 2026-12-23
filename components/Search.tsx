"use client";

import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { usePathname } from "next/navigation";
import { Index, Result, SearchFilters, SEARCH_KINDS, hasSearchFilters, isSearchIndex, lotPrice, priceBasis, search } from "@/lib/search";
import { Chat } from "./Chat";

const SLUG: Record<string, string> = { kr: "KR", jp: "JP", americas: "AMERICAS", europe: "EUROPE" };
const REGIONS = [["KR", "한국 편집판"], ["JP", "일본 편집판"], ["AMERICAS", "미주 편집판"], ["EUROPE", "유럽 편집판"]];
const EXAMPLES = ["이우환 시세", "요즘 서울옥션 10억 이상 낙찰", "쿠사마 야요이 해외 경매", "이번 주 일본 전시", "신진 작가 수상", "크리스티 런던 최고가"];
const CONTROL_STYLE = { display: "block", width: "100%", minWidth: 0, minHeight: 40, marginTop: 4, padding: "6px 8px", font: "inherit" } as const;

let cache: Promise<Index> | null = null;
function load(): Promise<Index> {
  if (!cache) cache = (async () => {
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 20000);
    try {
      const response = await fetch("/search-index.json", { signal: controller.signal, cache: "no-store" });
      if (!response.ok) throw new Error(`검색 자료를 불러오지 못했습니다 (HTTP ${response.status}).`);
      const value: unknown = await response.json();
      if (!isSearchIndex(value)) throw new Error("공개 검색 색인이 없거나 형식이 올바르지 않습니다.");
      return value;
    } finally {
      clearTimeout(timeout);
    }
  })().catch((error) => {
    cache = null;
    throw error;
  });
  return cache;
}

export function SearchBox() {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [filters, setFilters] = useState<SearchFilters>({});
  const [idx, setIdx] = useState<Index | null>(null);
  const [loading, setLoading] = useState(false);
  const [loadError, setLoadError] = useState("");
  const [retry, setRetry] = useState(0);
  const input = useRef<HTMLInputElement>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const launcher = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef<HTMLElement | null>(null);
  const current = SLUG[(usePathname() || "/").split("/")[1]];
  const close = useCallback(() => {
    dialog.current?.close();
    setOpen(false);
    if (window.location.hash === "#search") {
      window.history.replaceState(window.history.state, "", window.location.pathname + window.location.search);
    }
  }, []);

  useEffect(() => {
    const hash = () => { if (window.location.hash === "#search") setOpen(true); else close(); };
    const key = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement;
      const typing = /input|textarea|select/i.test(target?.tagName || "") || target?.isContentEditable;
      if ((e.key.toLowerCase() === "k" && (e.metaKey || e.ctrlKey)) || (e.key === "/" && !typing)) {
        e.preventDefault();
        setOpen(true);
      }
    };
    if (window.location.hash === "#search") setOpen(true);
    window.addEventListener("hashchange", hash);
    window.addEventListener("keydown", key);
    return () => {
      window.removeEventListener("hashchange", hash);
      window.removeEventListener("keydown", key);
    };
  }, [close]);

  useEffect(() => {
    if (open) {
      if (!returnFocus.current) returnFocus.current = document.activeElement as HTMLElement;
      dialog.current?.showModal();
      input.current?.focus();
    } else if (returnFocus.current) {
      (returnFocus.current.isConnected ? returnFocus.current : launcher.current)?.focus();
      returnFocus.current = null;
    }
  }, [open]);

  useEffect(() => {
    if (!open || idx) return;
    let active = true;
    setLoading(true);
    setLoadError("");
    load().then((value) => {
      if (active) { setLoading(false); setIdx(value); }
    }).catch((error) => {
      if (active) {
        setLoading(false);
        setLoadError(error?.name === "AbortError" ? "자료 연결 시간이 초과되었습니다. 다시 시도해 주세요." :
          error instanceof Error ? error.message : "검색 자료를 불러오지 못했습니다.");
      }
    });
    return () => { active = false; };
  }, [open, idx, retry]);

  const res = useMemo(() => idx && (q.trim().length >= 2 || hasSearchFilters(filters))
    ? search(idx, q, current, filters) : null, [idx, q, current, filters]);
  const groups = useMemo(() => {
    const g: Record<string, Result["docs"]> = {};
    (res?.docs || []).forEach((d) => (g[d[0]] ||= []).push(d));
    return Object.entries(g);
  }, [res]);
  const setFilter = (key: keyof SearchFilters, value: string) => setFilters((previous) => ({ ...previous, [key]: value }));

  return (
    <>
      <Chat />
      <button ref={launcher} className="sx-fab" hidden={open} onClick={() => setOpen(true)} aria-label="검색 열기" aria-haspopup="dialog">
        <span className="sx-icon" aria-hidden="true">⌕</span> 검색
      </button>
      {open && (
        <dialog ref={dialog} className="sx-back" aria-labelledby="artrend-search-title"
          style={{ border: 0, width: "100%", maxWidth: "none", height: "100%", maxHeight: "none", margin: 0 }}
          onCancel={(e) => { e.preventDefault(); close(); }} onClose={close}
          onClick={(e) => { if (e.target === e.currentTarget) close(); }}>
          <div className="sx-panel">
            <div className="sx-bar">
              <label htmlFor="artrend-search-query" style={{ alignSelf: "center", paddingLeft: 16 }}>검색어</label>
              <input
                id="artrend-search-query"
                ref={input}
                value={q}
                onChange={(e) => setQ(e.target.value)}
                style={{ minWidth: 0, outline: "revert" }}
                placeholder="작가·제목·키워드 (두 글자 이상)"
                aria-describedby="artrend-search-scope"
              />
              <button className="sx-close" onClick={close} aria-label="검색 닫기">×</button>
            </div>
            <div className="sx-body">
              <h2 id="artrend-search-title" style={{ margin: "0 0 12px", fontSize: 18 }}>ARTREND 자료 검색</h2>
              <p id="artrend-search-scope" className="fine">공개 색인 안에서 이 브라우저로만 찾습니다. AI·외부 검색 API를 호출하지 않으며, 별도 AI 대화의 동의나 설정이 필요하지 않습니다. 검색어 없이 조건만 선택해도 됩니다.</p>
              <fieldset style={{ margin: "12px 0", padding: 12, border: "1px solid #d9d4ca" }}>
                <legend>검색 조건</legend>
                <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(180px, 1fr))", gap: 12 }}>
                  <label>정보 종류
                    <select value={filters.kind || ""} onChange={(e) => setFilter("kind", e.target.value)} style={CONTROL_STYLE}>
                      <option value="">전체 / 검색어 자동</option>
                      {SEARCH_KINDS.map((kind) => <option key={kind} value={kind}>{kind === "뉴스" ? "뉴스·기관 소식" : kind}</option>)}
                    </select>
                  </label>
                  <label>지역 (문서 편집판 / 낙찰 장소)
                    <select value={filters.region || ""} onChange={(e) => setFilter("region", e.target.value)} style={CONTROL_STYLE} aria-describedby="artrend-search-location-note">
                      <option value="">전체 / 검색어 자동</option>
                      {REGIONS.map(([value, label]) => <option key={value} value={value}>{label} / 낙찰 지역</option>)}
                    </select>
                  </label>
                  <label style={{ gridColumn: "1 / -1" }}>도시·장소 텍스트
                    <input type="search" value={filters.location || ""} onChange={(e) => setFilter("location", e.target.value)}
                      placeholder="예: 서울, New York, 헤레디움" style={CONTROL_STYLE} aria-describedby="artrend-search-location-note" />
                  </label>
                  <label>기록 날짜: 시작 (포함)
                    <input type="date" value={filters.dateFrom || ""} max={filters.dateTo || undefined}
                      onChange={(e) => setFilter("dateFrom", e.target.value)} style={CONTROL_STYLE}
                      aria-describedby="artrend-search-date-note" aria-invalid={!!res?.filterError} />
                  </label>
                  <label>기록 날짜: 끝 (포함)
                    <input type="date" value={filters.dateTo || ""} min={filters.dateFrom || undefined}
                      onChange={(e) => setFilter("dateTo", e.target.value)} style={CONTROL_STYLE}
                      aria-describedby="artrend-search-date-note" aria-invalid={!!res?.filterError} />
                  </label>
                </div>
                <div className="sx-chips">
                  <button type="button" onClick={() => { setQ(""); setFilters({}); }}>검색어·조건 초기화</button>
                </div>
              </fieldset>
              <p id="artrend-search-location-note" className="fine">문서 지역은 편집판 분류이지 개최 국가가 아닙니다. 낙찰 지역은 기록된 장소 기준이며, 도시·장소는 문서의 제목·설명·추가 정보 또는 낙찰 장소의 텍스트 일치일 뿐 실제 소재지를 검증하지 않습니다. 지역·장소가 없는 기록은 해당 조건에 일치하지 않습니다. 홍콩 등 네 권역 밖 낙찰은 전체 지역 + 장소 텍스트로 찾을 수 있습니다.</p>
              <p id="artrend-search-date-note" className="fine">날짜는 게시일·개막일·경매일 등 항목별 기록 날짜입니다. 관람 가능 기간 검색이 아니며, 개막이 앞선 진행 중 전시는 날짜 범위에서 빠질 수 있습니다. 종료일이 별도 구조화되어 있지 않아 방문일과의 겹침을 확인하지 않습니다. 날짜 조건을 쓰면 날짜 미상·불완전 기록은 제외합니다. 선택한 종류·지역·기간은 검색어에서 읽은 같은 조건보다 우선합니다.</p>
              {loading && <p className="fine" role="status">공개 검색 자료를 불러오는 중…</p>}
              {loadError && <div role="alert">
                <p>{loadError} 결과가 없는 상태와는 다릅니다.</p>
                <button type="button" onClick={() => setRetry((n) => n + 1)}>다시 불러오기</button>
              </div>}
              {idx && <p className="fine">{idx.asof} 공개 색인: 문서 {idx.docs.length.toLocaleString()}건 + 낙찰 {idx.lots.length.toLocaleString()}건. 문서는 최신 발행판에 수록된 자료이며 전체 과거 아카이브가 아닙니다. 해외 낙찰은 최근 약 {Math.round(idx.lot_days / 365)}년·USD {idx.min_usd.toLocaleString()} 이상과 일부 검증된 과거 기록, 국내 낙찰도 수집한 기간·금액 범위에 한정됩니다.</p>}
              {idx && !res && (
                <div className="sx-chips">
                  {EXAMPLES.map((x) => <button key={x} onClick={() => { setQ(x); setFilters({}); }}>{x}</button>)}
                </div>
              )}
              {res?.filterError && <p role="alert">{res.filterError}</p>}
              {res && !res.filterError && (
                <>
                  <div className="sx-answer">
                    <p role="status">일치 문서 {res.counts.docs.toLocaleString()}건 · 낙찰 {res.counts.lots.toLocaleString()}건. 문서는 관련도·기록일순 최대 60건, 낙찰은 표시금액·기록일순 최대 50건까지 표시합니다.</p>
                    {res.answer.map((a, i) => <p key={i}>{a}</p>)}
                    <p className="fine">
                      적용 조건: {[res.query.kinds.join("·"), res.query.edition, res.query.abroad && "해외 (낙찰: KRW 제외)", res.query.house,
                        res.query.location && `장소 텍스트: ${res.query.location}`, res.query.minKrw && `${res.query.minKrw.toLocaleString()}원 이상`, res.query.minUsd && `$${res.query.minUsd.toLocaleString()} 이상`,
                        res.query.since && `문서 ${res.query.since}부터`, res.query.lotSince && `낙찰 ${res.query.lotSince}부터`, res.query.until && `${res.query.until}까지 (포함)`,
                        res.query.year && `${res.query.year}년`, res.query.words.length && `"${res.query.words.join(" ")}"`].filter(Boolean).join(" / ") || "전체"}
                    </p>
                  </div>
                  {res.lots.length > 0 && (
                    <section>
                      <h4>경매 낙찰</h4>
                      <p className="fine">공개 색인의 가격 기준을 표시합니다. 통화 간 정렬·금액 조건은 1 USD = 1,400 KRW 고정 환산의 참고용이며 거래일 환율이 아닙니다. 비원화 가격은 USD 환산값이 있으면 USD, 없으면 원통화로 표시합니다. 가격 기준 미상은 비교 통계에서 제외합니다.</p>
                      <table className="mk-table">
                        <caption className="fine">조건에 맞는 수집 낙찰 기록 (역대 최고가·전체 시장 자료 아님)</caption>
                        <thead><tr><th scope="col">표시 금액</th><th scope="col">작가·작품</th><th scope="col">경매·날짜·장소·가격 기준</th></tr></thead>
                        <tbody>
                          {res.lots.map((l, i) => (
                            <tr key={i}>
                              <td className="mk-price">{lotPrice(l)}</td>
                              <td><b>{l[0]}</b> <span className="fine">{l[1]}</span></td>
                              <td className="fine">{l[2]} · {l[3] || "날짜 미상"}<br />{l[8] || "장소 미상"} · {priceBasis(l[7])}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </section>
                  )}
                  {groups.map(([kind, docs]) => (
                    <section key={kind}>
                      <h4>{kind}</h4>
                      <ul className="sx-list">
                        {docs.map((d, i) => (
                          <li key={i}>
                            {d[4] ? <a href={d[4]} target="_blank" rel="noreferrer">{d[1]}</a> : <a href={d[5]}>{d[1]}</a>}
                            <span className="fine">{[d[2], d[3] ? `기록 날짜 ${d[3]}` : "날짜 미상", d[6].split(",").length < 4 ? d[6] : ""].filter(Boolean).map((x) => " · " + x).join("")}</span>
                            {d[7] && kind !== "뉴스" && <div className="fine sx-extra">{d[7].slice(0, 140)}</div>}
                          </li>
                        ))}
                      </ul>
                    </section>
                  ))}
                </>
              )}
            </div>
          </div>
        </dialog>
      )}
    </>
  );
}
