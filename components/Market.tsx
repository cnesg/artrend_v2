import { SectionTitle } from "./Front";

const text = (value: unknown) => typeof value === "string" ? value.trim() : "";
const amount = (value: unknown): value is number => typeof value === "number" && Number.isFinite(value) && value >= 0;
const money = (value: unknown, currency: string) => amount(value)
  ? `${currency || "통화 자료 없음"} ${value.toLocaleString("en-US", { maximumFractionDigits: 20 })}`
  : `${currency ? `${currency} · ` : ""}금액 자료 없음`;

const BASIS: Record<string, string> = {
  hammer: "낙찰가(수수료 제외)",
  premium: "수수료 포함가",
  buyers_premium: "수수료 포함가",
  hammer_plus_premium: "수수료 포함가",
  "낙찰가(수수료 제외)": "낙찰가(수수료 제외)",
  "수수료 포함가": "수수료 포함가",
};
const STATUS: Record<string, string> = {
  sold: "낙찰",
  unsold: "유찰",
  bought_in: "유찰",
  withdrawn: "출품 철회",
  not_sold: "판매 완료로 확인되지 않음",
  undisclosed: "결과 비공개",
};

function sourceUrl(value: unknown): string | undefined {
  try {
    const url = new URL(text(value));
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : undefined;
  } catch {
    return undefined;
  }
}

function Estimate({ value, currency }: { value: unknown; currency: string }) {
  const [low, high] = Array.isArray(value) ? value : [];
  if (!amount(low) && !amount(high)) return <>추정가 자료 없음</>;
  if (amount(low) && amount(high) && high < low) return <>추정가 범위 오류 · 원문 확인 필요</>;
  return <>{amount(low) ? money(low, currency) : "하한 자료 없음"} ~ {amount(high) ? money(high, currency) : "상한 자료 없음"}</>;
}

function News({ rows }: { rows: any[] }) {
  return (
    <ul className="mk-list">
      {rows.map((r: any, i: number) => (
        <li key={i}>
          <span className={`tag ${r.kind === "낙찰 결과" ? "red" : ""}`}>{r.kind}</span> {r.house && <b>{r.house}</b>}{" "}
          {r.price && <span className="mk-price">{r.price}</span>}
          <br />
          <a href={r.url} target="_blank" rel="noreferrer">{r.title_ko || r.title}</a>
          <span className="fine"> · {r.date}{r.n_outlets > 1 ? ` · ${r.n_outlets}개 매체` : ""}</span>
        </li>
      ))}
      {!rows.length && <li className="fine">이번 주 경매사 이름이나 금액이 나온 경매 기사가 없습니다.</li>}
    </ul>
  );
}

function Lots({ rows }: { rows: any[] }) {
  if (!rows.length) return <p className="fine">제공된 작품별 경매 기록이 없습니다.</p>;
  return (
    <div className="mk-scroll">
      <table className="mk-table">
        <thead>
          <tr><th>작가·작품</th><th>경매·일자</th><th>추정가 · 원통화</th><th>상태·결과 · 원통화</th><th>출처</th></tr>
        </thead>
        <tbody>
          {rows.map((l: any, i: number) => {
            const status = text(l.status);
            const sold = status === "sold";
            const native = l.price_native;
            const currency = text(l.currency);
            const basis = text(l.price_basis) || text(l.basis);
            const url = sourceUrl(l.url);
            return (
              <tr key={i}>
                <td>
                  <b>{text(l.artist_raw) || text(l.artist) || "작가 자료 없음"}</b><br />
                  {text(l.title_raw) || text(l.title) || "작품명 자료 없음"}
                  <div className="fine">제작연도: {text(l.made) || "자료 없음"}</div>
                  <div className="fine">재료: {text(l.medium) || "자료 없음"}</div>
                  <div className="fine">크기: {text(l.size) || "자료 없음"}</div>
                </td>
                <td>
                  <b>{text(l.house) || "경매사 자료 없음"}</b>
                  <div>{text(l.sale) || "경매명 자료 없음"}</div>
                  <div className="fine">경매일: {text(l.date) || "자료 없음"}</div>
                  <div className="fine">장소: {text(l.location) || "자료 없음"}</div>
                  <div className="fine">Lot: {l.lot_number == null || l.lot_number === "" ? "자료 없음" : l.lot_number}</div>
                </td>
                <td className="fine"><Estimate value={l.estimate} currency={currency} /></td>
                <td>
                  <div className="fine">수집 기록의 상태</div>
                  <span className={`tag ${sold ? "red" : ""}`}>{Object.hasOwn(STATUS, status) ? STATUS[status] : `상태 미확인${status && status !== "unknown" ? ` (${status})` : ""}`}</span>
                  {status === "undisclosed" && <div>결과 금액 비공개</div>}
                  {(status !== "undisclosed" || amount(native)) && (
                    <>
                      <div className={sold && amount(native) && native > 0 ? "mk-price" : "fine"}>기록 금액: {money(native, currency)}</div>
                      {!sold && amount(native) && <div className="fine">낙찰가로 확인되지 않은 금액{status === "undisclosed" ? " · 비공개 상태와 상충, 원문 확인 필요" : ""}</div>}
                      {native === 0 && <div className="fine">0 입력값 · 유효 낙찰가 미확인</div>}
                    </>
                  )}
                  <div className="fine">원통화: {currency || "자료 없음"}</div>
                  <div className="fine">금액 기준: {Object.hasOwn(BASIS, basis) ? BASIS[basis] : `수수료 기준 미확인${basis && basis !== "unknown" ? ` (${basis})` : ""}`}</div>
                  {sold && amount(l.price_usd) && currency !== "USD" && (
                    <div className="fine">참고 환산: {money(l.price_usd, "USD")}</div>
                  )}
                </td>
                <td className="fine">
                  {text(l.source) || "출처명 자료 없음"}<br />
                  {url ? <a href={url} target="_blank" rel="noreferrer">수집 출처 링크 ↗</a> : "원문 링크 자료 없음"}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

const SCENE: Record<string, string> = { KR: "한국 작가", JP: "일본 작가" };

export function MarketBoard({ m, compact = false, link, edition }: { m: any; compact?: boolean; link?: string; edition?: string }) {
  if (!m) return null;
  const news = (m.reported || []).slice(0, compact ? 5 : 20);
  const recent = (rows: any[]) => [...rows].sort((a, b) => text(b.date).localeCompare(text(a.date)));
  const krLots = recent(m.public_kr_lots || []).slice(0, 60);
  const lots = recent(m.public_lots || []).slice(0, 60);
  const sceneLots = recent(m.public_scene_lots || []).slice(0, 60);
  const preview = recent(krLots.length || lots.length ? [...krLots, ...lots] : sceneLots).slice(0, 5);
  const until = [m.kr_until && `국내 ${m.kr_until}`, m.records_until && `해외 ${m.records_until}`].filter(Boolean).join(" · ");
  const scene = Object.hasOwn(SCENE, edition || "") ? SCENE[edition || ""] : "";
  return (
    <section className="mk">
      <SectionTitle kicker="MARKET BOARD" title="공개 경매 기록" aside={until ? `수집 기록 최신일: ${until}` : undefined} />
      <p className="fine">
        수집 최신일 기준 최근 120일(작가별 해외 사례는 1년)의 자료에서 각 묶음 최대 60건을 내보내 경매일순으로 표시합니다.
        가능한 경우 절반을 수집 상태가 sold가 아닌 기록에 배정하고, 부족한 자리는 다른 상태 기록으로 채웁니다.
        최신 기록 중심의 의도적 사례 모음으로 통계 표본이나 낙찰률 자료가 아니며, 전체 경매나 유찰·비공개 결과를 망라하지 않습니다.
      </p>
      <p className="fine">
        수집 기록의 상태는 독립 검증 결과가 아니며, 수집 단계에서 금액으로 판정된 상태가 포함될 수 있어 원문 확인이 필요합니다.
        출처 링크는 경매사·경매 안내 페이지일 수 있어 개별 작품을 입증하지 않을 수 있습니다. 원문 링크가 없는 기록은 출처 검증이 제한됩니다.
        자료 없음은 유찰이나 가격 비공개를 뜻하지 않으며, 금액만으로 낙찰 여부를 판단하지 않습니다.
      </p>
      {compact ? (
        <>
          <h3 className="mk-h">작품별 경매 사례 · 최대 5건</h3>
          <Lots rows={preview} />
        </>
      ) : (
        <>
          {krLots.length > 0 && (
            <>
              <h3 className="mk-h">국내 작품별 경매 기록 · 제공 {krLots.length}건</h3>
              <Lots rows={krLots} />
            </>
          )}
          <h3 className="mk-h">작품별 경매 기록{m.lots_scope ? ` · ${m.lots_scope}` : ""} · 제공 {lots.length}건</h3>
          <Lots rows={lots} />
          {scene && sceneLots.length > 0 && (
            <>
              <h3 className="mk-h">{scene} 해외 경매 사례 · 제공 {sceneLots.length}건</h3>
              <Lots rows={sceneLots} />
            </>
          )}
        </>
      )}
      <p className="fine">
        작품·제작연도·재료·크기·경매일·통화·수수료 기준이 달라 금액을 직접 비교할 수 없습니다. 참고 환산액은 원통화 결과를 대신하지 않으며 환율·세금 조건은 원문 확인이 필요합니다.
        개별 거래는 작가의 일반 시세나 작품의 가치를 뜻하지 않습니다.
      </p>
      <h3 className="mk-h">이번 주 경매 기사</h3>
      <News rows={news} />
      {!compact && (
        <>
          <div className="mk-grid">
            <div>
              <h3 className="mk-h">미술관 소장·구입</h3>
              <ul className="mk-list">
                {(m.acquisitions || []).map((a: any, i: number) => (
                  <li key={`q${i}`}>{a.url ? <a href={a.url} target="_blank" rel="noreferrer">{a.title}</a> : a.title}<span className="fine"> · {a.date} · {a.source}</span></li>
                ))}
                {(m.acquisition_news || []).map((a: any, i: number) => (
                  <li key={`n${i}`}><a href={a.url} target="_blank" rel="noreferrer">{a.title_ko || a.title}</a><span className="fine"> · {a.date}</span></li>
                ))}
                {!(m.acquisitions || []).length && !(m.acquisition_news || []).length && <li className="fine">최근 공개된 소장·구입 소식이 없습니다.</li>}
              </ul>
            </div>
            <div>
              <h3 className="mk-h">시장 보고서</h3>
              <ul className="mk-list">
                {(m.reports || []).map((r: any, i: number) => (
                  <li key={i}>{r.url ? <a href={r.url} target="_blank" rel="noreferrer">{r.title}</a> : r.title}<span className="fine"> · {r.publisher}{r.date ? ` · ${r.date}` : ""}</span></li>
                ))}
              </ul>
            </div>
          </div>
        </>
      )}
      {link && <p className="more"><a href={link}>공개 경매 기록·출처 더 보기 →</a></p>}
    </section>
  );
}
