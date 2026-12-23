import Link from "next/link";
import { Masthead } from "./Top";
import { ArtistStories } from "./ArtistStories";
import { CritOutlets, CritRecent } from "./Criticism";
import { MarketBoard } from "./Market";
import { ExhibitionExplorer } from "./ExhibitionExplorer";
import { getExhibitionRecords } from "@/lib/exhibitions";
import {
  CHECK_LABEL,
  RookiePoints,
  ExCard,
  Footer,
  News,
  Official,
  InstitutionWatch,
  WorldTop,
  SectionTitle,
  Sources,
  shortDate,
} from "./Front";
import { Edition, Site, initials, period, swatch } from "@/lib/data";

// Primary pages answer research questions; source-specific pages remain in the secondary menu.

const TOPIC_ORDER = ["전시·프로그램", "수상·인물", "기관·정책·제도", "시장·경매·아트페어", "비평·리뷰", "그 밖의 소식"];

function WeekNews({ rows, only, title, kicker }: { rows: any[]; only?: string[]; title: string; kicker: string }) {
  const list = (rows || []).filter((r) => !only || only.includes(r.topic));
  const groups = TOPIC_ORDER.map((t) => [t, list.filter((r) => r.topic === t)] as [string, any[]]).filter(([, l]) => l.length);
  const rest = list.filter((r) => !TOPIC_ORDER.includes(r.topic));
  if (rest.length) groups.push(["기타", rest]);
  return (
    <section id="all-news">
      <SectionTitle kicker={kicker} title={title} aside={`최근 7일 · ${list.length}건`} />
      {!list.length && <p className="fine">이번 주 모은 소식이 없습니다.</p>}
      {groups.length > 1 && (
        <div className="topics">
          {groups.map(([t, l]) => (
            <a key={t} href={`#t-${t}`} className="chip">
              {t} · {l.length}
            </a>
          ))}
        </div>
      )}
      {groups.map(([t, l]) => (
        <div key={t} className="wk-group" id={`t-${t}`}>
          <h4>{t}</h4>
          <ul className="wk-list">
            {l.map((r, i) => (
              <li key={i}>
                <span className="sdate">{shortDate(r.date)}</span>
                <div>
                  <a href={r.url} target="_blank" rel="noreferrer">
                    {r.title_ko || r.title}
                  </a>
                  {r.title_ko && r.title_ko !== r.title && <div className="ko">원문: {r.title}</div>}
                  <div className="meta">
                    <Sources n={r.n_outlets} list={r.sources} label={r.n_outlets > 1 ? `출처 ${r.n_outlets}곳` : r.sources?.[0]?.outlet || "출처"} />
                  </div>
                </div>
              </li>
            ))}
          </ul>
        </div>
      ))}
    </section>
  );
}

function ArtistCards({ artists }: { artists: any[] }) {
  return (
    <section id="artist-cards">
      <SectionTitle kicker="ARTIST FILES" title="작가 이야기와 함께 읽을 자료" aside={`${artists.length}명`} />
      <div className="af-list">
        {artists.map((a, i) => {
          const imgs = [...(a.shows || []).filter((s: any) => s.image).map((s: any) => ({ src: s.image, cap: `${s.venue} · ${s.title}`, href: s.url })),
            ...(a.works || []).map((w: any) => ({ src: w.image, cap: [w.title, w.date, w.holder].filter(Boolean).join(" · "), href: w.url }))];
          return (
            <article key={i} className="af" id={`a-${i}`}>
              <div className="af-head">
                <span className="af-ini" style={{ background: swatch(a.name) }}>
                  {initials(a.name)}
                </span>
                <div>
                  <h3>
                    <a href={`#artist-${i}`}>{a.name}</a>
                  </h3>
                  <div className="story-cats">
                    {(a.cats || []).map((c: string, j: number) => (
                      <span key={j}>{c}</span>
                    ))}
                  </div>
                </div>
              </div>
              <div className="story-why">
                {(a.summary || []).map((s: string, j: number) => (
                  <p key={j}>{s}</p>
                ))}
              </div>
              {imgs.length > 0 && (
                <div className="af-imgs">
                  {imgs.slice(0, 6).map((m, j) => (
                    <a key={j} href={m.href || m.src} target="_blank" rel="noreferrer" title={m.cap}>
                      {/* eslint-disable-next-line @next/next/no-img-element */}
                      <img src={m.src} alt={m.cap} referrerPolicy="no-referrer" loading="lazy" />
                    </a>
                  ))}
                </div>
              )}
              <div className="af-cols">
                {(a.shows || []).length > 0 && (
                  <div>
                    <h4>전시</h4>
                    <ul className="story-list">
                      {a.shows.map((s: any, j: number) => (
                        <li key={j}>
                          <span className="tag">{s.status}</span>{" "}
                          {s.url ? (
                            <a href={s.url} target="_blank" rel="noreferrer">
                              {s.title}
                            </a>
                          ) : (
                            s.title
                          )}
                          <small>
                            {" "}
                            · {s.venue} · {period(s.start, s.end)}
                          </small>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {(a.press || []).length > 0 && (
                  <div>
                    <h4>관련 기사</h4>
                    <ul className="story-list">
                      {a.press.map((p: any, j: number) => (
                        <li key={j}>
                          <a href={p.url} target="_blank" rel="noreferrer">
                            {p.title}
                          </a>
                          <small>
                            {" "}
                            · {p.outlet} {shortDate(p.date)}
                            {p.n_outlets > 1 ? ` 외 ${p.n_outlets - 1}곳` : ""}
                          </small>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </div>
            </article>
          );
        })}
      </div>
    </section>
  );
}

function ExGrid({ title, kicker, rows, aside }: { title: string; kicker: string; rows: any[]; aside?: string }) {
  if (!rows?.length) return null;
  return (
    <section>
      <SectionTitle kicker={kicker} title={title} aside={aside || `${rows.length}개`} />
      <div className="ex-grid">
        {rows.map((e: any) => (
          <ExCard key={e.id} e={e} />
        ))}
      </div>
    </section>
  );
}

function GalleryNews({ news }: { news: any[] }) {
  return (
    <section>
      <SectionTitle kicker="GALLERY NEWS" title="갤러리 소식" aside={`최근 7일 · ${news.length}건`} />
      <ul className="wk-list">
        {news.map((n, i) => (
          <li key={i}>
            <span className="sdate">{shortDate(n.date)}</span>
            <div>
              <a href={n.url} target="_blank" rel="noreferrer">
                {n.title}
              </a>
              <div className="meta">{n.source}</div>
            </div>
          </li>
        ))}
        {!news.length && <li className="fine">이번 주 모은 갤러리 소식이 없습니다.</li>}
      </ul>
    </section>
  );
}

function RookieFull({ rookie }: { rookie: any }) {
  const people = rookie.people || [];
  return (
    <>
      <section>
        <SectionTitle kicker="RESEARCH CANDIDATES" title="신진·발굴 후보" aside="수집된 활동 근거 · 전문가 검토 전" />
        <p className="fine">신진은 경력 단계, 트렌딩은 최근 노출 변화, 추천은 전문가 판단입니다. 수상 기관의 권위·전시 이력·레지던시 중요도는 미술팀 기준 확정 전이며 자동 등급을 전문가 평가로 표시하지 않습니다.</p>
        {!people.length && <p className="fine">현재 수집 자료에 신진·발굴 후보가 없습니다.</p>}
        <div className="rookies full">
          {people.map((p: any, i: number) => (
            <article key={i} className={`rookie ${p.watch ? "" : "ref"}`}>
              <div className="avatar sm" style={{ background: swatch(p.name) }}>
                {initials(p.name)}
              </div>
              <div>
                <div className="meta">
                  <span className="tag red">{p.watch ? p.status : `참고 · ${p.status}`}</span>
                  <span>전문가 검토 전</span>
                  {p.track && <span>{p.track}</span>}
                </div>
                <b>{p.name}</b> <span className="fine">{p.genre || ""}</span>
                <p className="rk-award">{p.award}</p>
                {p.homonym_note && <p className="fine">동명이인 확인: {p.homonym_note}</p>}
                <RookiePoints points={p.points} />
                {(p.sources || []).length ? <ul className="crit">
                  {p.sources.map((source: any) => <li key={source.url}>
                    <a href={source.url} target="_blank" rel="noreferrer">{source.title || "선정 근거 원문"}</a>
                    <span className="fine"> · 게시일 {source.date || "자료 없음"}</span>
                  </li>)}
                </ul> : <p className="fine">연결된 선정 근거 원문 없음 · 출처 확인 필요</p>}
              </div>
            </article>
          ))}
        </div>
      </section>
      <section>
        <SectionTitle kicker="AWARDS" title="누적 수집한 수상·선정 근거" aside={`${(rookie.awards || []).length}건 · 날짜 미확인 자료 포함`} />
        <table className="awards-table">
          <thead>
            <tr>
              <th>수상·선정</th>
              <th>주최</th>
              <th>검토 상태</th>
              <th>구분</th>
              <th>수상·선정자</th>
              <th>날짜</th>
            </tr>
          </thead>
          <tbody>
            {(rookie.awards || []).map((a: any, i: number) => (
              <tr key={i}>
                <td>{a.url ? <a href={a.url} target="_blank" rel="noreferrer">{a.award}</a> : a.award}</td>
                <td>{a.organizer || ""}</td>
                <td>
                  전문가 기준 미확정
                </td>
                <td title={a.track_reason || ""}>{a.track}</td>
                <td>{a.winners.join(", ") || "—"}</td>
                <td>{a.date || "날짜 자료 없음"}</td>
              </tr>
            ))}
          </tbody>
        </table>
        <Link className="more" href="/rookie">
          지금까지 살펴본 작가들 →
        </Link>
      </section>
    </>
  );
}

const TITLES: Record<string, string> = {
  news: "News — 이번 주 소식",
  exhibitions: "전시·일정 — 언제, 어디서, 무엇을 볼까",
  artists: "주목 작가 — 어떤 활동이 확인됐나",
  galleries: "Galleries — 갤러리의 새 소식",
  rookie: "Rookie — 눈여겨볼 신진 작가",
  criticism: "Criticism — 비평과 비평 매체",
  market: "시장·경매 — 공개 거래 사례와 시장 소식",
};

export function SectionPage({ site, edition, page, section }: { site: Site; edition: Edition; page: any; section: string }) {
  const gal = page.galleries || {};
  return (
    <main>
      <Masthead site={site} edition={edition} date={page.date} page={page} active={section} />
      <div className="section-page">
        <h1 className="sp-title">{TITLES[section]}</h1>
        {section === "news" && (
          <>
            <WorldTop rows={page.world} />
            <Official items={page.official} />
            <InstitutionWatch rows={page.watch} />
            <News stories={page.stories} topics={page.topics} />
            <WeekNews rows={page.news_week} kicker="ALL NEWS" title="분야별로 읽는 이번 주 소식" />
          </>
        )}
        {section === "exhibitions" && (
          <ExhibitionExplorer records={getExhibitionRecords(page.date)} asof={page.date} />
        )}
        {section === "artists" && (
          <>
            <p className="fine">최근 활동량, 초기 경력, 전문가의 추천은 서로 다른 기준입니다. 아래 자동 수집 후보는 전문가 검토 전이며, 수상이나 기사 수만으로 작품 가치·유망함을 판단하지 않습니다.</p>
            <nav className="archive" aria-label="작가 자료">
              <a href="#artist-activity">최근 활동</a>
              <a href="#artist-candidates">신진·발굴 후보</a>
              <Link href="/catalog">작가·작품·기관 연결</Link>
              <Link href={`/${edition.slug}/criticism`}>비평·리뷰</Link>
            </nav>
            <div id="artist-activity">
            <ArtistStories artists={page.artists} />
            <ArtistCards artists={page.artists || []} />
            </div>
            <div id="artist-candidates">
              <RookieFull rookie={page.rookie || {}} />
            </div>
          </>
        )}
        {section === "galleries" && (
          <>
            <ExGrid kicker="GALLERY OPENINGS" title="갤러리의 새 전시" rows={(gal.all || gal).openings} aside="최근 14일" />
            <GalleryNews news={(gal.all || gal).news || []} />
          </>
        )}
        {section === "rookie" && <RookieFull rookie={page.rookie || {}} />}
        {section === "criticism" && (
          <>
            <CritRecent rows={(page.critique || {}).recent || page.criticism || []} days={(page.critique || {}).days || 14} />
            <CritOutlets outlets={(page.critique || {}).outlets || []} />
          </>
        )}
        {section === "market" && (
          <>
            <MarketBoard m={page.market} edition={edition.code} />
            <WeekNews rows={page.news_week} only={["시장·경매·아트페어"]} kicker="MARKET NEWS" title="시장·경매·아트페어 소식" />
            <Link className="more" href={`/${edition.slug}/exhibitions`}>아트페어·비엔날레 방문 일정 찾기 →</Link>
          </>
        )}
      </div>
      <Footer site={site} />
    </main>
  );
}
