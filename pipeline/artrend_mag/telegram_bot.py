"""Restricted, opt-in Telegram bridge to the existing local ARTREND chat server.

Run ``python -m artrend_mag.telegram_bot --check`` before starting the poller.
Only work/auto/telegram.env is read for credentials; no Gemini credentials are
read here. Conversations and AI consent are memory-only. Offset commits precede
processing, and daily delivery-attempt commits precede sending: a crash or an
uncertain HTTP result can lose a request/message, but never triggers a blind
retry. Briefings require a separate durable /subscribe opt-in.
"""
from __future__ import annotations

import argparse
from collections import deque
from dataclasses import dataclass, field
import datetime as dt
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import sqlite3
import stat
import sys
import time
from typing import Callable, Deque, Dict, FrozenSet, List, Optional, Tuple
from urllib import error, parse, request


CHAT_URL = "http://localhost:3000/api/chat"
CHAT_ORIGIN = "http://localhost:3000"
TELEGRAM_ORIGIN = "https://api.telegram.org"
KST = dt.timezone(dt.timedelta(hours=9), "Asia/Seoul")
EDITIONS = (("KR", "한국"), ("JP", "일본"), ("AMERICAS", "미주"), ("EUROPE", "유럽"))
MAX_MESSAGE = 1500  # UTF-16 units, matching the existing JavaScript validator.
MAX_TOTAL = 10000
MAX_BODY = 24 * 1024
MAX_SEND = 3900
MAX_RESPONSE = 1024 * 1024
MAX_TELEGRAM_WAIT = 24 * 60 * 60
MAX_ID = 2 ** 63 - 1
TOKEN_RE = re.compile(r"[1-9][0-9]*:[A-Za-z0-9_-]{10,}\Z")
HOST_RE = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,63}\Z")
PRIVATE_HOST_RE = re.compile(r"(?:^|\.)(?:localhost|local|localdomain|internal|intranet|lan|home|corp|test|invalid|onion|arpa)\Z")
SECRET_QUERY_RE = re.compile(r"token|secret|password|credential|signature|api[-_]?key|authorization|^auth$", re.I)
RAW_LOT_RE = re.compile(r"(?:^|[/_.-])(?:lots?|lotfinder|auction[-_]?lots?|raw|private)(?:[/_.-]|$)", re.I)
CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff]")
URL_TEXT_RE = re.compile(r"(?:[a-z][a-z0-9+.-]*://|www\.)\S+", re.I)

QUOTAS = "사용자당 분당 3회이며, 기존 웹 서버의 프로세스별 분당 5회·24시간 50회 한도를 함께 씁니다. 재시작 시 한도는 초기화되며 과금 상한이 아닙니다. 유료 대체 경로는 없습니다."
HELP = (
    "/start 안내 · /id 내 ID · /help 명령어\n"
    "/consent AI 전송 동의 · /clear 대화 기록만 삭제\n"
    "/stop AI 동의·대화 삭제 및 브리핑 구독 해지\n"
    "/subscribe 오늘부터 일일 브리핑 구독 · /brief 오늘 브리핑\n\n"
    "AI 동의와 대화는 메모리에만 보관하며 재시작 시 사라집니다. 구독은 저장됩니다. "
    "업데이트는 처리 전에, 자동 브리핑 시도는 발송 전에 저장합니다. 장애 시 누락될 수 있고, 불확실한 발송은 자동 재시도하지 않습니다."
)
START = (
    "ARTREND 지정 사용자 전용 봇입니다. 메시지는 Telegram을 거치며, /consent 후 외부 AI가 필요한 질문·최근 대화와 공개 메타데이터가 Google AI로 전송됩니다. "
    "봇 채팅은 Telegram 비밀 대화가 아니며 종단간 암호화되지 않습니다. "
    "제공자 정책에 따라 서비스·제품 개선에 사용될 수 있으므로 개인정보·비밀번호·비밀 자료를 입력하지 마세요.\n\n"
    "출처가 있는 작가 소개와 등록·검증된 경매 기록은 서버에서 조회합니다. 뉴스 답변은 공개 제목·날짜·출처 링크를 참고합니다. 기사 전문이나 경매 원자료는 Google로 전송하지 않습니다. 수록 기록은 전체 시장이나 세계 최고가를 뜻하지 않습니다. "
    "서버의 무료 비결제 프로젝트 확인이 필요하며 이 봇은 결제 여부를 검증하지 않습니다.\n\n"
    + QUOTAS + "\n\n매일의 미술 편집 브리핑은 /subscribe로 받아보세요. 출처를 검증한 소식과 편집 해석을 구분해 전하며, 지역별 할당이나 작가의 순위·시장 인기를 매기는 목록은 아닙니다. 오늘 편집본이 준비되지 않으면 과거 소식이나 제목 목록으로 대신하지 않습니다.\n\n" + HELP
)
AI_FAILURE = "AI 요청을 완료하지 못했습니다. 대화에는 저장하지 않았으며 자동 재시도하지 않습니다. 잠시 후 직접 다시 질문해 주세요."
NOT_READY = "오늘(서울 기준)의 검증된 편집 브리핑이 아직 준비되지 않았습니다. 과거 브리핑이나 제목 목록은 대신 보내지 않습니다."


class ConfigError(Exception):
    """Contains only fixed operator-safe text."""


class StopBot(Exception):
    """Fatal, sanitized operator-facing failure."""


class TransportFailure(Exception):
    """Never expose the original exception, which may contain the bot URL/token."""


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)
    allowed_ids: FrozenSet[int]


def positive_id(value: object) -> bool:
    return type(value) is int and 0 < value <= MAX_ID


def load_config(root: Path) -> Config:
    """Parse just two dotenv keys; never execute expansions or shell syntax."""
    path = Path(root) / "work" / "auto" / "telegram.env"
    try:
        with path.open("r", encoding="utf-8") as stream:
            text = stream.read(65537)
    except FileNotFoundError:
        raise ConfigError("work/auto/telegram.env에 TELEGRAM_BOT_TOKEN 설정이 필요합니다.") from None
    except (OSError, UnicodeError):
        raise ConfigError("work/auto/telegram.env 설정 파일을 읽을 수 없습니다.") from None
    if len(text) > 65536:
        raise ConfigError("telegram.env 설정 파일이 너무 큽니다.")
    values = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            raise ConfigError("telegram.env에는 KEY=VALUE 형식만 사용할 수 있습니다.")
        if key not in ("TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_IDS"):
            continue
        if key in values:
            raise ConfigError("telegram.env에 중복된 봇 설정이 있습니다.")
        value = value.strip()
        if value.startswith(("'", '"')):
            quote = value[0]
            end = value.find(quote, 1)
            if end < 0 or (value[end + 1:].strip() and not value[end + 1:].lstrip().startswith("#")):
                raise ConfigError("telegram.env의 따옴표 설정을 확인하세요.")
            value = value[1:end]
        else:
            value = re.split(r"\s+#", value, maxsplit=1)[0].strip()
        values[key] = value
    token = values.get("TELEGRAM_BOT_TOKEN", "")
    if not token:
        raise ConfigError("work/auto/telegram.env에 TELEGRAM_BOT_TOKEN 설정이 필요합니다.")
    if not TOKEN_RE.fullmatch(token):
        raise ConfigError("TELEGRAM_BOT_TOKEN 형식을 확인하세요. 토큰 값은 표시하지 않습니다.")
    allowed = set()
    raw_ids = values.get("TELEGRAM_ALLOWED_USER_IDS", "")
    if raw_ids.strip():
        for item in raw_ids.split(","):
            item = item.strip()
            if not re.fullmatch(r"[1-9][0-9]{0,18}", item) or not positive_id(int(item)):
                raise ConfigError("TELEGRAM_ALLOWED_USER_IDS에는 쉼표로 구분한 양의 정수 ID만 허용됩니다.")
            allowed.add(int(item))
    return Config(token, frozenset(allowed))


def utf16_units(text: str) -> int:
    return len(text.encode("utf-16-le")) // 2


def clip_utf16(text: str, limit: int) -> str:
    if utf16_units(text) <= limit:
        return text
    if limit <= 0:
        return ""
    return text.encode("utf-16-le")[:max(0, limit - 1) * 2].decode("utf-16-le", "ignore") + "…"


def label(value: object, limit: int = 180) -> str:
    if not isinstance(value, str):
        return ""
    value = CONTROL_RE.sub("", value)
    value = URL_TEXT_RE.sub("", value)
    return clip_utf16(" ".join(value.split()), limit)


def safe_public_url(value: object) -> Optional[str]:
    """Syntactic public HTTPS only; never resolve DNS or follow source links."""
    if not isinstance(value, str) or len(value) > 2048 or re.search(r"[\s\\\x00-\x1f\x7f\ud800-\udfff]", value):
        return None
    try:
        url = parse.urlsplit(value)
        host = (url.hostname or "").lower()
        if url.scheme != "https" or url.username is not None or url.password is not None or url.port is not None:
            return None
        if not HOST_RE.fullmatch(host) or PRIVATE_HOST_RE.search(host):
            return None
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            return None
        if any(SECRET_QUERY_RE.search(key) for key, _ in parse.parse_qsl(url.query, keep_blank_values=True)):
            return None
        path = parse.unquote(url.path)
        if RAW_LOT_RE.search(path):
            return None
        if any(re.fullmatch(r"(?:lot|lot_?id|lot_?no|raw|private)", key, re.I) for key, _ in parse.parse_qsl(url.query, keep_blank_values=True)):
            return None
        return parse.urlunsplit(("https", host, url.path, url.query, ""))
    except (ValueError, UnicodeError):
        return None


def valid_date(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        return False
    try:
        return dt.date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def chat_payload(history: List[Tuple[str, str]], current: str) -> dict:
    if not current.strip() or CONTROL_RE.search(current) or utf16_units(current) > MAX_MESSAGE:
        raise ValueError("invalid message")
    pairs = list(history[-4:])
    while True:
        messages = []
        for user, assistant in pairs:
            messages.extend(({"role": "user", "content": user}, {"role": "assistant", "content": assistant}))
        messages.append({"role": "user", "content": current})
        body = {"messages": messages, "consent": True}
        if sum(utf16_units(message["content"]) for message in messages) <= MAX_TOTAL and len(encode_json(body)) <= MAX_BODY:
            return body
        pairs.pop(0)


def encode_json(value: object) -> bytes:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode("utf-8")


def render_chat(data: object) -> Tuple[str, str]:
    if not isinstance(data, dict) or "error" in data or not valid_date(data.get("asof")):
        raise ValueError("invalid chat envelope")
    answer = data.get("answer")
    sources = data.get("sources")
    if not isinstance(answer, str) or not answer.strip() or CONTROL_RE.search(answer) or utf16_units(answer) > 12000:
        raise ValueError("invalid answer")
    if re.search(r"[a-z][a-z0-9+.-]*://|www\.|javascript:|data:", answer, re.I) or not isinstance(sources, list) or len(sources) > 32:
        raise ValueError("invalid sources")
    text = "자료 기준: " + data["asof"] + "\n\n" + clip_utf16(answer.strip(), 2600)
    seen = set()
    for source in sources:
        if not isinstance(source, dict):
            raise ValueError("invalid source")
        sid = source.get("id")
        title = label(source.get("title"), 180)
        url = safe_public_url(source.get("url"))
        if not isinstance(sid, str) or not re.fullmatch(r"S[1-9][0-9]{0,5}", sid) or not title:
            raise ValueError("invalid source identity")
        if not url or sid in seen:
            continue
        seen.add(sid)
        addition = "\n\n[" + sid + "] " + title + "\n" + url
        if utf16_units(text + addition) <= MAX_SEND:
            text += addition
    return clip_utf16(answer.strip(), MAX_MESSAGE), text


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class HttpResult:
    status: int
    data: object


class HttpTransport:
    def __init__(self):
        # Never inherit proxy settings, especially for the loopback chat request.
        self.opener = request.build_opener(request.ProxyHandler({}), NoRedirect())

    def _post(self, url: str, body: dict, headers: dict, timeout: int) -> HttpResult:
        try:
            req = request.Request(url, data=encode_json(body), headers=headers, method="POST")
            try:
                response = self.opener.open(req, timeout=timeout)
            except error.HTTPError as failure:
                response = failure
            with response:
                status_code = response.code
                if status_code in (401, 409):
                    return HttpResult(status_code, None)
                raw = response.read(MAX_RESPONSE + 1)
            if len(raw) > MAX_RESPONSE:
                raise TransportFailure()
            try:
                data = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeError):
                data = None
            return HttpResult(status_code, data)
        except Exception:
            raise TransportFailure() from None

    def telegram(self, token: str, method: str, payload: dict) -> HttpResult:
        if method not in ("getUpdates", "sendMessage") or not TOKEN_RE.fullmatch(token):
            raise TransportFailure()
        return self._post(TELEGRAM_ORIGIN + "/bot" + token + "/" + method, payload,
                          {"Content-Type": "application/json; charset=utf-8"}, 35 if method == "getUpdates" else 15)

    def chat(self, payload: dict) -> HttpResult:
        return self._post(CHAT_URL, payload, {"Content-Type": "application/json; charset=utf-8", "Origin": CHAT_ORIGIN}, 30)


def private_file(path: Path) -> int:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW
    fd = os.open(str(path), flags, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid() or info.st_nlink != 1:
            raise OSError("unsafe state file")
        os.fchmod(fd, 0o600)
        return fd
    except Exception:
        os.close(fd)
        raise


class PollerLock:
    def __init__(self, root: Path):
        self.fd = None
        try:
            self.fd = private_file(Path(root) / "work" / "auto" / "telegram_bot.lock")
            fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            self.close()
            raise StopBot("봇 잠금을 얻지 못했습니다. 기존 폴러와 잠금 파일 권한을 확인하세요.") from None

    def close(self):
        if self.fd is not None:
            os.close(self.fd)
            self.fd = None


class StateStore:
    """Private bot-owned offset, explicit subscriptions and delivery attempts only."""
    def __init__(self, root: Path):
        path = Path(root) / "work" / "auto" / "telegram_state.sqlite"
        fd = private_file(path)
        os.close(fd)
        self.con = sqlite3.connect(str(path), timeout=5)
        try:
            with self.con:
                self.con.execute("CREATE TABLE IF NOT EXISTS progress (id INTEGER PRIMARY KEY CHECK (id = 1), next_offset INTEGER NOT NULL, bot_id TEXT)")
                self.con.execute("INSERT OR IGNORE INTO progress (id, next_offset) VALUES (1, 0)")
                self.con.execute("CREATE TABLE IF NOT EXISTS subscriptions (user_id INTEGER PRIMARY KEY)")
                self.con.execute("CREATE TABLE IF NOT EXISTS delivery_attempts (date TEXT NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY (date, user_id))")
        except Exception:
            self.con.close()
            raise

    def bind_bot(self, bot_id: str):
        # The numeric token prefix is public bot identity, not a credential.
        # Never adopt nonempty unbound state or another bot's subscriptions.
        with self.con:
            owner = self.con.execute("SELECT bot_id FROM progress WHERE id = 1").fetchone()[0]
            if owner == bot_id:
                return
            if owner is not None:
                raise StopBot("전용 Telegram 상태가 다른 봇에 속해 있어 중지했습니다. 기존 상태를 자동으로 변경하지 않습니다.")
            has_attempts = self.con.execute("SELECT 1 FROM delivery_attempts LIMIT 1").fetchone() is not None
            if self.offset != 0 or self.subscribers() or has_attempts:
                raise StopBot("소유 봇을 확인할 수 없는 기존 Telegram 상태가 비어 있지 않아 중지했습니다. 운영자가 전용 상태를 확인해야 합니다.")
            self.con.execute("UPDATE progress SET bot_id = ? WHERE id = 1", (bot_id,))

    @property
    def offset(self) -> int:
        return self.con.execute("SELECT next_offset FROM progress WHERE id = 1").fetchone()[0]

    def advance(self, next_offset: int):
        with self.con:
            self.con.execute("UPDATE progress SET next_offset = MAX(next_offset, ?) WHERE id = 1", (next_offset,))

    def subscribers(self) -> set:
        return {row[0] for row in self.con.execute("SELECT user_id FROM subscriptions")}

    def subscribe(self, user_id: int):
        with self.con:
            self.con.execute("INSERT OR IGNORE INTO subscriptions VALUES (?)", (user_id,))

    def unsubscribe(self, user_id: int):
        with self.con:
            self.con.execute("DELETE FROM subscriptions WHERE user_id = ?", (user_id,))

    def retain_allowed(self, allowed: FrozenSet[int]):
        with self.con:
            for user_id in self.subscribers() - allowed:
                self.con.execute("DELETE FROM subscriptions WHERE user_id = ?", (user_id,))

    def reserve_delivery(self, date: str, user_id: int) -> bool:
        with self.con:
            cursor = self.con.execute("INSERT OR IGNORE INTO delivery_attempts VALUES (?, ?)", (date, user_id))
        return cursor.rowcount == 1

    def close(self):
        self.con.close()


def seoul_today() -> str:
    return dt.datetime.now(dt.timezone.utc).astimezone(KST).date().isoformat()


def read_bounded(path: Path, limit: int) -> str:
    with path.open("r", encoding="utf-8") as stream:
        text = stream.read(limit + 1)
    if len(text) > limit:
        raise ValueError("oversized publication")
    return text


def publication_complete(root: Path, date: str) -> bool:
    if not valid_date(date):
        return False
    try:
        text = read_bounded(Path(root) / "work" / "logs" / ("auto_daily_" + date + ".log"), 4 * 1024 * 1024)
    except (OSError, ValueError, UnicodeError):
        return False
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    return bool(lines and "web: FAILED" not in text
                and "web: data copied into outputs/artrend-web/data" in lines
                and re.fullmatch(r"== done " + re.escape(date) + r"(?: [0-9]{2}:[0-9]{2}:[0-9]{2})?", lines[-1]))


def daily_briefing(root: Path, date: str) -> Optional[str]:
    if not publication_complete(root, date):
        return None
    directory = Path(root) / "outputs" / "artrend-web" / "data" / date
    try:
        # The authoring validator reuses our URL/date helpers; import lazily.
        from .editorial_briefing import validate_briefing

        for edition, _ in EDITIONS:
            page = json.loads(read_bounded(directory / (edition + ".json"), 8 * 1024 * 1024))
            if not isinstance(page, dict) or page.get("date") != date or page.get("edition") != edition:
                return None
        document = validate_briefing(json.loads(read_bounded(directory / "editorial_briefing.json", 1024 * 1024)), date)
    except (OSError, ValueError, UnicodeError, RecursionError):
        return None
    # Recheck the completion marker after reading, in case publication restarted.
    if not publication_complete(root, date):
        return None
    parts = ["ARTREND 오늘의 브리핑 · " + date + " (서울)"]
    note = ("읽는 관점·눈여겨볼 점은 편집 해석·판단입니다. "
            "별도로 명시한 행사일 외 날짜는 게시일 기준입니다.")
    used = utf16_units(parts[0] + "\n\n" + note)
    regions = dict(EDITIONS)
    for item in document["items"]:
        lines = [str(len(parts)) + ". " + item["title"] + " | " + regions[item["region"]],
                 "핵심 소식: " + item["event"],
                 "왜 주목할까: " + item["why"],
                 "읽는 관점: " + item["reading"],
                 "눈여겨볼 점: " + item["takeaway"], "", "출처"]
        for source in item["sources"]:
            lines.extend((source["title"] + " · " + source["date"], source["url"]))
        text = "\n".join(lines)
        addition = utf16_units("\n\n" + text)
        # Share the budget across topics, keeping each issue and its links whole.
        if used + addition <= MAX_SEND:
            parts.append(text)
            used += addition
    if len(parts) == 1:
        return None
    return "\n\n".join(parts + [note])


class TelegramBot:
    def __init__(self, root: Optional[Path] = None, transport=None, state=None,
                 config_loader: Optional[Callable[[], Config]] = None,
                 clock: Callable[[], float] = time.monotonic,
                 sleeper: Callable[[float], None] = time.sleep,
                 date_provider: Callable[[], str] = seoul_today):
        self.root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
        self.load_config = config_loader if config_loader is not None else lambda: load_config(self.root)
        self.config = self.load_config()
        self.transport = transport if transport is not None else HttpTransport()
        self.state = state if state is not None else StateStore(self.root)
        self.state.bind_bot(self.config.token.partition(":")[0])
        self.clock, self.sleep, self.today = clock, sleeper, date_provider
        self.consented = set()
        self.histories: Dict[int, List[Tuple[str, str]]] = {}
        self.requests: Dict[int, Deque[float]] = {}
        self.telegram_not_before = 0.0
        self.poll_not_before = 0.0
        self.poll_failures = 0
        self.state.retain_allowed(self.config.allowed_ids)

    def reload_config(self):
        config = self.load_config()
        if config.token != self.config.token:
            raise StopBot("봇 토큰이 변경되어 중지했습니다. 동일 봇인지 확인하고 재시작하세요. 다른 봇으로 바꿀 때는 전용 Telegram 상태를 별도로 초기화해야 합니다.")
        self.config = config
        allowed = self.config.allowed_ids
        self.consented.intersection_update(allowed)
        self.histories = {uid: pairs for uid, pairs in self.histories.items() if uid in allowed}
        self.requests = {uid: times for uid, times in self.requests.items() if uid in allowed}
        self.state.retain_allowed(allowed)

    def telegram(self, method: str, payload: dict):
        try:
            result = self.transport.telegram(self.config.token, method, payload)
        except Exception:
            return None
        if not isinstance(result, HttpResult):
            return None
        data = result.data if isinstance(result.data, dict) else {}
        code = data.get("error_code") if type(data.get("error_code")) is int else None
        if result.status == 401 or code == 401:
            raise StopBot("Telegram이 봇 토큰을 거부했습니다(401). 토큰 설정을 확인하세요.")
        if result.status == 409 or code == 409:
            raise StopBot("Telegram 폴링 충돌(409)입니다. 다른 폴러 또는 웹훅을 중지하세요.")
        if result.status == 429 or code == 429:
            parameters = data.get("parameters") if isinstance(data.get("parameters"), dict) else {}
            retry = parameters.get("retry_after")
            retry = max(1, retry) if type(retry) is int else 30
            if retry > MAX_TELEGRAM_WAIT:
                raise StopBot("Telegram 대기 요청(429)이 안전 한도를 초과하여 중지했습니다. 자동 재시도하지 않습니다.")
            self.telegram_not_before = max(self.telegram_not_before, self.clock() + retry)
            return None
        if result.status != 200 or data.get("ok") is not True:
            return None
        value = data.get("result")
        if method == "getUpdates":
            return value if isinstance(value, list) and len(value) <= 100 else None
        return value if isinstance(value, dict) and positive_id(value.get("message_id")) else None

    def send(self, user_id: int, text: str) -> bool:
        if self.clock() < self.telegram_not_before:
            return False
        if CONTROL_RE.search(text) or utf16_units(text) > MAX_SEND:
            return False
        return self.telegram("sendMessage", {"chat_id": user_id, "text": text,
                                             "link_preview_options": {"is_disabled": True}}) is not None

    def reserve_request(self, user_id: int) -> bool:
        now = self.clock()
        attempts = self.requests.setdefault(user_id, deque())
        while attempts and attempts[0] <= now - 60:
            attempts.popleft()
        if len(attempts) >= 3:
            return False
        attempts.append(now)
        return True

    def process_update(self, update: object):
        if not isinstance(update, dict) or any(key in update for key in ("edited_message", "channel_post", "edited_channel_post")):
            return
        message = update.get("message")
        if not isinstance(message, dict):
            return
        sender, chat = message.get("from"), message.get("chat")
        if not isinstance(sender, dict) or not isinstance(chat, dict) or sender.get("is_bot") is not False or chat.get("type") != "private":
            return
        user_id = sender.get("id")
        if not positive_id(user_id) or not positive_id(chat.get("id")) or user_id != chat["id"]:
            return
        text = message.get("text")
        if not isinstance(text, str) or not text.strip() or CONTROL_RE.search(text):
            return
        text = text.strip()
        first = text.split(None, 1)[0]
        command = first.split("@", 1)[0].lower() if first.startswith("/") else None
        if user_id not in self.config.allowed_ids:
            if command in ("/start", "/id"):
                self.send(user_id, "내 Telegram ID: " + str(user_id) + "\n승인 대기 중입니다. 운영자에게 이 숫자 ID를 전달하세요. 승인 전에는 콘텐츠·AI·구독을 이용할 수 없습니다.")
            return
        if command in ("/start", "/help", "/id", "/consent", "/clear", "/stop", "/subscribe", "/brief"):
            if command == "/start":
                self.send(user_id, START)
            elif command == "/help":
                self.send(user_id, HELP + "\n\n" + QUOTAS)
            elif command == "/id":
                self.send(user_id, "내 Telegram ID: " + str(user_id))
            elif command == "/consent":
                self.consented.add(user_id)
                self.send(user_id, "Telegram·Google 처리 및 제품 개선 가능성 안내에 따라 AI 전송에 동의했습니다. 비밀·개인정보는 입력하지 마세요. /stop으로 철회할 수 있습니다. 브리핑 구독은 별도 /subscribe입니다.")
            elif command == "/clear":
                self.histories.pop(user_id, None)
                self.send(user_id, "대화 기록만 삭제했습니다. AI 동의·브리핑 구독·요청 한도는 그대로입니다.")
            elif command == "/stop":
                self.consented.discard(user_id)
                self.histories.pop(user_id, None)
                self.state.unsubscribe(user_id)
                self.send(user_id, "AI 동의·대화를 삭제하고 일일 브리핑 구독을 해지했습니다.")
            elif command == "/subscribe":
                self.state.subscribe(user_id)
                self.send(user_id, "일일 브리핑을 신청했습니다. 서울 기준 오늘 이후 게시 완료분만 보냅니다. 날짜별 1회 시도하며 실패·불확실한 발송은 자동 재시도하지 않습니다. /stop으로 해지, /brief로 직접 확인하세요.")
            elif command == "/brief":
                self.send(user_id, daily_briefing(self.root, self.today()) or NOT_READY)
            return
        if command:
            self.send(user_id, HELP)
            return
        if user_id not in self.consented:
            self.send(user_id, "AI 전송 전 /start의 Telegram·Google 처리·제품 개선 안내를 읽고 /consent로 명시적으로 동의해 주세요. 비밀·개인정보는 보내지 마세요.")
            return
        try:
            payload = chat_payload(self.histories.get(user_id, []), text)
        except ValueError:
            self.send(user_id, "질문은 공백이 아닌 1~1500자(UTF-16 기준)로 작성해 주세요.")
            return
        if self.clock() < self.telegram_not_before:
            return
        if not self.reserve_request(user_id):
            self.send(user_id, "이 사용자의 분당 3회 요청 한도입니다. 잠시 후 직접 다시 질문하세요. " + QUOTAS)
            return
        try:
            result = self.transport.chat(payload)
            if not isinstance(result, HttpResult) or result.status != 200:
                raise ValueError("chat failed")
            assistant, rendered = render_chat(result.data)
        except Exception:
            self.send(user_id, AI_FAILURE)
            return
        self.reload_config()
        if user_id not in self.config.allowed_ids or user_id not in self.consented:
            return
        if self.send(user_id, rendered):
            # Keep only the context actually used, plus this complete successful exchange.
            messages = payload["messages"][:-1]
            pairs = [(messages[i]["content"], messages[i + 1]["content"]) for i in range(0, len(messages), 2)]
            self.histories[user_id] = (pairs + [(text, assistant)])[-4:]

    def deliver_daily(self):
        self.reload_config()
        if self.clock() < self.telegram_not_before:
            return
        recipients = self.state.subscribers() & self.config.allowed_ids
        if not recipients:
            return
        date = self.today()
        text = daily_briefing(self.root, date)
        if not text:
            return
        for user_id in sorted(recipients):
            self.reload_config()
            if self.clock() < self.telegram_not_before or self.today() != date:
                break
            if user_id not in self.config.allowed_ids or user_id not in self.state.subscribers():
                continue
            if self.state.reserve_delivery(date, user_id):
                sent = self.send(user_id, text)
                print(f"Telegram daily delivery date={date} recipient={user_id} status={'sent' if sent else 'unconfirmed'}", flush=True)

    def poll_once(self):
        self.reload_config()
        delay = max(self.telegram_not_before, self.poll_not_before) - self.clock()
        if delay > 0:
            self.sleep(min(delay, 5))
            self.deliver_daily()
            return
        updates = self.telegram("getUpdates", {"offset": self.state.offset, "timeout": 25,
                                                "limit": 100, "allowed_updates": ["message"]})
        if updates is None:
            self.poll_failures = min(self.poll_failures + 1, 6)
            self.poll_not_before = self.clock() + min(60, 2 ** self.poll_failures)
        else:
            self.poll_failures = 0
            self.poll_not_before = 0
            updates = [item for item in updates if isinstance(item, dict)
                       and type(item.get("update_id")) is int and 0 <= item["update_id"] < MAX_ID]
            for update in sorted(updates, key=lambda item: item["update_id"]):
                if update["update_id"] < self.state.offset:
                    continue
                self.reload_config()
                # Durable acknowledgement before any command, external AI call or send.
                self.state.advance(update["update_id"] + 1)
                self.process_update(update)
                if self.clock() < self.telegram_not_before:
                    break
        self.deliver_daily()

    def run(self):
        while True:
            self.poll_once()


def main(argv=None, root: Optional[Path] = None) -> int:
    parser = argparse.ArgumentParser(description="지정 사용자 전용 ARTREND Telegram 폴러")
    parser.add_argument("--check", action="store_true", help="설정 존재·형식만 확인 (네트워크·상태 파일 접근 없음)")
    args = parser.parse_args(argv)
    root = Path(root) if root is not None else Path(__file__).resolve().parents[1]
    lock = state = None
    try:
        config = load_config(root)
        if args.check:
            print("Telegram 토큰 설정 있음(연결·권한·결제 검증 아님). 승인 ID " + str(len(config.allowed_ids)) + "개.")
            if not config.allowed_ids:
                print("승인 대기 모드: 비공개 /start·/id만 허용합니다.")
            return 0
        lock = PollerLock(root)
        state = StateStore(root)
        TelegramBot(root=root, state=state).run()
    except ConfigError as failure:
        print(str(failure), file=sys.stderr)
        return 2
    except StopBot as failure:
        print(str(failure), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    except Exception:
        print("봇을 안전하게 중지했습니다. 로컬 서버·설정·전용 상태 파일 권한을 확인하세요. 오류 상세는 보안상 표시하지 않습니다.", file=sys.stderr)
        return 1
    finally:
        for resource in (state, lock):
            if resource is not None:
                try:
                    resource.close()
                except Exception:
                    print("봇 자원 정리를 완료하지 못했습니다. 전용 상태 파일과 잠금을 확인하세요.", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
