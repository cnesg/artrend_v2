export type InstitutionItem = { title: string; url: string; date?: string; sourceKind: string; independence: string };

export function isHeredium(row: any): boolean {
  if (/헤레디움|\bheredium\b/i.test([row?.title, row?.title_ko, row?.org, row?.name, row?.venue].filter(Boolean).join(" "))) return true;
  try {
    const host = new URL(row?.url || row?.site || "").hostname.toLowerCase();
    return host === "heredium.art" || host.endsWith(".heredium.art");
  } catch { return false; }
}

export function herediumCoverage(page: any): { official: InstitutionItem[]; external: InstitutionItem[] } {
  const official: InstitutionItem[] = [], external: InstitutionItem[] = [];
  const seen = new Set<string>();
  const add = (row: any, declaredOfficial = false) => {
    if (!isHeredium(row) || typeof row.url !== "string") return;
    let url: URL;
    try { url = new URL(row.url); } catch { return; }
    if (!["http:", "https:"].includes(url.protocol)) return;
    url.hash = "";
    for (const key of [...url.searchParams.keys()]) if (/^utm_|^(fbclid|gclid)$/i.test(key)) url.searchParams.delete(key);
    const key = url.toString();
    if (seen.has(key)) return;
    seen.add(key);
    const owned = url.hostname === "heredium.art" || url.hostname.endsWith(".heredium.art");
    const isOfficial = declaredOfficial || owned;
    const sourceKind = isOfficial ? "기관 공식 발표" : row.source_kind === "criticism" ? "비평" : row.source_kind === "sns" ? "SNS 반응" : "외부 보도";
    const independence = isOfficial ? "기관 자체 자료 · 독립 평가 아님" : row.is_press_release === true ? "홍보자료 재배포" : row.independent === true ? "독립 자료로 확인됨" : "독립성 미확인 · 홍보자료 재배포 여부 검토 필요";
    (isOfficial ? official : external).push({ title: row.title_ko || row.title || row.name, url: row.url, date: row.date, sourceKind, independence });
  };
  for (const row of page.official || []) add(row, true);
  for (const group of page.watch || []) {
    if (!isHeredium(group)) continue;
    for (const row of group.official || []) add({ ...row, org: group.name }, true);
    for (const row of group.press || []) add({ ...row, org: group.name });
  }
  for (const row of [...(page.news_week || []), ...(page.stories || []), ...(page.criticism || []), ...(page.world || [])]) add(row);
  return { official, external };
}
