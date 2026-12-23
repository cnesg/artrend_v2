import copy
import datetime as dt
import io
import json
from pathlib import Path
import stat
import tempfile
import unittest
from collections import deque
from contextlib import redirect_stderr, redirect_stdout
from unittest.mock import Mock, patch

from artrend_mag import telegram_bot as tb


TOKEN = "123456:TEST_TOKEN_NOT_A_REAL_SECRET"
DATE = "2026-11-30"
SECRET = "never-display-this-secret-or-https://private.example.org/token"


def update(user_id=101, text="hello", update_id=1, **message_changes):
    message = {"from": {"id": user_id, "is_bot": False},
               "chat": {"id": user_id, "type": "private"}, "text": text}
    message.update(message_changes)
    return {"update_id": update_id, "message": message}


def ok_updates(items):
    return tb.HttpResult(200, {"ok": True, "result": items})


def answer(text="공개 메타데이터 답변 [S1]."):
    return tb.HttpResult(200, {"answer": text, "asof": DATE,
                               "sources": [{"id": "S1", "title": "공개 기사",
                                            "url": "https://news.example.org/story"}]})


def editorial_document(date=DATE):
    published = (dt.date.fromisoformat(date) - dt.timedelta(days=1)).isoformat()
    return {"date": date, "items": [
        {"title": "천과 언어를 엮는 새 전시", "region": "KR",
         "event": "미술관이 천에 속담을 새긴 작품과 새 직물 연작을 한자리에서 공개했다.",
         "why": "생활 도구로 쓰던 재료와 일상의 말이 미술관 안에서 만나는 구성이 핵심이다.",
         "reading": "천의 물성과 속담의 언어를 나란히 보면 익숙한 재료가 낯선 의미로 바뀌는 긴장이 드러난다.",
         "takeaway": "재료의 새로움보다 직물의 짜임과 문장이 서로 어긋나는 지점을 비교해 보자.",
         "sources": [{"title": "미술관의 직물 연작 전시 안내", "date": published,
                      "url": "https://museum.example.org/textile/exhibition"},
                     {"title": "속담과 바느질에 관한 작가 인터뷰", "date": date,
                      "url": "https://news.example.org/textile/interview"}]},
        {"title": "공동 창작의 기록을 다시 놓다", "region": "EUROPE",
         "event": "기록관이 두 퍼포먼스 작가의 공동 작업 영상과 각자의 초기 기록을 함께 소개했다.",
         "why": "대표 장면뿐 아니라 공동 작업 이전의 실험을 같은 동선에서 살펴보는 구성이다.",
         "reading": "한 사람의 명성보다 협업 과정에서 신체와 신뢰가 어떤 역할을 맡았는지 읽을 수 있다.",
         "takeaway": "완성된 공연의 이미지와 연습 기록의 차이에 주목하며 창작의 분담을 살펴보자.",
         "sources": [{"title": "공동 작업 영상 아카이브 공개 안내", "date": published,
                      "url": "https://archive.example.org/performance/program"}]},
        {"title": "지역 수장고를 여는 보존 프로그램", "region": "KR",
         "event": "지역 미술관이 종이 작품의 수장 방식과 복원 과정을 설명하는 공개 프로그램을 마련했다.",
         "why": "전시장 밖에서 이루어지는 보존의 선택을 관객과 공유한다는 점이 이번 기획의 특징이다.",
         "reading": "손상을 지우는 일과 작품이 거쳐 온 시간을 남기는 일 사이의 균형을 생각하게 한다.",
         "takeaway": "복원 전후의 외형뿐 아니라 보존팀이 개입 범위를 정하는 기준을 질문해 보자.",
         "sources": [{"title": "종이 작품 보존실 공개 프로그램 공지", "date": date,
                      "url": "https://museum.example.org/conservation/open-studio"}]},
        {"title": "대학 컬렉션 매각과 공동체의 기억", "region": "AMERICAS",
         "event": "대학이 소장 회화 매각 계획을 밝히자 동문들이 작품의 교육적 역할을 논의했다.",
         "why": "기관의 재정 운용과 학생들이 접해 온 문화유산의 접근성 문제가 함께 놓였다.",
         "reading": "작품을 재원으로 보는 판단과 공동체의 기억으로 보는 시각이 충돌하는 사안이다.",
         "takeaway": "매각 금액의 크기만 보지 말고 이후 공개 접근을 유지할 조건이 있는지 확인하자.",
         "sources": [{"title": "대학 소장 회화의 공개 접근과 매각 논의", "date": published,
                      "url": "https://news.example.org/campus/collection"}]},
    ]}


def publication(root, date=DATE, log=None):
    directory = root / "outputs" / "artrend-web" / "data" / date
    directory.mkdir(parents=True, exist_ok=True)
    for edition, _ in tb.EDITIONS:
        page = {
            "date": date, "edition": edition, "publishable": False,
            "briefing": {"major": [
                {"rank": index + 1, "headline": edition + " 주요 소식 " + str(index + 1),
                 "lead": "포함되면 안 되는 인과 해석", "summary": "본문은 보내지 않는다",
                 "so_what": "판매가 늘어 작품의 가치가 증명됐다",
                 "sources": [{"url": "https://news.example.org/" + edition + "/story" + str(index + 1)}]}
                for index in range(3)]},
            "top": {"trending": [{"title": "대체 전시 제목", "url": "https://museum.example.org/show"}], "hero": []},
            "artists": [{"name": edition + " 제목만 있는 작가", "summary": ["근거 없는 작가 요약"],
                         "why": ["일반적인 시사점"]}],
            "rookie": {"people": [], "awards": []},
        }
        if edition == "KR":
            page["rookie"] = {
                "people": [{"name": "신진 작가", "watch": True, "status": "관찰 후보", "award": "공개 신진상"}],
                "awards": [{"award": "공개 신진상", "url": "https://museum.example.org/awards/new"}],
            }
        (directory / (edition + ".json")).write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
    (directory / "editorial_briefing.json").write_text(json.dumps(editorial_document(date), ensure_ascii=False), encoding="utf-8")
    log_path = root / "work" / "logs" / ("auto_daily_" + date + ".log")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    if log is None:
        log = "== start " + date + "\nweb: data copied into outputs/artrend-web/data\n== done " + date + " 08:55:50\n"
    log_path.write_text(log, encoding="utf-8")


class FakeClock:
    def __init__(self):
        self.value = 1000.0
        self.sleeps = []

    def __call__(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds


class FakeTransport:
    def __init__(self):
        self.polls = deque()
        self.answers = deque()
        self.send_results = deque()
        self.sent = []
        self.chat_calls = []
        self.poll_calls = []
        self.on_chat = None
        self.on_send = None

    def resolve(self, value):
        if isinstance(value, Exception):
            raise value
        return value

    def telegram(self, token, method, payload):
        if method == "getUpdates":
            self.poll_calls.append(copy.deepcopy(payload))
            return self.resolve(self.polls.popleft()) if self.polls else ok_updates([])
        if method != "sendMessage":
            raise AssertionError("unexpected Telegram method")
        self.sent.append(copy.deepcopy(payload))
        if self.on_send:
            self.on_send(payload)
        if self.send_results:
            return self.resolve(self.send_results.popleft())
        return tb.HttpResult(200, {"ok": True, "result": {"message_id": len(self.sent)}})

    def chat(self, payload):
        self.chat_calls.append(copy.deepcopy(payload))
        if self.on_chat:
            self.on_chat(payload)
        return self.resolve(self.answers.popleft()) if self.answers else answer()


class TemporaryRootTest(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)


class ConfigTest(TemporaryRootTest):
    def config_file(self, text):
        path = self.root / "work" / "auto" / "telegram.env"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def test_dotenv_quotes_comments_and_numeric_allowlist(self):
        self.config_file("# local config\nexport TELEGRAM_BOT_TOKEN='" + TOKEN + "' # comment\n"
                         'TELEGRAM_ALLOWED_USER_IDS="101, 202,101"\nIGNORED=value\n')
        config = tb.load_config(self.root)
        self.assertEqual(config.token, TOKEN)
        self.assertEqual(config.allowed_ids, frozenset({101, 202}))
        self.assertNotIn(TOKEN, repr(config))

    def test_absent_allowlist_is_pending_mode(self):
        self.config_file("TELEGRAM_BOT_TOKEN=" + TOKEN)
        self.assertEqual(tb.load_config(self.root).allowed_ids, frozenset())

    def test_allowlist_fails_closed_without_username_or_shell_evaluation(self):
        for ids in ("@username", "101,", "-1", "0", "1.5", "True", "101; echo bad", "$(echo 101)", "9223372036854775808"):
            with self.subTest(ids=ids):
                self.config_file("TELEGRAM_BOT_TOKEN=" + TOKEN + "\nTELEGRAM_ALLOWED_USER_IDS=" + ids)
                with self.assertRaises(tb.ConfigError):
                    tb.load_config(self.root)

    def test_token_and_parser_errors_never_echo_values(self):
        for value in ("", SECRET, "$(echo " + TOKEN + ")", "'" + TOKEN + "' ; shell", "'" + TOKEN):
            self.config_file("TELEGRAM_BOT_TOKEN=" + value)
            with self.assertRaises(tb.ConfigError) as caught:
                tb.load_config(self.root)
            self.assertNotIn(TOKEN, str(caught.exception))
            self.assertNotIn(SECRET, str(caught.exception))
        self.config_file("TELEGRAM_BOT_TOKEN=" + TOKEN + "\nTELEGRAM_BOT_TOKEN=" + TOKEN)
        with self.assertRaises(tb.ConfigError):
            tb.load_config(self.root)

    def test_check_only_reads_config_without_network_db_or_lock(self):
        self.config_file("TELEGRAM_BOT_TOKEN=" + TOKEN)
        output = io.StringIO()
        with patch.object(tb, "StateStore", side_effect=AssertionError("DB forbidden")), \
                patch.object(tb, "PollerLock", side_effect=AssertionError("lock forbidden")), \
                patch.object(tb, "HttpTransport", side_effect=AssertionError("network forbidden")), \
                redirect_stdout(output):
            self.assertEqual(tb.main(["--check"], root=self.root), 0)
        self.assertIn("승인 대기", output.getvalue())
        self.assertNotIn(TOKEN, output.getvalue())
        self.assertFalse((self.root / "work" / "auto" / "telegram_state.sqlite").exists())
        self.assertFalse((self.root / "work" / "auto" / "telegram_bot.lock").exists())

    def test_missing_token_exits_clearly_without_network(self):
        output = io.StringIO()
        with patch.object(tb, "HttpTransport") as network, redirect_stderr(output):
            self.assertEqual(tb.main(["--check"], root=self.root), 2)
        network.assert_not_called()
        self.assertIn("TELEGRAM_BOT_TOKEN", output.getvalue())

    def test_main_sanitizes_unexpected_failures(self):
        self.config_file("TELEGRAM_BOT_TOKEN=" + TOKEN)
        output = io.StringIO()
        with patch.object(tb, "PollerLock"), patch.object(tb, "StateStore"), \
                patch.object(tb.TelegramBot, "run", side_effect=RuntimeError(SECRET)), \
                patch.object(tb, "HttpTransport"), redirect_stderr(output):
            self.assertEqual(tb.main([], root=self.root), 1)
        self.assertNotIn(SECRET, output.getvalue())
        self.assertNotIn(TOKEN, output.getvalue())
        self.assertNotIn("Traceback", output.getvalue())


class StateTest(TemporaryRootTest):
    def store(self):
        store = tb.StateStore(self.root)
        self.addCleanup(store.close)
        return store

    def test_state_is_private_and_contains_only_delivery_metadata(self):
        store = self.store()
        path = self.root / "work" / "auto" / "telegram_state.sqlite"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        names = {row[0] for row in store.con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        self.assertEqual(names, {"progress", "subscriptions", "delivery_attempts"})
        store.advance(20)
        store.advance(10)
        self.assertEqual(store.offset, 20)

    def test_attempt_and_subscription_commit_survive_recreation(self):
        first = self.store()
        first.subscribe(101)
        first.advance(42)
        self.assertTrue(first.reserve_delivery(DATE, 101))
        first.close()
        second = self.store()
        self.assertEqual(second.offset, 42)
        self.assertEqual(second.subscribers(), {101})
        self.assertFalse(second.reserve_delivery(DATE, 101))
        self.assertTrue(second.reserve_delivery("2026-12-01", 101))

    def test_bot_ownership_matching_identity_and_mismatch_do_not_expose_token(self):
        store = self.store()
        store.bind_bot("123456")
        store.subscribe(101)
        store.advance(8)
        before = list(store.con.iterdump())
        store.bind_bot("123456")
        self.assertEqual(list(store.con.iterdump()), before)
        with self.assertRaises(tb.StopBot):
            store.bind_bot("654321")
        self.assertEqual(list(store.con.iterdump()), before)
        self.assertNotIn(TOKEN, "\n".join(before))
        store.close()
        reopened = self.store()
        reopened.bind_bot("123456")
        self.assertEqual(reopened.offset, 8)
        self.assertEqual(reopened.subscribers(), {101})

    def test_nonempty_unbound_state_cannot_be_adopted(self):
        for kind in ("offset", "subscription", "attempt"):
            with self.subTest(kind=kind):
                store = tb.StateStore(self.root / kind)
                self.addCleanup(store.close)
                if kind == "offset":
                    store.advance(1)
                elif kind == "subscription":
                    store.subscribe(101)
                else:
                    store.reserve_delivery(DATE, 101)
                before = list(store.con.iterdump())
                with self.assertRaises(tb.StopBot):
                    store.bind_bot("123456")
                self.assertEqual(list(store.con.iterdump()), before)

    def test_lock_prevents_competing_pollers(self):
        first = tb.PollerLock(self.root)
        self.addCleanup(first.close)
        path = self.root / "work" / "auto" / "telegram_bot.lock"
        self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with self.assertRaises(tb.StopBot):
            tb.PollerLock(self.root)
        first.close()
        second = tb.PollerLock(self.root)
        second.close()

    def test_state_symlink_does_not_touch_target(self):
        auto = self.root / "work" / "auto"
        auto.mkdir(parents=True)
        target = self.root / "existing-file"
        target.write_text("leave unchanged", encoding="utf-8")
        (auto / "telegram_state.sqlite").symlink_to(target)
        with self.assertRaises(OSError):
            self.store()
        self.assertEqual(target.read_text(encoding="utf-8"), "leave unchanged")


class TransportTest(unittest.TestCase):
    def transport(self, raw=b"{}", code=200):
        response = Mock()
        response.code = code
        response.read.return_value = raw
        response.__enter__ = Mock(return_value=response)
        response.__exit__ = Mock(return_value=False)
        opener = Mock()
        opener.open.return_value = response
        with patch.object(tb.request, "build_opener", return_value=opener) as builder:
            transport = tb.HttpTransport()
        self.assertEqual(builder.call_args.args[0].proxies, {})
        self.assertIsInstance(builder.call_args.args[1], tb.NoRedirect)
        return transport, opener, response

    def test_chat_is_fixed_loopback_post_with_matching_origin(self):
        transport, opener, _ = self.transport()
        transport.chat({"messages": [{"role": "user", "content": "질문"}], "consent": True})
        req = opener.open.call_args.args[0]
        self.assertEqual(req.full_url, "http://localhost:3000/api/chat")
        self.assertEqual(req.get_header("Origin"), "http://localhost:3000")
        self.assertEqual(req.get_method(), "POST")
        self.assertEqual(opener.open.call_args.kwargs["timeout"], 30)
        self.assertEqual(json.loads(req.data)["consent"], True)

    def test_telegram_https_fixed_method_and_bounded_timeouts(self):
        transport, opener, _ = self.transport()
        for method, timeout in (("getUpdates", 35), ("sendMessage", 15)):
            transport.telegram(TOKEN, method, {})
            self.assertEqual(opener.open.call_args.args[0].full_url,
                             "https://api.telegram.org/bot" + TOKEN + "/" + method)
            self.assertEqual(opener.open.call_args.kwargs["timeout"], timeout)
        with self.assertRaises(tb.TransportFailure):
            transport.telegram(TOKEN, "https://evil.example.org", {})
        self.assertIsNone(tb.NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.example.org"))

    def test_invalid_or_oversized_envelopes_are_bounded(self):
        transport, _, response = self.transport(b"not JSON", 403)
        self.assertEqual(transport.chat({}), tb.HttpResult(403, None))
        response.read.assert_called_once_with(tb.MAX_RESPONSE + 1)
        response.read.return_value = b"x" * (tb.MAX_RESPONSE + 1)
        with self.assertRaises(tb.TransportFailure):
            transport.chat({})

    def test_fatal_http_status_does_not_depend_on_readable_error_body(self):
        for status_code in (401, 409):
            transport, _, response = self.transport(code=status_code)
            response.read.side_effect = RuntimeError(SECRET)
            self.assertEqual(transport.telegram(TOKEN, "getUpdates", {}), tb.HttpResult(status_code, None))
            response.read.assert_not_called()

    def test_transport_exception_contains_no_original_secret(self):
        transport, opener, _ = self.transport()
        opener.open.side_effect = RuntimeError(SECRET + TOKEN)
        with self.assertRaises(tb.TransportFailure) as caught:
            transport.telegram(TOKEN, "getUpdates", {})
        self.assertEqual(str(caught.exception), "")
        self.assertTrue(caught.exception.__suppress_context__)


class RenderingTest(unittest.TestCase):
    def test_roles_last_four_complete_exchanges_plus_current(self):
        history = [("u" + str(i), "a" + str(i)) for i in range(8)]
        payload = tb.chat_payload(history, "current")
        messages = payload["messages"]
        self.assertEqual([item["role"] for item in messages], ["user", "assistant"] * 4 + ["user"])
        self.assertEqual(messages[0]["content"], "u4")
        self.assertEqual(messages[-1]["content"], "current")
        self.assertIs(payload["consent"], True)

    def test_utf8_limit_drops_whole_oldest_pairs_not_individual_roles(self):
        history = [(str(i) + "가" * 1099, "나" * 1100) for i in range(4)]
        payload = tb.chat_payload(history, "다" * 1100)
        messages = payload["messages"]
        self.assertEqual(len(messages), 7)
        self.assertTrue(messages[0]["content"].startswith("1"))
        self.assertLessEqual(len(tb.encode_json(payload)), 24 * 1024)
        self.assertLessEqual(sum(tb.utf16_units(item["content"]) for item in messages), 10000)
        self.assertEqual([item["role"] for item in messages], ["user", "assistant"] * 3 + ["user"])

    def test_total_utf16_and_each_message_limits(self):
        history = [("x" * 1500, "y" * 1500) for _ in range(4)]
        messages = tb.chat_payload(history, "z" * 1500)["messages"]
        self.assertEqual(len(messages), 5)
        for invalid in ("x" * 1501, "𝄞" * 751, " ", "bad\x00", "bad\ud800"):
            with self.subTest(value=repr(invalid[:10])):
                with self.assertRaises(ValueError):
                    tb.chat_payload([], invalid)
        self.assertEqual(tb.utf16_units(tb.chat_payload([], "𝄞" * 750)["messages"][0]["content"]), 1500)

    def test_public_source_urls_reject_private_signed_and_raw_lots(self):
        for url in ("http://news.example.org/a", "https://localhost/a", "https://127.0.0.1/a",
                    "https://[::1]/a", "https://host.internal/a", "https://host.local/a", "https://user:pass@news.example.org/a",
                    "https://news.example.org:443/a", "https://news.example.org/a?token=secret",
                    "https://news.example.org/a?api_key=x", "https://auction.example.org/lot/123",
                    "https://auction.example.org/%6cotfinder/123", "https://news.example.org/a?lotId=12",
                    "https://news.example.org/private/a", "https://news.example.org./a", "https://news.example.org/a\n"):
            with self.subTest(url=url):
                self.assertIsNone(tb.safe_public_url(url))
        self.assertEqual(tb.safe_public_url("https://news.example.org/story?id=1#section"),
                         "https://news.example.org/story?id=1")

    def test_chat_rendering_plain_text_bounded_by_utf16_with_unbroken_links(self):
        data = answer("𝄞" * 2800 + " [S1]").data
        data["sources"] += [{"id": "S" + str(i), "title": "기사" * 150,
                             "url": "https://news.example.org/" + "a" * 180} for i in range(2, 10)]
        stored, rendered = tb.render_chat(data)
        self.assertLessEqual(tb.utf16_units(stored), 1500)
        self.assertLessEqual(tb.utf16_units(rendered), 3900)
        self.assertIn("자료 기준: " + DATE, rendered)
        self.assertIn("https://news.example.org/story", rendered)
        self.assertFalse(tb.CONTROL_RE.search(rendered))
        for line in rendered.splitlines():
            if line.startswith("https://"):
                self.assertIsNotNone(tb.safe_public_url(line))

    def test_chat_invalid_envelopes_and_unsafe_sources(self):
        invalid = [None, [], {}, {"error": SECRET}, {"answer": "x", "sources": [], "asof": "2026-02-30"},
                   {"answer": "x", "sources": {}, "asof": DATE},
                   {"answer": "https://localhost/secret", "sources": [], "asof": DATE},
                   {"answer": "bad\ud800", "sources": [], "asof": DATE}]
        for data in invalid:
            with self.subTest(data=repr(data)):
                with self.assertRaises(ValueError):
                    tb.render_chat(data)
        data = answer().data
        data["sources"].append({"id": "S2", "title": "private", "url": "https://localhost/a"})
        _, rendered = tb.render_chat(data)
        self.assertNotIn("localhost", rendered)


class BotTest(TemporaryRootTest):
    def setUp(self):
        super().setUp()
        self.config = tb.Config(TOKEN, frozenset({101, 202}))
        self.clock = FakeClock()
        self.transport = FakeTransport()
        self.state = self.new_state()
        self.date = DATE
        self.bot = self.new_bot()

    def new_state(self):
        store = tb.StateStore(self.root)
        self.addCleanup(store.close)
        return store

    def new_bot(self, transport=None, state=None):
        return tb.TelegramBot(root=self.root, transport=transport or self.transport, state=state or self.state,
                              config_loader=lambda: self.config, clock=self.clock, sleeper=self.clock.sleep,
                              date_provider=lambda: self.date)

    def command(self, user_id, text):
        self.bot.process_update(update(user_id, text))

    def test_unknown_users_get_only_their_own_id_and_pending_message(self):
        self.config = tb.Config(TOKEN, frozenset())
        self.bot.reload_config()
        for text in ("/start", "/id"):
            self.command(303, text)
            self.assertIn("303", self.transport.sent[-1]["text"])
            self.assertIn("승인 대기", self.transport.sent[-1]["text"])
            self.assertNotIn("101", self.transport.sent[-1]["text"])
        count = len(self.transport.sent)
        for text in ("prompt", "/consent", "/subscribe", "/brief", "/help"):
            self.command(303, text)
        self.assertEqual(len(self.transport.sent), count)
        self.assertEqual(self.transport.chat_calls, [])
        self.assertEqual(self.state.subscribers(), set())
        self.assertEqual(self.bot.consented, set())

    def test_group_channel_edited_bot_spoofed_and_malformed_updates_ignored(self):
        invalid = [None, [], {}, {"message": None}, update(text=None),
                   update(chat={"id": 101, "type": "group"}), update(chat={"id": 101, "type": "supergroup"}),
                   update(chat={"id": 202, "type": "private"}), update(user_id=True), update(user_id=101.0),
                   update(**{"from": {"id": 101, "is_bot": True}}), update(**{"from": {"id": 101}}),
                   update(chat={"id": True, "type": "private"}), update(text="bad\ud800"),
                   {"edited_message": update()["message"]}, {"channel_post": update()["message"]},
                   dict(update(), edited_message={}), update(text={"content": "prompt"})]
        for item in invalid:
            self.bot.process_update(item)
        self.assertEqual(self.transport.sent, [])
        self.assertEqual(self.transport.chat_calls, [])
        self.bot.process_update(update(303, "prompt", **{"from": {"id": 303, "is_bot": False, "username": "101"}}))
        self.assertEqual(self.transport.chat_calls, [])

    def test_start_explains_privacy_limits_and_commands_without_consent(self):
        self.command(101, "/start")
        text = self.transport.sent[-1]["text"]
        for required in ("Telegram", "Google", "제품 개선", "종단간", "비밀", "공개", "5회", "50회", "/subscribe", "누락"):
            self.assertIn(required, text)
        self.assertEqual(self.bot.consented, set())
        self.assertLessEqual(tb.utf16_units(text), 3900)

    def test_explicit_consent_and_cross_user_history_isolation(self):
        self.command(101, "before consent")
        self.assertEqual(self.transport.chat_calls, [])
        self.command(101, "/consent")
        self.command(101, "first user question")
        self.command(202, "second user without consent")
        self.assertEqual(len(self.transport.chat_calls), 1)
        self.command(202, "/consent")
        self.command(202, "other question")
        self.assertEqual(self.transport.chat_calls[-1]["messages"], [{"role": "user", "content": "other question"}])
        self.command(101, "followup")
        messages = self.transport.chat_calls[-1]["messages"]
        self.assertEqual([message["role"] for message in messages], ["user", "assistant", "user"])
        self.assertEqual(messages[0]["content"], "first user question")
        self.assertNotIn("other question", json.dumps(messages))
        for sent in self.transport.sent:
            self.assertNotIn("parse_mode", sent)
            self.assertTrue(sent["link_preview_options"]["is_disabled"])

    def test_clear_only_history_and_stop_revokes_consent_and_subscription(self):
        self.command(101, "/consent")
        self.command(101, "/subscribe")
        self.command(101, "question")
        self.command(101, "/clear")
        self.assertNotIn(101, self.bot.histories)
        self.assertIn(101, self.bot.consented)
        self.assertEqual(self.state.subscribers(), {101})
        self.assertEqual(len(self.bot.requests[101]), 1)
        self.command(101, "another question")
        self.assertEqual(len(self.transport.chat_calls[-1]["messages"]), 1)
        self.command(101, "/stop")
        self.assertNotIn(101, self.bot.histories)
        self.assertNotIn(101, self.bot.consented)
        self.assertEqual(self.state.subscribers(), set())
        self.assertEqual(len(self.bot.requests[101]), 2)
        self.command(101, "after stop")
        self.assertEqual(len(self.transport.chat_calls), 2)

    def test_config_reload_purges_revoked_users_every_poll_and_does_not_restore_opt_in(self):
        self.command(101, "/consent")
        self.command(101, "/subscribe")
        self.command(101, "question")
        self.config = tb.Config(TOKEN, frozenset({202}))
        self.bot.poll_once()
        self.assertNotIn(101, self.bot.histories)
        self.assertNotIn(101, self.bot.consented)
        self.assertNotIn(101, self.bot.requests)
        self.assertEqual(self.state.subscribers(), set())
        self.config = tb.Config(TOKEN, frozenset({101, 202}))
        self.bot.poll_once()
        self.command(101, "readded")
        self.assertEqual(len(self.transport.chat_calls), 1)
        self.assertEqual(self.state.subscribers(), set())

    def test_token_changes_stop_before_polling_with_old_state(self):
        self.config = tb.Config("654321:OTHER_TEST_TOKEN_NOT_REAL", frozenset({101}))
        with self.assertRaises(tb.StopBot) as caught:
            self.bot.poll_once()
        self.assertEqual(self.transport.poll_calls, [])
        self.assertNotIn(TOKEN, str(caught.exception))
        self.assertNotIn(self.config.token, str(caught.exception))

    def test_different_bot_on_restart_cannot_reuse_or_purge_subscriptions(self):
        self.command(101, "/subscribe")
        before = list(self.state.con.iterdump())
        self.config = tb.Config("654321:OTHER_TEST_TOKEN_NOT_REAL", frozenset({202}))
        with self.assertRaises(tb.StopBot):
            self.new_bot(state=self.new_state())
        self.assertEqual(list(self.state.con.iterdump()), before)
        self.assertEqual(self.state.subscribers(), {101})
        self.assertEqual(self.transport.poll_calls, [])

    def test_same_bot_token_rotation_after_restart_retains_only_delivery_state(self):
        self.command(101, "/subscribe")
        self.command(101, "/consent")
        self.command(101, "question")
        self.config = tb.Config("123456:ROTATED_TEST_TOKEN_NOT_REAL", frozenset({101, 202}))
        restarted = self.new_bot(state=self.new_state())
        self.assertEqual(self.state.subscribers(), {101})
        self.assertEqual(restarted.histories, {})
        self.assertEqual(restarted.consented, set())

    def test_revocation_during_queued_batch_blocks_later_ai_requests(self):
        self.command(101, "/consent")
        self.command(202, "/consent")
        self.command(202, "/subscribe")
        def revoke_after_first_request(_):
            self.config = tb.Config(TOKEN, frozenset({101}))
        self.transport.on_chat = revoke_after_first_request
        self.transport.polls.append(ok_updates([update(101, "first", 1), update(202, "revoked queued request", 2)]))
        self.bot.poll_once()
        self.assertEqual(len(self.transport.chat_calls), 1)
        self.assertEqual(self.state.offset, 3)
        self.assertNotIn(202, self.bot.consented)
        self.assertEqual(self.state.subscribers(), set())

    def test_four_exchanges_only_and_large_assistant_is_clipped_for_history(self):
        self.command(101, "/consent")
        for index in range(6):
            self.transport.answers.append(answer("가" * 5000 + " [S1]"))
            self.command(101, "q" + str(index))
            self.clock.value += 61
        self.assertEqual(len(self.bot.histories[101]), 4)
        self.assertEqual(self.bot.histories[101][0][0], "q2")
        self.assertEqual(len(self.transport.chat_calls[-1]["messages"]), 9)
        self.assertTrue(all(tb.utf16_units(assistant) <= 1500 for _, assistant in self.bot.histories[101]))

    def test_oversized_user_message_is_rejected_before_api_or_rate_reservation(self):
        self.command(101, "/consent")
        self.command(101, "𝄞" * 751)
        self.assertEqual(self.transport.chat_calls, [])
        self.assertEqual(self.bot.requests, {})
        self.assertIn("1500", self.transport.sent[-1]["text"])

    def test_failed_attempts_consume_per_user_rate_limit_without_reset_bypass(self):
        self.command(101, "/consent")
        for _ in range(3):
            self.transport.answers.append(tb.HttpResult(503, {"error": SECRET}))
            self.command(101, "request")
        self.command(101, "/clear")
        self.command(101, "/stop")
        self.command(101, "/consent")
        self.command(101, "fourth request")
        self.assertEqual(len(self.transport.chat_calls), 3)
        self.assertIn("분당 3회", self.transport.sent[-1]["text"])
        self.command(202, "/consent")
        self.command(202, "separate quota")
        self.assertEqual(len(self.transport.chat_calls), 4)
        self.clock.value += 60
        self.command(101, "minute boundary")
        self.assertEqual(len(self.transport.chat_calls), 5)

    def test_ai_failure_never_retains_failed_turn_or_retries_and_never_leaks_secrets(self):
        self.command(101, "/consent")
        self.command(101, "successful earlier")
        before = copy.deepcopy(self.bot.histories)
        self.transport.answers.append(RuntimeError(SECRET + TOKEN))
        output, errors = io.StringIO(), io.StringIO()
        with redirect_stdout(output), redirect_stderr(errors):
            self.command(101, "failed prompt")
        self.assertEqual(self.bot.histories, before)
        self.assertEqual(self.transport.sent[-1]["text"], tb.AI_FAILURE)
        self.assertEqual(output.getvalue() + errors.getvalue(), "")
        self.command(101, "next prompt")
        self.assertEqual(len(self.transport.chat_calls), 3)
        self.assertNotIn("failed prompt", str(self.transport.chat_calls[-1]))
        self.assertNotIn(SECRET, str(self.transport.sent))
        self.assertNotIn(TOKEN, str(self.transport.sent))

    def test_ai_error_envelopes_and_answer_send_failure_do_not_save_turn(self):
        self.command(101, "/consent")
        for failure in (tb.HttpResult(429, {"error": SECRET}), tb.HttpResult(200, {"error": SECRET})):
            self.transport.answers.append(failure)
            self.command(101, "failed")
            self.assertEqual(self.bot.histories, {})
        self.transport.send_results.append(RuntimeError(SECRET))
        self.command(101, "answer delivered uncertainly")
        self.assertEqual(self.bot.histories, {})
        self.assertEqual(len(self.transport.chat_calls), 3)
        self.bot.poll_once()
        self.assertEqual(len(self.transport.chat_calls), 3)

    def test_offset_commits_before_each_send_and_ai_and_ignores_replays(self):
        events = []
        self.transport.on_send = lambda _: events.append(("send", self.state.offset))
        def observe_ai(_):
            observer = self.new_state()
            events.append(("ai", observer.offset))
        self.transport.on_chat = observe_ai
        items = [update(101, "question", 9), update(101, "/consent", 8)]
        self.transport.polls.append(ok_updates(items))
        self.bot.poll_once()
        self.assertEqual(events, [("send", 9), ("ai", 10), ("send", 10)])
        self.transport.polls.append(ok_updates(items))
        self.bot.poll_once()
        self.assertEqual(len(self.transport.chat_calls), 1)
        self.assertEqual(self.transport.poll_calls[-1]["offset"], 10)
        recreated = self.new_bot(state=self.new_state())
        self.transport.polls.append(ok_updates(items))
        recreated.poll_once()
        self.assertEqual(len(self.transport.chat_calls), 1)
        self.assertEqual(recreated.consented, set())
        self.assertEqual(recreated.histories, {})

    def test_crash_after_offset_commit_can_lose_request_but_does_not_replay(self):
        item = update(101, "not replayed", 30)
        self.transport.polls.append(ok_updates([item]))
        with patch.object(self.bot, "process_update", side_effect=RuntimeError("simulated crash")):
            with self.assertRaises(RuntimeError):
                self.bot.poll_once()
        self.assertEqual(self.state.offset, 31)
        self.state.close()
        self.state = self.new_state()
        recreated = self.new_bot()
        self.transport.polls.append(ok_updates([item]))
        recreated.poll_once()
        self.assertEqual(self.transport.chat_calls, [])
        self.assertEqual(self.transport.sent, [])

    def test_malformed_update_ids_are_ignored_and_malformed_message_is_acknowledged(self):
        self.transport.polls.append(ok_updates([{"update_id": True}, {"update_id": -1}, {"update_id": "2"},
                                                 {"update_id": 4, "message": None}]))
        self.bot.poll_once()
        self.assertEqual(self.state.offset, 5)
        self.assertEqual(self.transport.sent, [])

    def test_telegram_401_and_409_are_fatal_without_leaking_description(self):
        for result in (tb.HttpResult(401, None), tb.HttpResult(200, {"ok": False, "error_code": 409, "description": SECRET})):
            self.transport.polls.append(result)
            with self.assertRaises(tb.StopBot) as caught:
                self.bot.poll_once()
            self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(len(self.transport.poll_calls), 2)

    def test_telegram_429_honors_bounded_retry_after_on_future_polls(self):
        self.transport.polls.append(tb.HttpResult(429, {"ok": False, "parameters": {"retry_after": 600}}))
        self.bot.poll_once()
        self.assertEqual(self.bot.telegram_not_before, self.clock.value + 600)
        self.bot.poll_once()
        self.assertEqual(len(self.transport.poll_calls), 1)
        self.assertEqual(self.clock.sleeps, [5])
        self.clock.value += 600
        self.bot.poll_once()
        self.assertEqual(len(self.transport.poll_calls), 2)
        for retry, expected in ((0, 1), (-20, 1), (True, 30), ("bad", 30)):
            self.bot.telegram_not_before = 0
            self.transport.send_results.append(tb.HttpResult(200, {"ok": False, "error_code": 429, "parameters": {"retry_after": retry}}))
            self.assertFalse(self.bot.send(101, "message"))
            self.assertEqual(self.bot.telegram_not_before, self.clock.value + expected)

    def test_excessive_telegram_retry_after_stops_instead_of_retrying_early(self):
        self.transport.polls.append(tb.HttpResult(429, {"ok": False, "parameters": {"retry_after": tb.MAX_TELEGRAM_WAIT + 1}}))
        with self.assertRaises(tb.StopBot):
            self.bot.poll_once()
        self.assertEqual(len(self.transport.poll_calls), 1)

    def test_network_poll_failures_back_off_without_logging_or_busy_retry(self):
        self.transport.polls.append(RuntimeError(SECRET))
        self.bot.poll_once()
        self.assertEqual(self.bot.poll_not_before, self.clock.value + 2)
        self.bot.poll_once()
        self.assertEqual(self.clock.sleeps, [2])
        self.assertEqual(len(self.transport.poll_calls), 1)
        self.bot.poll_once()
        self.assertEqual(len(self.transport.poll_calls), 2)
        self.assertEqual(self.bot.poll_failures, 0)

    def test_malformed_telegram_success_envelopes_are_not_processed(self):
        for body in (None, [], {"ok": "true", "result": []}, {"ok": True, "result": {}}, {"ok": True}):
            self.transport.polls.append(tb.HttpResult(200, body))
            self.bot.poll_not_before = 0
            self.bot.poll_once()
        self.assertEqual(self.state.offset, 0)
        self.assertEqual(self.transport.chat_calls, [])

    def test_no_unsolicited_messages_until_separate_subscription(self):
        publication(self.root)
        self.bot.poll_once()
        self.assertEqual(self.transport.sent, [])
        self.command(101, "/consent")
        self.bot.deliver_daily()
        self.assertEqual(len(self.transport.sent), 1)
        self.command(101, "/subscribe")
        self.bot.poll_once()
        self.assertIn("ARTREND 오늘의 브리핑", self.transport.sent[-1]["text"])
        self.assertEqual(self.transport.chat_calls, [])

    def test_manual_brief_does_not_require_ai_consent_or_create_subscription(self):
        self.command(101, "/brief")
        self.assertEqual(self.transport.sent[-1]["text"], tb.NOT_READY)
        publication(self.root)
        self.command(101, "/brief")
        self.assertIn(DATE, self.transport.sent[-1]["text"])
        self.assertEqual(self.state.subscribers(), set())
        self.assertEqual(self.bot.consented, set())
        self.assertEqual(self.transport.chat_calls, [])
        self.assertEqual(self.state.con.execute("SELECT COUNT(*) FROM delivery_attempts").fetchone()[0], 0)

    def test_missing_or_pending_editorial_waits_without_auto_send_or_reserving_delivery(self):
        publication(self.root, "2026-11-29")
        publication(self.root)
        self.command(101, "/subscribe")
        self.transport.sent.clear()
        path = self.root / "outputs" / "artrend-web" / "data" / DATE / "editorial_briefing.json"
        for pending in (None, {"date": DATE, "items": [], "status": "pending"}):
            with self.subTest(pending=pending):
                if pending is None:
                    path.unlink()
                else:
                    path.write_text(json.dumps(pending), encoding="utf-8")
                self.bot.deliver_daily()
                self.new_bot(state=self.new_state()).deliver_daily()
                self.assertEqual(self.transport.sent, [])
                self.command(101, "/brief")
                self.assertEqual(self.transport.sent[-1]["text"], tb.NOT_READY)
                self.assertEqual(self.state.con.execute("SELECT COUNT(*) FROM delivery_attempts").fetchone()[0], 0)
                self.assertEqual(self.transport.chat_calls, [])
                self.transport.sent.clear()
        publication(self.root)
        self.bot.deliver_daily()
        self.assertEqual([item["chat_id"] for item in self.transport.sent], [101])
        self.assertIn("핵심 소식: ", self.transport.sent[0]["text"])
        self.assertEqual(list(self.state.con.execute("SELECT date, user_id FROM delivery_attempts")), [(DATE, 101)])

    def test_daily_delivery_prints_flushed_confirmed_receipt_after_send_returns(self):
        publication(self.root)
        self.command(101, "/subscribe")
        self.transport.sent.clear()
        output = io.StringIO()
        self.transport.on_send = lambda _: self.assertEqual(output.getvalue(), "")
        with redirect_stdout(output), patch("builtins.print", wraps=print) as receipt:
            self.bot.deliver_daily()
        expected = "Telegram daily delivery date=" + DATE + " recipient=101 status=sent"
        receipt.assert_called_once_with(expected, flush=True)
        self.assertEqual(output.getvalue(), expected + "\n")
        self.assertEqual([item["chat_id"] for item in self.transport.sent], [101])

    def test_daily_delivery_prints_only_unconfirmed_receipt_and_never_retries(self):
        self.command(101, "/subscribe")
        results = (RuntimeError(SECRET), tb.HttpResult(503, {"error": SECRET}),
                   tb.HttpResult(200, {"ok": True, "result": {}}),
                   tb.HttpResult(200, {"ok": True, "result": {"message_id": True}}),
                   tb.HttpResult(200, {"ok": True, "result": {"message_id": 0}}),
                   tb.HttpResult(200, {"ok": True, "result": {"message_id": "1"}}))
        for index, result in enumerate(results):
            with self.subTest(result=index):
                self.date = (dt.date.fromisoformat(DATE) + dt.timedelta(days=index)).isoformat()
                publication(self.root, self.date)
                self.transport.sent.clear()
                self.transport.send_results.append(result)
                output, errors = io.StringIO(), io.StringIO()
                with redirect_stdout(output), redirect_stderr(errors), patch("builtins.print", wraps=print) as receipt:
                    self.bot.deliver_daily()
                    self.bot.deliver_daily()
                    self.new_bot(state=self.new_state()).deliver_daily()
                expected = "Telegram daily delivery date=" + self.date + " recipient=101 status=unconfirmed"
                receipt.assert_called_once_with(expected, flush=True)
                self.assertEqual(output.getvalue(), expected + "\n")
                self.assertEqual(errors.getvalue(), "")
                self.assertEqual([item["chat_id"] for item in self.transport.sent], [101])

    def test_daily_delivery_already_reserved_skip_has_no_send_or_receipt(self):
        publication(self.root)
        self.command(101, "/subscribe")
        self.transport.sent.clear()
        self.assertTrue(self.state.reserve_delivery(DATE, 101))
        output = io.StringIO()
        with redirect_stdout(output), patch("builtins.print", wraps=print) as receipt:
            self.bot.deliver_daily()
            self.new_bot(state=self.new_state()).deliver_daily()
        receipt.assert_not_called()
        self.assertEqual(output.getvalue(), "")
        self.assertEqual(self.transport.sent, [])

    def test_delivery_attempt_is_committed_before_send_and_persists_across_bot_recreation(self):
        publication(self.root)
        self.command(101, "/subscribe")
        observed_reservations = []
        def observe_send(payload):
            if payload["text"].startswith("ARTREND 오늘의 브리핑"):
                observer = self.new_state()
                observed_reservations.append(observer.reserve_delivery(DATE, payload["chat_id"]))
        self.transport.on_send = observe_send
        self.bot.deliver_daily()
        self.bot.deliver_daily()
        self.assertEqual(observed_reservations, [False])
        before = len(self.transport.sent)
        self.state.close()
        self.state = self.new_state()
        recreated = self.new_bot()
        recreated.deliver_daily()
        self.assertEqual(len(self.transport.sent), before)
        self.date = "2026-12-01"
        publication(self.root, self.date)
        self.transport.on_send = None
        recreated.deliver_daily()
        self.assertEqual(len(self.transport.sent), before + 1)
        self.assertIn(self.date, self.transport.sent[-1]["text"])

    def test_failed_recipient_does_not_block_others_and_is_not_retried(self):
        publication(self.root)
        self.command(101, "/subscribe")
        self.command(202, "/subscribe")
        self.transport.sent.clear()
        self.transport.send_results.append(RuntimeError(SECRET))
        self.bot.deliver_daily()
        self.assertEqual([item["chat_id"] for item in self.transport.sent], [101, 202])
        self.new_bot(state=self.new_state()).deliver_daily()
        self.assertEqual(len(self.transport.sent), 2)
        self.assertNotIn(SECRET, str(self.transport.sent))

    def test_send_429_never_retries_attempt_but_later_recipient_can_run_after_wait(self):
        publication(self.root)
        self.command(101, "/subscribe")
        self.command(202, "/subscribe")
        self.transport.sent.clear()
        self.transport.send_results.append(tb.HttpResult(429, {"ok": False, "parameters": {"retry_after": 10}}))
        self.bot.deliver_daily()
        self.bot.deliver_daily()
        self.assertEqual([item["chat_id"] for item in self.transport.sent], [101])
        self.clock.value += 10
        self.bot.deliver_daily()
        self.assertEqual([item["chat_id"] for item in self.transport.sent], [101, 202])
        self.assertFalse(self.state.reserve_delivery(DATE, 101))

    def test_never_sends_historical_backlog(self):
        publication(self.root, "2026-11-29")
        self.command(101, "/subscribe")
        self.transport.sent.clear()
        self.bot.deliver_daily()
        self.assertEqual(self.transport.sent, [])
        self.command(101, "/brief")
        self.assertEqual(self.transport.sent[-1]["text"], tb.NOT_READY)
        self.assertEqual(self.state.con.execute("SELECT COUNT(*) FROM delivery_attempts").fetchone()[0], 0)

    def test_day_rollover_during_delivery_never_sends_old_day_to_later_recipient(self):
        publication(self.root)
        self.command(101, "/subscribe")
        self.command(202, "/subscribe")
        self.transport.sent.clear()
        def midnight(_):
            self.date = "2026-12-01"
        self.transport.on_send = midnight
        self.bot.deliver_daily()
        self.assertEqual([item["chat_id"] for item in self.transport.sent], [101])
        attempts = list(self.state.con.execute("SELECT date, user_id FROM delivery_attempts"))
        self.assertEqual(attempts, [(DATE, 101)])


class BriefingTest(TemporaryRootTest):
    def test_completion_requires_copy_success_final_done_and_no_web_failure(self):
        for log in ("== done " + DATE, "web: data copied into outputs/artrend-web/data\n", "web: FAILED\nweb: data copied into outputs/artrend-web/data\n== done " + DATE,
                    "web: data copied into outputs/artrend-web/data\n== done 2026-11-29", "web: data copied into outputs/artrend-web/data\n== done " + DATE + "\n== start again"):
            with self.subTest(log=log):
                publication(self.root, log=log)
                self.assertIsNone(tb.daily_briefing(self.root, DATE))
        publication(self.root)
        self.assertIsNotNone(tb.daily_briefing(self.root, DATE))

    def test_payload_dates_and_editions_must_match_today(self):
        for edition, _ in tb.EDITIONS:
            publication(self.root)
            path = self.root / "outputs" / "artrend-web" / "data" / DATE / (edition + ".json")
            for change in ({"date": "2026-11-29"}, {"date": "2026-02-30"}, {"edition": "OTHER"}):
                with self.subTest(edition=edition, change=change):
                    page = {"date": DATE, "edition": edition}
                    page.update(change)
                    path.write_text(json.dumps(page), encoding="utf-8")
                    self.assertIsNone(tb.daily_briefing(self.root, DATE))
            for raw in ("{invalid", "[]", "null"):
                path.write_text(raw, encoding="utf-8")
                self.assertIsNone(tb.daily_briefing(self.root, DATE))
            path.unlink()
            self.assertIsNone(tb.daily_briefing(self.root, DATE))
        self.assertFalse(tb.publication_complete(self.root, "../2026-11-30"))

    def write_editorial(self, value):
        path = self.root / "outputs" / "artrend-web" / "data" / DATE / "editorial_briefing.json"
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")
        return path

    def test_editorial_topics_keep_source_order_multiple_korean_issues_and_complete_citations(self):
        publication(self.root)
        document = editorial_document()
        text = tb.daily_briefing(self.root, DATE)
        self.assertEqual(text, tb.daily_briefing(self.root, DATE))
        self.assertIn(DATE, text)
        headings = [str(index) + ". " + item["title"] + " | " + dict(tb.EDITIONS)[item["region"]]
                    for index, item in enumerate(document["items"], 1)]
        positions = [text.index(heading) for heading in headings]
        self.assertEqual(positions, sorted(positions))
        for index, item in enumerate(document["items"]):
            end = positions[index + 1] if index + 1 < len(positions) else len(text)
            section = text[positions[index]:end]
            fields = ["핵심 소식: " + item["event"], "왜 주목할까: " + item["why"],
                      "읽는 관점: " + item["reading"], "눈여겨볼 점: " + item["takeaway"]]
            self.assertIn("\n".join(fields), section)
            citations = ["출처"]
            for source in item["sources"]:
                citations.extend((source["title"] + " · " + source["date"], source["url"]))
            self.assertIn("\n".join(citations), section)
            self.assertLess(section.index(fields[-1]), section.index("\n출처\n"))
        self.assertEqual(text.count("| 한국"), 2)
        self.assertNotIn("| 일본", text)
        for _, korean in tb.EDITIONS:
            self.assertNotIn("[" + korean + "판]", text)
        self.assertEqual(text.count("편집 해석·판단"), 1)
        self.assertIn("행사일 외 날짜는 게시일 기준", text)
        for excluded in ("주요 소식", "신진 작가", "인과 해석", "본문은 보내지", "가치가 증명",
                         "대체 전시 제목", "근거 없는 작가 요약", "일반적인 시사점", "자동 재전송", "네 지역"):
            self.assertNotIn(excluded, text)
        self.assertEqual([line for line in text.splitlines() if line.startswith("https://")],
                         [source["url"] for item in document["items"] for source in item["sources"]])
        self.assertLessEqual(tb.utf16_units(text), 3900)
        self.assertIsNone(tb.CONTROL_RE.search(text))

    def test_only_present_topics_appear_without_filling_other_regions(self):
        publication(self.root)
        for region, korean in tb.EDITIONS:
            with self.subTest(region=region):
                document = editorial_document()
                document["items"] = [document["items"][0]]
                document["items"][0]["region"] = region
                self.write_editorial(document)
                text = tb.daily_briefing(self.root, DATE)
                self.assertIn("1. " + document["items"][0]["title"] + " | " + korean, text)
                self.assertEqual(text.count("핵심 소식: "), 1)
                for other, name in tb.EDITIONS:
                    if other != region:
                        self.assertNotIn("| " + name, text)
                self.assertNotIn("아직 없습니다", text)

    def test_missing_invalid_or_pending_editorial_never_falls_back_to_other_publication_content(self):
        publication(self.root, "2026-11-29")
        publication(self.root)
        path = self.write_editorial(editorial_document())
        path.with_name("editorial_briefing_draft.json").write_text(
            json.dumps(editorial_document(), ensure_ascii=False), encoding="utf-8")
        path.unlink()
        self.assertIsNone(tb.daily_briefing(self.root, DATE))
        for raw in ("{invalid", "[]", "null", '{"date":"2026-11-30","items":[],"status":"pending"}'):
            with self.subTest(raw=raw):
                path.write_text(raw, encoding="utf-8")
                self.assertIsNone(tb.daily_briefing(self.root, DATE))

    def test_editorial_envelope_count_region_and_required_prose_are_revalidated(self):
        publication(self.root)
        original = editorial_document()
        malformed = [None, [], {}, {"date": DATE}, dict(original, date="2026-11-29"),
                     dict(original, date="2026-02-30"), dict(original, items=[]),
                     dict(original, items=None), dict(original, items=original["items"] * 2),
                     dict(original, verified=False)]
        for value in malformed:
            with self.subTest(envelope=value):
                self.write_editorial(value)
                self.assertIsNone(tb.daily_briefing(self.root, DATE))
        for key in ("title", "region", "event", "why", "reading", "takeaway", "sources"):
            document = editorial_document()
            del document["items"][0][key]
            self.write_editorial(document)
            self.assertIsNone(tb.daily_briefing(self.root, DATE), key)
        for key in ("title", "event", "why", "reading", "takeaway"):
            for value in (None, [], "", "   ", "침입\x00문자", "본문에 https://news.example.org/leak 링크"):
                with self.subTest(field=key, value=value):
                    document = editorial_document()
                    document["items"][0][key] = value
                    self.write_editorial(document)
                    self.assertIsNone(tb.daily_briefing(self.root, DATE))
        for region in (None, [], "OTHER", "kr"):
            document = editorial_document()
            document["items"][0]["region"] = region
            self.write_editorial(document)
            self.assertIsNone(tb.daily_briefing(self.root, DATE))
        with patch("artrend_mag.editorial_briefing.validate_briefing", side_effect=ValueError("unverified")) as validator:
            self.write_editorial(original)
            self.assertIsNone(tb.daily_briefing(self.root, DATE))
        validator.assert_called_once_with(original, DATE)

    def test_missing_malformed_or_unsafe_citations_reject_the_entire_document(self):
        publication(self.root)
        for sources in (None, [], {}, [None], [{}]):
            with self.subTest(sources=sources):
                document = editorial_document()
                document["items"][0]["sources"] = sources
                self.write_editorial(document)
                self.assertIsNone(tb.daily_briefing(self.root, DATE))
        for key in ("url", "title", "date"):
            document = editorial_document()
            del document["items"][0]["sources"][0][key]
            self.write_editorial(document)
            self.assertIsNone(tb.daily_briefing(self.root, DATE), key)
        for url in (None, "https://localhost/a", "http://museum.example.org/a", "https://127.0.0.1/a",
                    "https://user:pass@museum.example.org/a", "https://museum.example.org/a?token=secret",
                    "https://museum.example.org/private/1", "https://auction.example.org/lot/1",
                    "https://museum.example.org/" + "x" * 2048):
            with self.subTest(url=url):
                document = editorial_document()
                document["items"][0]["sources"][0]["url"] = url
                self.write_editorial(document)
                self.assertIsNone(tb.daily_briefing(self.root, DATE))
        for title in (None, "", "숨긴\x00문자", "https://private.example.org/token"):
            document = editorial_document()
            document["items"][0]["sources"][0]["title"] = title
            self.write_editorial(document)
            self.assertIsNone(tb.daily_briefing(self.root, DATE))

    def test_source_dates_are_recent_publication_dates_not_invented_event_dates(self):
        publication(self.root)
        for day in ("2026-11-23", "2026-12-01", "2026-02-30", "2026-11-3", None):
            with self.subTest(day=day):
                document = editorial_document()
                document["items"][0]["sources"][0]["date"] = day
                self.write_editorial(document)
                self.assertIsNone(tb.daily_briefing(self.root, DATE))
        for day in ("2026-11-24", DATE):
            document = editorial_document()
            document["items"] = [document["items"][0]]
            document["items"][0]["sources"][0]["date"] = day
            self.write_editorial(document)
            text = tb.daily_briefing(self.root, DATE)
            source = document["items"][0]["sources"][0]
            self.assertIn(source["title"] + " · " + day + "\n" + source["url"], text)
            event_line = next(line for line in text.splitlines() if line.startswith("핵심 소식: "))
            self.assertEqual(event_line, "핵심 소식: " + document["items"][0]["event"])
            self.assertNotIn(day, event_line)
        document = editorial_document()
        document["items"] = [document["items"][0]]
        document["items"][0]["event"] = "미술관이 2026-11-26 개막한 전시에서 천에 속담을 새긴 작품과 새 직물 연작을 공개했다."
        self.write_editorial(document)
        text = tb.daily_briefing(self.root, DATE)
        self.assertIn("핵심 소식: " + document["items"][0]["event"], text)
        source = document["items"][0]["sources"][0]
        self.assertIn(source["title"] + " · 2026-11-29\n" + source["url"], text)

    def test_duplicate_issues_sections_or_shared_urls_are_rejected_not_repeated(self):
        publication(self.root)
        for key in ("title", "event", "why", "reading", "takeaway"):
            with self.subTest(field=key):
                document = editorial_document()
                document["items"][1][key] = document["items"][0][key]
                self.write_editorial(document)
                self.assertIsNone(tb.daily_briefing(self.root, DATE))
        for index in (0, 1):
            document = editorial_document()
            item = document["items"][index]
            if index == 0:
                item["sources"][1] = copy.deepcopy(item["sources"][0])
            else:
                item["sources"][0] = copy.deepcopy(document["items"][0]["sources"][0])
            self.write_editorial(document)
            self.assertIsNone(tb.daily_briefing(self.root, DATE))

    def test_one_long_complete_issue_uses_shared_budget_not_a_regional_quota(self):
        publication(self.root)
        document = editorial_document()
        document["items"] = [document["items"][0]]
        item = document["items"][0]
        item["sources"][0]["url"] = "https://museum.example.org/" + "x" * 1200
        item["sources"][1]["url"] = "https://news.example.org/" + "y" * 800
        self.write_editorial(document)
        text = tb.daily_briefing(self.root, DATE)
        self.assertGreater(tb.utf16_units(text), tb.MAX_SEND // 2)
        self.assertLessEqual(tb.utf16_units(text), tb.MAX_SEND)
        for key in ("title", "event", "why", "reading", "takeaway"):
            self.assertIn(item[key], text)
        for source in item["sources"]:
            self.assertIn(source["title"] + " · " + source["date"] + "\n" + source["url"], text)
        self.assertNotIn("…", text)

    def test_oversized_whole_issue_is_skipped_and_a_later_issue_keeps_all_its_prose_and_links(self):
        publication(self.root)
        document = editorial_document()
        oversized, fitting = document["items"][:2]
        oversized["sources"][0]["url"] = "https://museum.example.org/" + "x" * 1900
        oversized["sources"][1]["url"] = "https://news.example.org/" + "y" * 1900
        document["items"] = [oversized, fitting]
        self.write_editorial(document)
        text = tb.daily_briefing(self.root, DATE)
        self.assertIn("1. " + fitting["title"], text)
        self.assertNotIn(oversized["title"], text)
        for source in oversized["sources"]:
            self.assertNotIn(source["url"], text)
        for key in ("event", "why", "reading", "takeaway"):
            self.assertIn(fitting[key], text)
        self.assertIn(fitting["sources"][0]["url"], text)
        self.assertNotIn("…", text)
        self.assertLessEqual(tb.utf16_units(text), tb.MAX_SEND)
        document["items"] = [oversized]
        self.write_editorial(document)
        self.assertIsNone(tb.daily_briefing(self.root, DATE))

    def test_shared_remaining_budget_skips_a_middle_issue_without_losing_a_later_fitting_issue(self):
        publication(self.root)
        document = editorial_document()
        first, middle, last = document["items"][:3]
        middle["sources"][0]["url"] = "https://archive.example.org/" + "x" * 1100
        self.write_editorial({"date": DATE, "items": [middle]})
        self.assertIsNotNone(tb.daily_briefing(self.root, DATE))
        self.write_editorial({"date": DATE, "items": [first, last]})
        expected = tb.daily_briefing(self.root, DATE)
        self.write_editorial({"date": DATE, "items": [first, middle, last]})
        with patch.object(tb, "MAX_SEND", tb.utf16_units(expected)):
            self.assertEqual(tb.daily_briefing(self.root, DATE), expected)

    def test_exact_utf16_budget_includes_non_bmp_text_and_never_truncates_a_single_item(self):
        publication(self.root)
        document = editorial_document()
        document["items"] = [document["items"][0]]
        document["items"][0]["title"] += "𝄞" * 20
        self.write_editorial(document)
        full = tb.daily_briefing(self.root, DATE)
        exact = tb.utf16_units(full)
        self.assertIn("𝄞" * 20, full)
        self.assertGreater(exact, len(full))
        with patch.object(tb, "MAX_SEND", exact):
            self.assertEqual(tb.daily_briefing(self.root, DATE), full)
        for limit in (0, 1, 20, exact - 1):
            with self.subTest(limit=limit), patch.object(tb, "MAX_SEND", limit):
                self.assertIsNone(tb.daily_briefing(self.root, DATE))

    def test_publication_reads_remain_bounded_and_rendering_has_no_network_calls(self):
        publication(self.root)
        with patch.object(tb, "read_bounded", wraps=tb.read_bounded) as bounded, \
                patch.object(tb.request.OpenerDirector, "open", side_effect=AssertionError("network forbidden")) as network:
            self.assertIsNotNone(tb.daily_briefing(self.root, DATE))
        network.assert_not_called()
        limits = {call.args[0].name: call.args[1] for call in bounded.call_args_list}
        for edition, _ in tb.EDITIONS:
            self.assertEqual(limits[edition + ".json"], 8 * 1024 * 1024)
        self.assertEqual(limits["editorial_briefing.json"], 1024 * 1024)
        self.assertEqual(limits["auto_daily_" + DATE + ".log"], 4 * 1024 * 1024)
        for filename, limit in (("editorial_briefing.json", 1024 * 1024), ("KR.json", 8 * 1024 * 1024)):
            with self.subTest(filename=filename):
                publication(self.root)
                path = self.root / "outputs" / "artrend-web" / "data" / DATE / filename
                path.write_text(" " * (limit + 1), encoding="utf-8")
                self.assertIsNone(tb.daily_briefing(self.root, DATE))

    def test_publication_is_rechecked_after_loading_all_editions_and_editorial(self):
        publication(self.root)
        with patch.object(tb, "publication_complete", side_effect=[True, False]) as complete, \
                patch.object(tb, "read_bounded", wraps=tb.read_bounded) as bounded:
            self.assertIsNone(tb.daily_briefing(self.root, DATE))
        self.assertEqual(complete.call_count, 2)
        self.assertEqual([call.args[0].name for call in bounded.call_args_list],
                         [edition + ".json" for edition, _ in tb.EDITIONS] + ["editorial_briefing.json"])

    def test_seoul_day_rollover_uses_utc_plus_nine(self):
        current = dt.datetime(2026, 11, 29, 15, 0, tzinfo=dt.timezone.utc)
        with patch.object(tb.dt, "datetime") as clock:
            clock.now.return_value = current
            self.assertEqual(tb.seoul_today(), DATE)
            clock.now.assert_called_once_with(dt.timezone.utc)


if __name__ == "__main__":
    unittest.main()
