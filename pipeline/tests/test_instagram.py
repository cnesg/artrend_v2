import contextlib
import datetime as dt
import fcntl
import hashlib
import io
import json
import os
import socket
import sqlite3
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import requests
from PIL import Image

from artrend_mag import instagram


DAY = dt.date(2026, 12, 22)
NOW = dt.datetime(2026, 12, 22, 12, tzinfo=instagram.KST).timestamp()
TOKEN = "DO_NOT_EXPOSE_IG_TOKEN"
LIVE = dict(user_id="123", token=TOKEN, live=True, media_base_url="https://cdn.example.com/assets")
OFF = dict(user_id=None, token=None, live=False, media_base_url=None)


def box(kind, content):
    return struct.pack(">I4s", len(content) + 8, kind) + content


def structural_mp4():
    """Minimal BMFF structural fixture, not a codec/decode test or publishable video."""
    movie_header = b"\0" * 12 + struct.pack(">II", 1000, 3000) + b"\0" * 80
    handler = box(b"hdlr", b"\0" * 8 + b"vide" + b"\0" * 12)
    return (box(b"ftyp", b"isom\0\0\0\0isommp42")
            + box(b"moov", box(b"mvhd", movie_header) + box(b"trak", box(b"mdia", handler)))
            + box(b"mdat", b"\1\2\3\4"))


class Resp:
    def __init__(self, body, code=200):
        self.body, self.status_code = body, code

    def json(self):
        return self.body


class FakeSession:
    def __init__(self, *, publish_error=False, permalink_error=False, processing="FINISHED",
                 upload_error=False, account=None, account_error=False, publish_body=None):
        self.calls = []
        self.counter = 1000
        self.publish_error, self.permalink_error = publish_error, permalink_error
        self.processing, self.upload_error = processing, upload_error
        self.account_error, self.publish_body = account_error, publish_body
        self.account_body = account or dict(id="123", username="artrend.official")

    def _id(self):
        self.counter += 1
        return str(self.counter)

    def post(self, url, **kwargs):
        self.calls.append(("POST", url, kwargs))
        if url.endswith("/media_publish"):
            if self.publish_error:
                raise requests.Timeout(f"https://graph.example/?access_token={TOKEN}")
            return Resp(self.publish_body if self.publish_body is not None else {"id": self._id()})
        if "rupload.facebook.com" in url:
            if self.upload_error:
                raise requests.ConnectionError(f"upload failed token={TOKEN}")
            return Resp({"success": True})
        if url.endswith("/media"):
            return Resp({"id": self._id()})
        raise AssertionError(url)

    def get(self, url, **kwargs):
        self.calls.append(("GET", url, kwargs))
        fields = kwargs.get("params", {}).get("fields")
        if fields == "id,username":
            if self.account_error:
                raise requests.ConnectionError(f"account token={TOKEN}")
            return Resp(self.account_body)
        if fields == "status_code":
            if isinstance(self.processing, list):
                return Resp({"status_code": self.processing.pop(0)})
            return Resp({"status_code": self.processing})
        if fields == "permalink":
            if self.permalink_error:
                raise requests.Timeout(f"permalink token={TOKEN}")
            return Resp({"permalink": "https://www.instagram.com/p/snapshot/"})
        raise AssertionError((url, kwargs))

    @property
    def publications(self):
        return [call for call in self.calls if call[0] == "POST" and call[1].endswith("/media_publish")]

    @property
    def containers(self):
        return [call for call in self.calls if call[0] == "POST" and call[1].endswith("/media")]


class HostingResponse:
    def __init__(self, content, *, status=200, mime="image/jpeg", length=None):
        self.stream, self.status = io.BytesIO(content), status
        self.headers = {"Content-Type": mime, "Content-Length": str(len(content)) if length is None else length}

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def read(self, amount):
        return self.stream.read(amount)


class Hosting:
    def __init__(self, root, *, mismatch=False, response_status=200):
        self.root, self.mismatch, self.response_status = root, mismatch, response_status
        self.connections, self.requests = [], []

    def connection(self, host, address, timeout):
        self.connections.append((host, address, timeout))
        owner = self

        class Connection:
            def request(self, method, path, headers):
                owner.requests.append((method, path, headers))
                relative = path.removeprefix("/assets/")
                content = (owner.root / "outputs/artrend-web/public" / relative).read_bytes()
                if owner.mismatch:
                    content = b"x" * len(content)
                self.response = HostingResponse(content, status=owner.response_status)

            def getresponse(self):
                return self.response

            def close(self):
                pass

        return Connection()

    @staticmethod
    def resolve(host, port, **kwargs):
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]


class InstagramQueueTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.session = FakeSession()
        self.hosting = Hosting(self.root)
        self.caption_calls = []

        def caption(meta):
            self.caption_calls.append(dict(meta))
            return f"{meta['edition']} {meta['subject']} #SpecificSubject"

        self.caption = mock.patch.object(instagram, "build_caption", side_effect=caption)
        self.caption.start()
        self.network_guard = mock.patch.object(requests.Session, "request", side_effect=AssertionError("unmocked network"))
        self.network_guard.start()
        self.socket_guard = mock.patch.object(socket, "create_connection", side_effect=AssertionError("unmocked hosting network"))
        self.socket_guard.start()

    def tearDown(self):
        self.socket_guard.stop()
        self.network_guard.stop()
        self.caption.stop()
        self.tmp.cleanup()

    def make_day(self, day=DAY, editions=instagram.ORDER, kinds=instagram.KINDS):
        for edition in editions:
            if "reel" in kinds:
                directory = self.root / "outputs/shorts" / day.isoformat()
                directory.mkdir(parents=True, exist_ok=True)
                (directory / f"{edition}.mp4").write_bytes(structural_mp4())
                self.save_meta(directory / f"{edition}.json", dict(date=day.isoformat(), edition=edition,
                    file=f"{edition}.mp4", subject=f"{edition}-reel-subject", kind="roundup", format="news",
                    caption=f"Original reel {edition}", sources=[f"https://museum.example/{edition}/reel"]))
            if "cardnews" in kinds:
                directory = self.root / "outputs/cardnews" / day.isoformat()
                images = directory / edition
                images.mkdir(parents=True, exist_ok=True)
                for number in (1, 2):
                    Image.new("RGBA", (320, 400), (number * 30, 100, 130, 200)).save(images / f"{number:02d}.png")
                self.save_meta(directory / f"{edition}.json", dict(date=day.isoformat(), edition=edition,
                    dir=edition, files=["01.png", "02.png"], subject=f"{edition}-card-subject",
                    slides=[dict(kind="cover", title=f"{edition} cover"), dict(kind="end", title="End")],
                    caption=f"Original carousel {edition}", publishable=False))

    @staticmethod
    def save_meta(path, value):
        path.write_text(json.dumps(value, ensure_ascii=False), encoding="utf-8")

    def run_queue(self, *, day=DAY, now=NOW, cfg=None, dry=False, session=None, hosting=None, monotonic=lambda: 0):
        hosting = self.hosting if hosting is None else hosting
        return instagram.run(day, dry, root=self.root, now=now, cfg=LIVE if cfg is None else cfg,
                             session=self.session if session is None else session, sleep=lambda _: None,
                             resolver=hosting.resolve, connection_factory=hosting.connection, monotonic=monotonic)

    def rows(self, table="queue"):
        with sqlite3.connect(self.root / "work/auto/instagram_queue.sqlite3") as con:
            con.row_factory = sqlite3.Row
            return [dict(row) for row in con.execute(f"SELECT * FROM {table}")]

    def item(self, edition="KR", kind="cardnews", day=DAY):
        key = f"{day}/{edition}/{kind}"
        return next(row for row in self.rows() if row["key"] == key)

    def test_all_eight_enqueued_and_source_specific_caption_contract(self):
        self.make_day()
        out = self.run_queue(dry=True)
        self.assertEqual(out["counts"]["queued"], 8)
        self.assertEqual(len(self.caption_calls), 8)
        self.assertEqual({m["subject"] for m in self.caption_calls},
                         {f"{edition}-{kind}-subject" for edition in instagram.ORDER for kind in ("card", "reel")})
        for row in self.rows():
            directory = self.root / "outputs/instagram" / row["key"]
            manifest = json.loads((directory / "manifest.json").read_text())
            self.assertEqual((directory / "caption.txt").read_text(),
                             f"{row['edition']} {manifest['metadata']['subject']} #SpecificSubject")
            self.assertEqual(len(manifest["files"]), 1 if row["kind"] == "reel" else 2)
        self.assertFalse(self.session.calls)
        self.assertIsNone(self.rows("control")[0]["last_attempt"])

    def test_one_per_hour_across_editions_kinds_restarts_and_dates(self):
        self.make_day()
        expected = [(edition, kind) for edition in instagram.ORDER for kind in instagram.KINDS]
        for index, (edition, kind) in enumerate(expected):
            now = NOW + index * 3600
            posted = self.run_queue(now=now)
            self.assertEqual((posted["status"], posted["edition"], posted["kind"]), ("posted", edition, kind))
            before = len(self.session.publications)
            waiting = self.run_queue(now=now + 3599)
            self.assertNotEqual(waiting["status"], "posted")
            self.assertEqual(len(self.session.publications), before)
        tomorrow = DAY + dt.timedelta(days=1)
        self.make_day(tomorrow)
        limited = self.run_queue(day=tomorrow, now=NOW + 7 * 3600 + 3599)
        self.assertEqual((limited["status"], limited["reason"]), ("waiting", "hourly_limit"))
        posted = self.run_queue(day=tomorrow, now=NOW + 8 * 3600)
        self.assertEqual((posted["date"], posted["edition"], posted["kind"]), (str(tomorrow), "KR", "cardnews"))
        self.assertEqual(len(self.session.publications), 9)
        self.assertEqual(len(self.rows("attempts")), 9)

    def test_hourly_limit_is_anchored_to_publish_completion_not_processing_start(self):
        self.make_day()
        clock = [0]

        class SlowSession(FakeSession):
            def post(self, url, **kwargs):
                response = super().post(url, **kwargs)
                if url.endswith("/media_publish"):
                    clock[0] += 600
                return response

        first = self.run_queue(session=SlowSession(), monotonic=lambda: clock[0])
        self.assertEqual(first["status"], "posted")
        self.assertEqual(self.rows("control")[0]["last_attempt"], NOW + 600)
        blocked = self.run_queue(now=NOW + 3600)
        self.assertEqual((blocked["status"], blocked["reason"], blocked["retry_after"]), ("waiting", "hourly_limit", 600))
        self.assertFalse(self.session.calls)
        posted = self.run_queue(now=NOW + 4200)
        self.assertEqual((posted["status"], posted["kind"]), ("posted", "reel"))

    def test_discovery_catches_missed_dates_and_old_pending_is_first(self):
        self.make_day()
        self.run_queue(dry=True)
        tomorrow, later = DAY + dt.timedelta(days=1), DAY + dt.timedelta(days=2)
        self.make_day(tomorrow)
        self.make_day(later)
        posted = self.run_queue(day=later, now=NOW + 2 * 86400)
        self.assertEqual(posted["date"], str(DAY))
        self.assertEqual(len(self.rows()), 24)
        old = DAY - dt.timedelta(days=1)
        self.make_day(old)
        self.run_queue(day=later, now=NOW + 2 * 86400 + 1, dry=True)
        self.assertNotIn(str(old), {row["date"] for row in self.rows()})

    def test_repeated_discovery_never_replaces_snapshot_with_regeneration(self):
        self.make_day()
        self.run_queue(dry=True)
        directory = self.root / "outputs/instagram" / f"{DAY}/KR/cardnews"
        original = {p.name: p.read_bytes() for p in directory.iterdir()}
        source = self.root / "outputs/cardnews" / str(DAY)
        Image.new("RGB", (320, 400), "red").save(source / "KR/01.png")
        meta = json.loads((source / "KR.json").read_text())
        meta["subject"] = "regenerated content must not replace the approved snapshot"
        self.save_meta(source / "KR.json", meta)
        self.run_queue(dry=True, now=NOW + 60)
        self.assertEqual(len(self.rows()), 8)
        self.assertEqual(len(self.caption_calls), 8)
        self.assertEqual(original, {p.name: p.read_bytes() for p in directory.iterdir()})
        posted = self.run_queue(now=NOW + 120)
        self.assertEqual(posted["status"], "posted")
        self.assertEqual(self.session.containers[-1][2]["data"]["caption"], "KR KR-card-subject #SpecificSubject")

    def test_live_disabled_missing_creds_and_dry_run_never_request_or_claim(self):
        self.make_day()
        for cfg in (OFF, dict(LIVE, live=False), dict(LIVE, token=None), dict(LIVE, user_id=None)):
            out = self.run_queue(cfg=cfg)
            self.assertEqual(out["status"], "blocked")
            self.assertFalse(self.session.calls)
            self.assertIsNone(self.rows("control")[0]["last_attempt"])
        dry = self.run_queue(dry=True)
        self.assertEqual(set(dry), {"status", "counts", "configured", "dry_run"})
        self.assertNotIn(TOKEN, json.dumps(dry))
        self.assertFalse(self.session.calls)
        self.assertFalse(self.rows("attempts"))

    def test_no_hosting_blocks_carousels_but_reels_still_publish(self):
        self.make_day()
        out = self.run_queue(cfg=dict(LIVE, media_base_url=None))
        self.assertEqual((out["status"], out["edition"], out["kind"]), ("posted", "KR", "reel"))
        self.assertEqual(out["counts"]["blocked"], 4)
        self.assertEqual(self.item()["reason"], "hosting_not_configured")
        self.assertFalse(self.hosting.requests)
        uploaded = [call for call in self.session.calls if "rupload.facebook.com" in call[1]]
        self.assertEqual(len(uploaded), 1)
        self.assertEqual(uploaded[0][2]["headers"]["Authorization"], f"OAuth {TOKEN}")
        self.assertIn(f"/{instagram.API_VERSION}/", uploaded[0][1])

    def test_carousel_uses_jpeg_snapshot_urls_and_one_parent_publication(self):
        self.make_day()
        out = self.run_queue()
        self.assertEqual((out["status"], out["kind"]), ("posted", "cardnews"))
        containers = self.session.containers
        self.assertEqual(len(containers), 3)
        for index, child in enumerate(containers[:2], 1):
            self.assertEqual(child[2]["data"], dict(image_url=f"https://cdn.example.com/assets/instagram/{DAY}/KR/cardnews/{index:02d}.jpg", is_carousel_item="true"))
            local = self.root / f"outputs/instagram/{DAY}/KR/cardnews/{index:02d}.jpg"
            public = self.root / f"outputs/artrend-web/public/instagram/{DAY}/KR/cardnews/{index:02d}.jpg"
            self.assertEqual(local.read_bytes(), public.read_bytes())
            with Image.open(local) as image:
                self.assertEqual((image.format, image.size), ("JPEG", (320, 400)))
        self.assertEqual(containers[-1][2]["data"]["media_type"], "CAROUSEL")
        self.assertEqual(containers[-1][2]["data"]["children"], "1001,1002")
        self.assertEqual(len(self.session.publications), 1)
        self.assertEqual(self.item()["child_ids"], '["1001", "1002"]')
        for method, path, headers in self.hosting.requests:
            self.assertEqual(method, "GET")
            self.assertNotIn(TOKEN, str((path, headers)))
            self.assertNotIn("Authorization", headers)
        self.assertEqual(self.hosting.connections[0][:2], ("cdn.example.com", "93.184.216.34"))
        for _, _, kwargs in self.session.calls:
            self.assertFalse(kwargs["allow_redirects"])
            self.assertNotIn("access_token", kwargs.get("params", {}))

    def test_remote_bytes_must_match_before_any_container_creation(self):
        self.make_day()
        bad = Hosting(self.root, mismatch=True)
        out = self.run_queue(hosting=bad)
        self.assertEqual((out["status"], out["reason"]), ("blocked", "hosting_content_mismatch"))
        self.assertFalse(self.session.containers)
        self.assertFalse(self.session.publications)
        limited = self.run_queue(now=NOW + 3599)
        self.assertEqual(limited["status"], "waiting")
        self.assertFalse(self.session.containers)
        next_item = self.run_queue(now=NOW + 3600)
        self.assertEqual((next_item["status"], next_item["kind"]), ("posted", "reel"))

    def test_publish_timeout_is_uncertain_and_never_blindly_republished(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        session = FakeSession(publish_error=True)
        out = self.run_queue(session=session)
        self.assertEqual((out["status"], out["reason"]), ("uncertain", "publish_outcome_unknown"))
        row = self.item(kind="reel")
        self.assertEqual((row["container_id"], row["phase"], row["attempts"]), ("1001", "publish_requested", 1))
        again = self.run_queue(session=session, now=NOW + 2 * 3600)
        self.assertNotEqual(again["status"], "posted")
        self.assertEqual(len(session.publications), 1)
        self.assertEqual(len(session.containers), 1)
        inspection = instagram.status(root=self.root, cfg=LIVE)
        self.assertEqual(inspection["status"], "uncertain")
        self.assertNotIn(TOKEN, json.dumps((out, again, inspection, self.rows("attempts"))))

    def test_publish_missing_media_id_is_also_uncertain(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        session = FakeSession(publish_body={})
        out = self.run_queue(session=session)
        self.assertEqual(out["status"], "uncertain")
        self.run_queue(session=session, now=NOW + 3600)
        self.assertEqual(len(session.publications), 1)

    def test_confirmed_media_stays_posted_when_permalink_lookup_fails(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        session = FakeSession(permalink_error=True)
        out = self.run_queue(session=session)
        self.assertEqual((out["status"], out["reason"]), ("posted", "permalink_unavailable"))
        self.assertEqual(self.item(kind="reel")["media_id"], out["media_id"])
        self.assertEqual(self.rows("attempts")[0]["status"], "posted")
        self.run_queue(session=session, now=NOW + 3600)
        self.assertEqual(len(session.publications), 1)
        self.assertNotIn(TOKEN, json.dumps(out))

    def test_processing_failure_and_timeout_are_explicit_and_retries_bounded(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        session = FakeSession(processing="ERROR")
        for attempt in range(instagram.MAX_ATTEMPTS):
            out = self.run_queue(session=session, now=NOW + attempt * 3600)
            self.assertEqual((out["status"], out["reason"]), ("failed", "processing_failed"))
            self.assertEqual(self.item(kind="reel")["attempts"], attempt + 1)
            if attempt == 0:
                waiting = self.run_queue(session=session, now=NOW + 1)
                self.assertEqual((waiting["status"], waiting["reason"]), ("waiting", "retry_delay"))
        before = len(session.calls)
        self.run_queue(session=session, now=NOW + 4 * 3600)
        self.assertEqual(len(session.calls), before)
        self.assertFalse(session.publications)
        self.assertEqual(len(self.rows("attempts")), 3)
        self.assertEqual(len({a["container_id"] for a in self.rows("attempts")}), 3)

    def test_processing_polls_are_bounded_and_pending_can_finish(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        waiting = FakeSession(processing="IN_PROGRESS")
        with mock.patch.object(instagram, "POLL_MAX", 2):
            out = self.run_queue(session=waiting)
        self.assertEqual((out["status"], out["reason"]), ("failed", "processing_timeout"))
        done = FakeSession(processing=["IN_PROGRESS", "FINISHED"])
        out = self.run_queue(session=done, now=NOW + 3600)
        self.assertEqual(out["status"], "posted")
        self.assertEqual(len(done.publications), 1)

    def test_account_check_precedes_container_and_rejects_wrong_or_malformed_account(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        for index, account in enumerate((dict(id="456", username="wrong"),
                                         dict(id="123", username="bad username/token"))):
            session = FakeSession(account=account)
            out = self.run_queue(session=session, now=NOW + index * 3600)
            self.assertEqual((out["status"], out["reason"]), ("failed", "account_not_verified"))
            self.assertFalse(session.containers)
        session = FakeSession()
        out = self.run_queue(session=session, now=NOW + 2 * 3600)
        self.assertEqual(out["status"], "posted")
        self.assertEqual(session.calls[0][2]["params"]["fields"], "id,username")

    def test_bound_account_cannot_be_changed_by_configuration(self):
        self.make_day()
        self.run_queue()
        before = len(self.session.calls)
        out = self.run_queue(now=NOW + 3600, cfg=dict(LIVE, user_id="456"))
        self.assertEqual((out["status"], out["reason"]), ("blocked", "configured_account_changed"))
        self.assertEqual(len(self.session.calls), before)
        self.assertEqual(len(self.rows("attempts")), 1)

    def test_interrupted_reservation_requires_reconciliation_without_retry(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        self.run_queue(dry=True)
        key = f"{DAY}/KR/reel"
        with sqlite3.connect(self.root / "work/auto/instagram_queue.sqlite3") as con:
            con.execute("UPDATE queue SET status='publishing',phase='uploading',attempts=1,container_id='998' WHERE key=?", (key,))
            con.execute("UPDATE control SET last_attempt=?", (NOW,))
            con.execute("INSERT INTO attempts(queue_key,started,status,phase,container_id) VALUES(?,?,'publishing','uploading','998')", (key, NOW))
        self.run_queue(now=NOW + 7200)
        row = self.item(kind="reel")
        self.assertEqual((row["status"], row["reason"], row["container_id"]), ("uncertain", "interrupted_attempt", "998"))
        self.assertEqual(self.rows("attempts")[0]["status"], "uncertain")
        self.assertEqual(self.rows("control")[0]["last_attempt"], NOW + 7200)
        self.assertFalse(self.session.calls)

    def test_interrupted_attempt_extends_cooldown_for_other_ready_items(self):
        self.make_day()
        self.run_queue(dry=True)
        key = f"{DAY}/KR/cardnews"
        with sqlite3.connect(self.root / "work/auto/instagram_queue.sqlite3") as con:
            con.execute("UPDATE queue SET status='publishing',phase='publish_requested',attempts=1 WHERE key=?", (key,))
            con.execute("UPDATE control SET last_attempt=?", (NOW,))
        recovered = self.run_queue(now=NOW + 7200)
        self.assertEqual((recovered["status"], recovered["reason"]), ("waiting", "hourly_limit"))
        self.assertEqual(self.item()["status"], "uncertain")
        self.assertFalse(self.session.calls)
        posted = self.run_queue(now=NOW + 10800)
        self.assertEqual((posted["status"], posted["kind"]), ("posted", "reel"))

    def test_process_lock_contention_never_reserves_or_requests(self):
        self.make_day()
        auto = self.root / "work/auto"
        auto.mkdir(parents=True)
        with (auto / "instagram_queue.lock").open("a+b") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            out = self.run_queue()
        self.assertEqual((out["status"], out["reason"]), ("waiting", "queue_locked"))
        self.assertFalse((auto / "instagram_queue.sqlite3").exists())
        self.assertFalse(self.session.calls)

    def test_legacy_posted_reel_is_imported_and_history_bytes_preserved(self):
        self.make_day()
        auto = self.root / "work/auto"
        auto.mkdir(parents=True)
        original = json.dumps([dict(date=str(DAY), edition="KR", status="posted", subject="old",
                                   at="2026-12-22T09:00:00", container_id="111", media_id="222"),
                               dict(date=str(DAY), edition="JP", status="dry_run")], ensure_ascii=False).encode()
        (auto / "instagram_posted.json").write_bytes(original)
        self.run_queue(dry=True)
        self.assertEqual(self.item(kind="reel")["status"], "posted")
        self.assertEqual(self.item(edition="JP", kind="reel")["status"], "queued")
        self.assertFalse((self.root / f"outputs/instagram/{DAY}/KR/reel").exists())
        self.assertEqual((auto / "instagram_posted.json").read_bytes(), original)
        self.run_queue()
        self.assertEqual((auto / "instagram_posted.json").read_bytes(), original)
        self.assertEqual(self.item(kind="reel")["attempts"], 0)

    def test_recent_legacy_post_reserves_hour_even_with_a_different_kind(self):
        self.make_day()
        auto = self.root / "work/auto"
        auto.mkdir(parents=True)
        self.save_meta(auto / "instagram_posted.json", [dict(date=str(DAY), edition="JP", status="posted", at="2026-12-22T11:59:59+09:00")])
        out = self.run_queue()
        self.assertEqual((out["status"], out["reason"]), ("waiting", "hourly_limit"))
        self.assertFalse(self.session.calls)

    def test_invalid_history_blocks_instead_of_risking_duplicate(self):
        self.make_day()
        auto = self.root / "work/auto"
        auto.mkdir(parents=True)
        (auto / "instagram_posted.json").write_text("[broken")
        out = self.run_queue()
        self.assertEqual((out["status"], out["reason"]), ("blocked", "history_invalid"))
        self.assertFalse(self.session.calls)

    def test_missing_malformed_and_traversing_artifacts_block_without_claim(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        path = self.root / f"outputs/shorts/{DAY}/KR.json"
        original = json.loads(path.read_text())
        cases = [b"{broken", json.dumps(dict(original, date="2026-12-21")).encode(),
                 json.dumps(dict(original, file="../KR.mp4")).encode(),
                 json.dumps(dict(original, file="/tmp/leak.mp4")).encode(),
                 json.dumps(dict(original, file="missing.mp4")).encode()]
        for content in cases:
            with self.subTest(content=content):
                path.write_bytes(content)
                out = self.run_queue(dry=True)
                self.assertEqual(self.item(kind="reel")["status"], "blocked")
                self.assertNotEqual(out["status"], "posted")
                self.assertIsNone(self.rows("control")[0]["last_attempt"])
        self.assertFalse(self.session.calls)

    def test_truncated_video_and_png_are_not_snapshotted(self):
        self.make_day(editions=("KR",))
        video = self.root / f"outputs/shorts/{DAY}/KR.mp4"
        video.write_bytes(structural_mp4()[:-2])
        vmeta = video.with_suffix(".json")
        self.save_meta(vmeta, json.loads(vmeta.read_text()))
        png = self.root / f"outputs/cardnews/{DAY}/KR/01.png"
        png.write_bytes(png.read_bytes()[:20])
        cmeta = self.root / f"outputs/cardnews/{DAY}/KR.json"
        self.save_meta(cmeta, json.loads(cmeta.read_text()))
        self.run_queue(dry=True)
        self.assertEqual(self.item(kind="reel")["reason"], "video_invalid")
        self.assertEqual(self.item()["reason"], "image_invalid")
        self.assertFalse((self.root / f"outputs/instagram/{DAY}/KR/reel/manifest.json").exists())
        self.assertFalse((self.root / f"outputs/instagram/{DAY}/KR/cardnews/manifest.json").exists())

    def test_card_slide_count_dimensions_and_path_validation(self):
        self.make_day(editions=("KR",), kinds=("cardnews",))
        path = self.root / f"outputs/cardnews/{DAY}/KR.json"
        original = json.loads(path.read_text())
        for meta in (dict(original, files=["01.png"]), dict(original, files=["01.png", "01.png"]),
                     dict(original, files=["../01.png", "02.png"]), dict(original, dir="../KR"),
                     dict(original, slides=[])):
            self.save_meta(path, meta)
            self.run_queue(dry=True)
            self.assertEqual(self.item()["reason"], "metadata_invalid")
        Image.new("RGB", (400, 400), "blue").save(path.parent / "KR/02.png")
        self.save_meta(path, original)
        self.run_queue(dry=True)
        self.assertEqual(self.item()["reason"], "carousel_dimensions_inconsistent")

    def test_metadata_completion_barrier_and_fingerprint_prevent_mixed_generation(self):
        self.make_day(editions=("KR",), kinds=("cardnews",))
        meta = self.root / f"outputs/cardnews/{DAY}/KR.json"
        source = meta.parent / "KR/01.png"
        newer = meta.stat().st_mtime_ns + 1_000_000_000
        os.utime(source, ns=(newer, newer))
        self.run_queue(dry=True)
        self.assertEqual(self.item()["reason"], "artifacts_in_progress")
        os.utime(meta, ns=(newer + 1, newer + 1))
        convert = instagram._jpeg

        def touch_metadata(*args, **kwargs):
            dimensions = convert(*args, **kwargs)
            changed = meta.stat().st_mtime_ns + 1
            os.utime(meta, ns=(changed, changed))
            return dimensions

        with mock.patch.object(instagram, "_jpeg", side_effect=touch_metadata):
            self.run_queue(dry=True)
        self.assertEqual(self.item()["reason"], "artifacts_in_progress")
        self.assertFalse((self.root / f"outputs/instagram/{DAY}/KR/cardnews/manifest.json").exists())
        self.run_queue(dry=True)
        self.assertEqual(self.item()["status"], "queued")

    def test_caption_contract_violation_blocks_instead_of_truncating(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        for text in ("x" * 2201, "caption " + " ".join(f"#tag{n}" for n in range(6)), ""):
            with mock.patch.object(instagram, "build_caption", return_value=text):
                self.run_queue(dry=True)
            self.assertEqual(self.item(kind="reel")["reason"], "caption_invalid")
        self.assertIsNone(self.rows("control")[0]["last_attempt"])

    def test_symlink_escape_source_metadata_and_output_roots_rejected(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        video = self.root / f"outputs/shorts/{DAY}/KR.mp4"
        with tempfile.TemporaryDirectory() as external:
            outside = Path(external) / "private.mp4"
            outside.write_bytes(structural_mp4())
            video.unlink()
            video.symlink_to(outside)
            self.run_queue(dry=True)
            self.assertEqual(self.item(kind="reel")["reason"], "path_not_confined")
            video.unlink()
            video.write_bytes(structural_mp4())
            meta = video.with_suffix(".json")
            outside_meta = Path(external) / "meta.json"
            outside_meta.write_bytes(meta.read_bytes())
            meta.unlink()
            meta.symlink_to(outside_meta)
            self.run_queue(dry=True)
            self.assertEqual(self.item(kind="reel")["reason"], "path_not_confined")
            (self.root / "outputs/instagram").symlink_to(Path(external))
            self.run_queue(dry=True)
            self.assertEqual(self.item(kind="reel")["reason"], "path_not_confined")

    def test_snapshot_tampering_blocks_without_regenerating(self):
        self.make_day(editions=("KR",), kinds=("reel",))
        self.run_queue(dry=True)
        path = self.root / f"outputs/instagram/{DAY}/KR/reel/reel.mp4"
        path.write_bytes(b"tampered")
        self.run_queue()
        self.assertEqual(self.item(kind="reel")["status"], "blocked")
        self.assertEqual(path.read_bytes(), b"tampered")
        self.assertFalse(self.session.calls)
        self.assertIsNone(self.rows("control")[0]["last_attempt"])

    def test_public_snapshot_tampering_is_not_silently_replaced(self):
        self.make_day(editions=("KR",), kinds=("cardnews",))
        self.run_queue(dry=True)
        path = self.root / f"outputs/artrend-web/public/instagram/{DAY}/KR/cardnews/01.jpg"
        path.write_bytes(b"someone else's file")
        self.run_queue()
        self.assertEqual(self.item()["reason"], "public_snapshot_mismatch")
        self.assertEqual(path.read_bytes(), b"someone else's file")
        self.assertFalse(self.session.calls)

    def test_default_date_is_asia_seoul_and_status_is_offline_read_only(self):
        self.make_day()
        utc = dt.datetime(2026, 12, 21, 16, tzinfo=dt.timezone.utc).timestamp()
        instagram.run(root=self.root, now=utc, dry=True, cfg=LIVE)
        self.assertEqual({row["date"] for row in self.rows()}, {str(DAY)})
        database = self.root / "work/auto/instagram_queue.sqlite3"
        before = database.stat().st_mtime_ns
        out = instagram.status(root=self.root, cfg=LIVE)
        self.assertEqual(out["counts"]["queued"], 8)
        self.assertEqual(database.stat().st_mtime_ns, before)
        self.assertFalse(self.session.calls)

    def test_explicit_check_is_get_only_even_when_live_disabled_and_creates_no_queue(self):
        for cfg in (OFF, dict(LIVE, token=None)):
            out = instagram.check(root=self.root, cfg=cfg, session=self.session)
            self.assertFalse(out["ok"])
            self.assertFalse(self.session.calls)
        out = instagram.check(root=self.root, cfg=dict(LIVE, live=False), session=self.session)
        self.assertTrue(out["ok"])
        self.assertTrue(out["account_verified"])
        self.assertFalse(out["configured"]["live"])
        self.assertEqual(len(self.session.calls), 1)
        self.assertEqual(self.session.calls[0][0], "GET")
        self.assertFalse((self.root / "work/auto/instagram_queue.sqlite3").exists())
        bad = instagram.check(root=self.root, cfg=LIVE, session=FakeSession(account_error=True))
        self.assertFalse(bad["ok"])
        self.assertEqual(bad["reason"], "graph_network_error")
        self.assertNotIn(TOKEN, json.dumps(bad))

    def test_cli_check_unavailable_exits_nonzero_and_dry_output_is_safe(self):
        output = io.StringIO()
        with mock.patch.object(instagram, "settings", return_value=OFF), contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as raised:
                instagram.main(["--check"])
        self.assertEqual(raised.exception.code, 1)
        self.assertFalse(json.loads(output.getvalue())["ok"])
        self.make_day()
        output = io.StringIO()
        with mock.patch.object(instagram, "WORK_ROOT", self.root), mock.patch.object(instagram, "settings", return_value=LIVE), contextlib.redirect_stdout(output):
            instagram.main(["--asof", str(DAY), "--dry-run"])
        body = json.loads(output.getvalue())
        self.assertEqual(set(body), {"status", "counts", "configured", "dry_run"})
        self.assertNotIn(TOKEN, output.getvalue())
        self.assertFalse(self.session.calls)


class HostingValidationTest(unittest.TestCase):
    def setUp(self):
        self.content = b"snapshot-jpeg-bytes"
        self.record = dict(bytes=len(self.content), sha256=hashlib.sha256(self.content).hexdigest())
        self.url = "https://cdn.example.com/instagram/2026-12-22/KR/cardnews/01.jpg"
        self.requests, self.connections = [], []

    def fetch(self, *, response=None, addresses=("93.184.216.34",), monotonic=lambda: 0):
        owner = self
        response = HostingResponse(self.content) if response is None else response

        class Connection:
            def __init__(self, host, address, timeout):
                owner.connections.append((host, address, timeout))

            def request(self, method, path, headers):
                owner.requests.append((method, path, headers))

            def getresponse(self):
                return response

            def close(self):
                pass

        def resolver(host, port, **kwargs):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port)) for address in addresses]

        return instagram._fetch_jpeg(self.url, self.record, resolver=resolver, connection_factory=Connection, monotonic=monotonic)

    def test_matching_bytes_are_accepted_without_credentials(self):
        self.fetch()
        self.assertEqual(self.connections[0][:2], ("cdn.example.com", "93.184.216.34"))
        self.assertEqual(self.requests[0][2], {"Accept": "image/jpeg", "Accept-Encoding": "identity"})

    def test_dns_private_loopback_and_mixed_public_private_rejected_before_connection(self):
        for addresses in (("127.0.0.1",), ("10.0.0.1",), ("169.254.169.254",), ("::1",), ("93.184.216.34", "192.168.0.1")):
            with self.subTest(addresses=addresses), self.assertRaisesRegex(instagram.PostError, "hosting_url_invalid"):
                self.fetch(addresses=addresses)
        self.assertFalse(self.connections)

    def test_redirects_are_never_followed_and_mime_is_checked(self):
        for response in (HostingResponse(self.content, status=302), HostingResponse(self.content, mime="text/html")):
            with self.assertRaisesRegex(instagram.PostError, "hosting_response_invalid"):
                self.fetch(response=response)
        self.assertEqual(len(self.requests), 2)

    def test_wrong_bytes_length_and_oversize_headers_are_rejected(self):
        for response in (HostingResponse(b"x" * len(self.content)), HostingResponse(self.content, length="1000000000"),
                         HostingResponse(self.content, length="invalid"), HostingResponse(self.content + b"x")):
            with self.assertRaisesRegex(instagram.PostError, "hosting_content_mismatch"):
                self.fetch(response=response)

    def test_read_deadline_is_bounded(self):
        ticks = iter((0, 31))
        with self.assertRaisesRegex(instagram.PostError, "hosting_unavailable"):
            self.fetch(monotonic=lambda: next(ticks))

    def test_invalid_base_urls_rejected_offline(self):
        for base in ("http://cdn.example.com", "https://localhost", "https://127.0.0.1", "https://169.254.169.254",
                     "https://cdn.example.com/?token=private", "https://user:password@cdn.example.com", "https://cdn.example.com/../private"):
            with self.subTest(base=base), self.assertRaisesRegex(instagram.PostError, "hosting_url_invalid"):
                instagram._hosting_base(base)


if __name__ == "__main__":
    unittest.main()
