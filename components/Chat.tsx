"use client";

import { FormEvent, useEffect, useRef, useState } from "react";
import styles from "./Chat.module.css";

type Source = { id: string; title: string; url: string };
type Message = { role: "user" | "assistant"; content: string; sources?: Source[]; asof?: string };

export function Chat() {
  const [open, setOpen] = useState(false);
  const [consent, setConsent] = useState(false);
  const [messages, setMessages] = useState<Message[]>([]);
  const [draft, setDraft] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const controller = useRef<AbortController | null>(null);
  const dialog = useRef<HTMLDialogElement>(null);
  const end = useRef<HTMLDivElement>(null);
  const launcher = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (open) dialog.current?.showModal();
    else dialog.current?.close();
  }, [open]);
  useEffect(() => { end.current?.scrollIntoView({ block: "nearest" }); }, [messages, busy]);
  useEffect(() => () => controller.current?.abort(), []);

  function reset() {
    controller.current?.abort();
    controller.current = null;
    setBusy(false);
    setMessages([]);
    setDraft("");
    setError("");
  }

  async function send(event: FormEvent) {
    event.preventDefault();
    if (!draft.trim() || busy || !consent) return;
    const question = draft.trim();
    // Four completed exchanges plus the current question. Keep complete pairs.
    const history = messages.slice(-8).map(({ role, content }) => ({ role, content: content.slice(0, 1500) }));
    while (history.reduce((sum, m) => sum + m.content.length, question.length) > 10000) history.splice(0, 2);
    const payload = () => JSON.stringify({ messages: [...history, { role: "user", content: question }], consent: true });
    while (history.length && new TextEncoder().encode(payload()).length > 24000) history.splice(0, 2);
    const request = new AbortController();
    controller.current = request;
    setBusy(true);
    setError("");
    let timedOut = false;
    const timeout = setTimeout(() => {
      if (controller.current === request && !request.signal.aborted) {
        timedOut = true;
        request.abort();
      }
    }, 35000);
    try {
      const response = await fetch("/api/chat", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: payload(),
        signal: request.signal,
      });
      const body = await response.json();
      if (!response.ok) throw new Error(typeof body.error === "string" ? body.error : "답변을 받지 못했습니다.");
      if (typeof body.answer !== "string" || !body.answer.trim()) throw new Error("빈 답변을 받았습니다. 다시 질문해 주세요.");
      if (request.signal.aborted) return;
      const sources = Array.isArray(body.sources) ? body.sources.filter((s: Source) => {
        if (typeof s?.id !== "string" || !/^S\d+$/.test(s.id) || typeof s?.title !== "string" || typeof s?.url !== "string") return false;
        try { const u = new URL(s.url); return u.protocol === "https:" && !u.username && !u.password; } catch { return false; }
      }) : [];
      setMessages((previous) => [...previous.slice(-18), { role: "user", content: question }, {
        role: "assistant", content: body.answer, sources, asof: typeof body.asof === "string" ? body.asof : "",
      }]);
      setDraft("");
    } catch (e) {
      if (controller.current === request) {
        if (timedOut) setError("연결 시간이 초과되었습니다. 질문은 그대로 남아 있습니다. 자동 재시도하지 않습니다.");
        else if (!request.signal.aborted) setError(e instanceof Error ? e.message : "연결에 실패했습니다.");
      }
    } finally {
      clearTimeout(timeout);
      if (controller.current === request) { controller.current = null; setBusy(false); }
    }
  }

  return <>
    <button ref={launcher} className={styles.launcher} onClick={() => setOpen(true)}>AI 대화</button>
    <dialog ref={dialog} className={styles.dialog} aria-labelledby="artrend-chat-title"
      onCancel={() => setOpen(false)} onClose={() => { setOpen(false); launcher.current?.focus(); }}>
      <header className={styles.header}>
        <h2 id="artrend-chat-title">ARTREND AI 대화</h2>
        <button type="button" onClick={() => setOpen(false)} aria-label="AI 대화 닫기">닫기</button>
      </header>
      <details>
        <summary className={styles.notice}>이용 안내 · 개인정보</summary>
      <p className={styles.notice}>Gemini 무료 API · 최근 4회 대화를 기억합니다. 제공사 장애·시간 초과·한도 도달 시 확보된 관련 출처가 있으면 제한된 참고 자료를 안내합니다. 자료도 없으면 오류를 알리며, 자동 재시도나 유료 모델 전환은 하지 않습니다.</p>
      <p className={styles.notice}>내부의 출처 있는 작가 소개·등록·검증된 경매 기록과 공개 뉴스 제목·날짜·출처를 먼저 참고합니다. 최신 정보를 묻거나 내부 검색 근거가 없을 때는 승인된 네이버 뉴스 검색 API에서 제목·날짜·링크만 참고하며 기사 본문은 읽지 않습니다. 자료가 부족하면 Gemini의 일반 미술 지식으로 짧게 답하고 ‘일반 지식’으로 구분합니다. 최신 전시·가격·소속 등은 날짜와 출처 확인이 필요하며, 확인되지 않은 내용은 미확인으로 안내합니다. Gemini의 Google Search grounding(유료 등급 전용)과 유료 검색은 사용하지 않습니다. 기사 전문이나 경매 원자료는 Google로 전송하지 않습니다. 수록 기록은 전체 시장을 뜻하지 않으며 답변에는 누락이나 오류가 있을 수 있습니다.</p>
      <p className={styles.notice}>
        허용된 질문·이전 대화와 공개 참고 자료를 Google Gemini에 전송해 자료와 일반 미술 지식으로 답변하는 데 동의합니다. 최신 정보를 묻거나 내부 검색 근거가 없을 때는 네이버 뉴스 검색 API에 최대 250자 검색어만 전송하는 데 동의합니다. 검색어는 확인된 공개 작가명·주제·연도로 정규화하며, 그 밖에는 현재 질문과 후속 질문에 필요한 가장 가까운 이전 사용자 질문으로 구성합니다. DB 원자료·내부 경매 가격은 검색어에 넣지 않습니다. 무료 Gemini 서비스에서는 제품 개선에 사용될 수 있으니 개인정보·비밀을 입력하지 마세요.
      </p>
      </details>
      <label className={styles.consent}>
        <input type="checkbox" checked={consent} onChange={(e) => { setConsent(e.target.checked); if (!e.target.checked) reset(); }} />
        질문·대화·참고자료의 Google Gemini 전송 및 필요한 네이버 검색어 전송에 동의합니다.
      </label>
      <div className={styles.history} aria-live="polite" aria-busy={busy}>
        {!messages.length && <p className={styles.notice}>예: “데이비드 호크니는 뭐 하는 사람이야?”, “호크니 경매 기록을 보고서로 정리해 줘”, “입체주의가 뭐야?”</p>}
        {messages.map((m, i) => <article key={i} className={m.role === "user" ? styles.user : styles.assistant}>
          <strong>{m.role === "user" ? "나" : "ARTREND AI"}</strong>
          <p className={styles.text}>{m.content}</p>
          {!!m.sources?.length && <div className={styles.sources}>
            <span>답변에 제공된 참고 자료{m.asof ? ` (내부 자료 기준일: ${m.asof})` : ""}</span>
            <ul>{m.sources.map((s) => <li key={s.id}><a href={s.url} target="_blank" rel="noopener noreferrer">[{s.id}] {s.title}</a></li>)}</ul>
          </div>}
        </article>)}
        {busy && <p>답변을 작성하는 중입니다…</p>}
        <div ref={end} />
      </div>
      {error && <p role="alert" className={styles.error}>{error}</p>}
      <form className={styles.form} onSubmit={send}>
        <textarea aria-label="AI에게 질문" placeholder="이어서 질문하세요" value={draft} maxLength={1500}
          disabled={busy} onChange={(e) => setDraft(e.target.value)} rows={2} />
        <div className={styles.actions}>
          <button type="button" onClick={reset}>대화 지우기</button>
          {busy && <button type="button" onClick={() => { controller.current?.abort(); }}>중단</button>}
          <button type="submit" disabled={!consent || busy || !draft.trim()}>보내기</button>
        </div>
      </form>
      <p className={styles.notice}>대화는 이 화면의 메모리에만 보관되며 새로고침하면 사라집니다. Google·네이버의 보관 정책은 별도입니다.</p>
    </dialog>
  </>;
}
