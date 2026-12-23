import Link from "next/link";
import { getSite, getWatchlist } from "@/lib/data";

const MARK: Record<string, string> = { true: "✓", false: "✕", null: "?" };
const LABEL: Record<string, string> = { R01: "공식 선정", R02: "초기 경력", R03: "독립 확인", R04: "반복 선정", R05: "후속 지원" };

export default function RookiePage() {
  const site = getSite();
  const rows = getWatchlist();
  const ko = Object.fromEntries(site.editions.map((e) => [e.code, e.ko]));
  return (
    <main className="doc wide">
      <Link href={`/${site.editions[0].slug}`} className="brand">ARTREND</Link>
      <h1>신진·발굴 후보 누적 명단</h1>
      <p>수상·선정과 초기 경력·후속 지원에 대한 수집 근거를 누적한 조사 명단입니다. 매일 새 인물을 채우지 않습니다. 아래 조건은 자동 점검 결과이며 전문가 검토 전입니다. 상·기관의 권위와 유망성은 미술팀 기준 확정 전이며, 수상만으로 추천을 확정하지 않습니다.</p>
      <Link href={`/${site.editions[0].slug}/artists`}>주목 작가와 최근 활동으로 돌아가기</Link>
      <table>
        <thead><tr><th>이름</th><th>지역</th><th>처음 수집한 날</th><th>상·선정</th><th>검토 상태</th><th>자동 분류</th><th>자동 점검</th><th>수집 근거</th></tr></thead>
        <tbody>
          {rows.map((r: any) => (
            <tr key={r.name}>
              <td><b>{r.name}</b></td><td>{ko[r.edition] || r.edition}</td><td>{r.first_seen}</td><td>{r.awards.join(" / ")}</td>
              <td>전문가 검토 전</td><td>{r.status}</td>
              <td>{r.checks.map((c: any) => <span key={c.rule} className={`check ${c.ok === true ? "ok" : c.ok === false ? "no" : "un"}`}>{(LABEL[c.rule.slice(0, 3)] || c.rule.slice(0, 3))}{MARK[String(c.ok)]}</span>)}</td>
              <td className="fine"><ul className="rk-points">{(r.points || []).map((t: string, i: number) => <li key={i}>{t}</li>)}</ul></td>
            </tr>
          ))}
        </tbody>
      </table>
    </main>
  );
}
