import Link from "next/link";
import { getLogic, getSite } from "@/lib/data";

export default function LogicPage() {
  const site = getSite();
  const logic = getLogic();
  return (
    <main className="doc">
      <Link href={`/${site.editions[0].slug}`} className="brand">ARTREND</Link>
      <h1>판단 기준</h1>
      <p>ARTREND는 미술 전문가가 전시·작가·시장 정보를 근거와 함께 탐색하는 리서치 서비스입니다. 아래 규칙은 자동 수집·정리 기준이며, 미술팀이 승인한 전문가 평가나 작품 가치 평가가 아닙니다.</p>
      <h2>구분해서 읽기</h2>
      <ul>
        <li>트렌딩: 최근 수집 자료에서 활동·노출이 늘어난 상태. 예술적 가치나 인기를 확정하지 않습니다.</li>
        <li>신진: 경력 단계에 대한 분류. 경력 근거가 부족하면 확인이 필요합니다.</li>
        <li>주목 후보: 구체적인 활동 근거를 검토할 대상. 전문가 검토 전이며 수상만으로 유망성을 보증하지 않습니다.</li>
        <li>공식 발표: 일정·참여 사실 확인에 활용. 독립 비평이나 객관적 작품 평가와 구분합니다.</li>
        <li>매체 수: 보도 노출량. 동일 홍보자료 재배포·소유그룹·독립 취재 여부가 확인된 수치가 아닙니다.</li>
      </ul>
      <h2>미술팀 기준 확정 전</h2>
      <p>중요 기관·상·레지던시 목록과 선정 이유, 의미 있는 전시 이력, 좋은 추천·잘못된 추천 사례를 받아 기준을 확정해야 합니다. 자동 등급을 전문가 승인으로 표시하지 않습니다. 일일 인원·지역 할당량을 채우기 위해 근거가 약한 소식을 주요 항목으로 승격하지 않습니다.</p>
      <h2>트렌드 헤드라인 신호</h2>
      <ul>{logic.trend_signals.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul>
      <h2>HOT TRENDS 키워드</h2>
      <ul>{(logic.keyword_rules || []).map((t: string, i: number) => <li key={i}>{t}</li>)}</ul>
      <h2>주요 소식 중요도</h2>
      <p>'여러 곳이 보도했다'만으로 고르지 않습니다. 제목·요약·본문 핵심 문장에서 아래 기준을 찾아 점수를 매깁니다.</p>
      <table><thead><tr><th>기준</th><th>점수</th></tr></thead>
        <tbody>{logic.importance.map((c: any) => <tr key={c.id}><td>{c.label}</td><td>{c.weight}</td></tr>)}</tbody></table>
      <p>자동 판단 등급: {logic.auto_levels.map((l: any) => `${l.label} ${l.min}점 이상`).join(" · ")}</p>
      <h2>신진 후보의 자동 점검 항목</h2>
      <ul>{logic.rookie_rules.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul>
      <p>기존 주최 유형·수상 등급은 자동 정리용 내부 규칙입니다. 기관의 권위·작가의 유망성에 대한 전문가 합의로 취급하지 않으며, 화면에서는 활동·날짜·원문과 검토 상태를 우선 제공합니다.</p>
      <h2>공개 거래 기록</h2>
      <p>해머가와 수수료 포함가, 원통화와 환산가를 구분합니다. 판매 완료 미확인은 유찰과 같지 않습니다. 미수집·가격 비공개·유찰은 근거가 확인된 경우에만 구분하며, 다른 제작연도·재료·크기의 작품을 평균 내어 작가의 시세로 제시하지 않습니다.</p>
      <h2>원칙</h2>
      <ul>{logic.policy.map((t: string, i: number) => <li key={i}>{t}</li>)}</ul>
    </main>
  );
}
