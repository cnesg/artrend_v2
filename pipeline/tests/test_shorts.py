import datetime as dt
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from artrend_mag import shorts


def artist(**kw):
    base = dict(name="김작가", entity_id="ent_x", image="https://x/a.jpg", works=[], press=[],
                shows=[dict(id="evt_1", title="《빛》", venue="서울시립미술관", city="Seoul", start="2026-11-01", end="2027-02-14",
                            status="전시 중", url="https://x/s", image="https://x/a.jpg", artists=["김작가"])])
    base.update(kw)
    return base


def page(**kw):
    base = dict(date="2026-11-10", edition="KR", edition_ko="한국", artists=[], early=[], headlines=[], news_week=[],
                exhibitions=dict(all=dict(open_now=[], upcoming=[], closing=[])))
    base.update(kw)
    return base


def show(i, **kw):
    base = dict(id=f"evt_{i}", title=f"전시{i}", venue=f"미술관{i}", city="Seoul", kind="museum", start="2026-10-01",
                end="2026-12-01", image=f"https://x/{i}.jpg", url=f"https://x/{i}")
    base.update(kw)
    return base


NO_FACTS = mock.patch.object(shorts, "artist_facts", lambda name, eid=None, **kw: {})
FACTS = mock.patch.object(shorts, "artist_facts", lambda name, eid=None, **kw: dict(born=1946, nationality="세르비아",
                                                                                    holdings=[("뉴욕 현대미술관(MoMA)", 57)]))
NO_TR = mock.patch.object(shorts, "title_ko", lambda eid: None)
SHARP = mock.patch.object(shorts, "sharp", lambda url: True)


class ArtistFormatTest(unittest.TestCase):
    def test_basic_facts_dated_exhibition_and_scoped_collection_are_separate(self):
        a = artist(press=[dict(title="김작가 개인전 개막", url="u", outlet="o", date="2026-11-09", n_outlets=3)])
        p = page(artists=[a], early=[dict(title="빛", reasons=["이번 주 6개 매체가 다뤘다", "지난주보다 보도가 늘고 있다"])])
        with FACTS, NO_TR, SHARP:
            s = shorts.fmt_artist(p, set())
        layouts = [b["layout"] for b in s["beats"]]
        self.assertEqual(layouts[0], "hook")
        self.assertEqual(layouts[-1], "end")
        basic = next(b for b in s["beats"] if b["kicker"].startswith("BASIC DATA"))
        self.assertIn("1946년생", basic["say"])
        self.assertIn(("국적 표기", "세르비아"), basic["rows"])
        collection = next(b for b in s["beats"] if b["kicker"].startswith("COLLECTION RECORD"))
        self.assertEqual(collection["title"], "수집 자료에서 확인한 소장 작품")
        self.assertIn(("기관 1", "뉴욕 현대미술관(MoMA) · 57점"), collection["rows"])
        self.assertTrue(all(len(label) <= 6 for label, _ in collection["rows"]))
        self.assertIn("미술관의 전체 소장량", collection["say"])
        self.assertTrue(all(b["big"] is None for b in s["beats"]))
        self.assertNotIn("어떤 작가인가", [b["title"] for b in s["beats"]])
        info = next(b for b in s["beats"] if b["kicker"].startswith("WHY NOW"))
        self.assertIn(("기간", "2026.11.1 – 2027.2.14"), info["rows"])
        self.assertIn("2027년 2월 14일까지", info["say"])
        self.assertNotIn("언론이 잇따라", " ".join(b["say"] for b in s["beats"]))
        self.assertIn("수집 자료에는 뉴욕 현대미술관(MoMA) 소장 작품 57점", shorts.caption_for(s, "KR"))

    def test_artist_with_nothing_to_say_yields_the_slot(self):
        a = artist(shows=[], profile="미술관 소장 57점", summary=["주목받는 작가"],
                   press=[dict(title="Kim joins a group show", url="u", outlet="o", date=None)])
        with NO_FACTS, NO_TR, SHARP:
            self.assertIsNone(shorts.fmt_artist(page(artists=[a]), set()))

    def test_count_only_collection_is_not_a_biography_or_a_score(self):
        a = artist(shows=[], profile="뉴욕 현대미술관 소장 57점", record="미술관 소장 작품 57점(2곳)")
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a]), set())
        content = s["beats"][1:-1]
        self.assertEqual(len(content), 1)
        self.assertEqual(content[0]["layout"], "info")
        self.assertEqual(content[0]["title"], "수집 자료에서 확인한 소장 작품")
        self.assertIn(("작품 수", "57점"), content[0]["rows"])
        self.assertIn(("소장처", "2곳"), content[0]["rows"])
        self.assertIsNone(content[0]["big"])
        self.assertFalse(content[0]["kicker"].startswith(("WHO", "WHY NOW", "BASIC DATA")))
        self.assertNotIn("왜 지금 뜨나", s["title"])

    def test_no_bio_or_press_uses_one_concrete_exhibition_not_generic_why(self):
        a = artist(summary=["전시와 보도에 동시에 오른 이름"], why=["주목", "매체가 주목하는 작가"])
        p = page(artists=[a], early=[dict(title="《빛》", reasons=["이번 주 6개 매체가 다뤘다"])])
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(p, set())
        content = s["beats"][1:-1]
        self.assertEqual(len(content), 1)
        self.assertEqual(content[0]["title"], "《빛》")
        self.assertIn("2026년 11월 1일", content[0]["say"])
        self.assertEqual(s["sources"], ["https://x/s"])
        self.assertNotIn("보도", content[0]["say"])
        self.assertNotIn("개인전", content[0]["say"])
        self.assertNotIn("언론 보도", shorts.caption_for(s, "KR"))
        self.assertNotIn("언론 보도", " ".join(s["beats"][-1]["sub"]))

    def test_counts_in_profile_cannot_become_nationality_or_an_introduction(self):
        a = artist(profile="1969년생 · 휘트니미술관 소장 10점")
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a]), set())
        basic = next(b for b in s["beats"] if b["kicker"].startswith("BASIC DATA"))
        self.assertIn(("출생", "1969년"), basic["rows"])
        self.assertFalse(any(k == "국적 표기" for k, _ in basic["rows"]))
        self.assertNotIn("10점", basic["say"])

    def test_reason_evidence_keeps_exact_titles_price_and_optional_translation(self):
        original = "Kim: work sold for $2.4 million — auction report"
        translated = "김작가 작품 240만 달러에 낙찰"
        a = artist(press=[dict(title=original, title_ko=translated, url="https://x/p", outlet="Source", date="2026-11-09",
                              source_kind="gallery", n_outlets=99)], reason_evidence=[
            dict(kind="exhibition", title="Sarah Sze: Moving Images", url="https://x/s", date="2026-11-01", venue="Museum"),
            dict(kind="press", title=original, url="https://x/p", date="2026-11-09", outlet="Source"),
        ])
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a]), set())
        self.assertEqual(s["beats"][1]["title"], "《Sarah Sze: Moving Images》")
        press = next(b for b in s["beats"] if b["kicker"].startswith("SOURCE"))
        self.assertEqual(press["title"], original)
        self.assertIn(translated, " ".join(press["sub"]))
        self.assertIn("$2.4 million", shorts.caption_for(s, "KR"))
        self.assertEqual(s["sources"], ["https://x/s", "https://x/p"])
        script = " ".join(b["say"] for b in s["beats"])
        self.assertNotIn("영상 작가", script)
        self.assertNotIn("99", script)
        self.assertNotIn("해외에서도", script)

    def test_snapshot_windows_exclude_future_undated_and_stale_articles(self):
        a = artist(selection=dict(asof="2026-11-08", window=dict(press=dict(start="2026-11-02", end="2026-11-10"))),
                   press=[dict(title="미래 소식", date="2026-11-09", url="future"),
                          dict(title="지난 소식", date="2026-11-01", url="old"),
                          dict(title="날짜 없는 소식", url="undated"),
                          dict(title="8일 소식", date="2026-11-08", url="valid")])
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a]), set())
        self.assertEqual(s["sources"], ["https://x/s", "valid"])
        self.assertIn("2026.11.8 자료 기준", s["beats"][0]["sub"])
        self.assertNotIn("미래 소식", " ".join(b["title"] for b in s["beats"]))

    def test_missing_end_does_not_turn_opening_into_a_closure(self):
        a = artist()
        a["shows"][0].update(end=None, status="종료")
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a]), set())
        info = s["beats"][1]
        self.assertIn(("기준일 상태", "종료일 미확인"), info["rows"])
        self.assertIn("종료일은 확인되지 않았습니다", info["say"])
        self.assertNotIn("열리고", info["say"])

    def test_organizer_or_source_is_not_a_venue_or_a_same_city_recommendation(self):
        a = artist()
        a["shows"][0].update(title="Neue Nationalgalerie, Berlin", venue="Lisson Gallery", city="London",
                             venue_basis="organizer_or_source")
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a], exhibitions=dict(all=dict(open_now=[show(2, city="London")]))), set())
        info = s["beats"][1]
        self.assertIn(("전시 안내", "Lisson Gallery"), info["rows"])
        self.assertNotIn("Lisson Gallery에서", info["say"])
        self.assertFalse(any(k == "장소" for k, _ in info["rows"]))
        self.assertFalse(any((b["kicker"] or "").startswith("ALSO SEE") for b in s["beats"]))

    def test_nomination_is_an_activity_record_not_a_prize_win(self):
        a = artist(shows=[], record="수상 9회", career=[dict(year="2025", kind="수상", role="nominee", title="Art Prize shortlist",
                                                          venue="Prize Foundation", url="https://x/nominee")])
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a]), set())
        record = s["beats"][1]
        self.assertIn(("연도·구분", "2025 · 후보"), record["rows"])
        self.assertIn("후보 기록", record["say"])
        self.assertNotIn("수상", record["say"])
        self.assertNotIn("WHY NOW", record["kicker"])

    def test_repeated_evidence_and_career_do_not_duplicate_blocks(self):
        a = artist(reason_evidence=[dict(kind="exhibition", title="《빛》", url="https://x/s", date="2026-11-01"),
                                    dict(kind="exhibition", title="《빛》", url="https://x/s", date="2026-11-01"),
                                    dict(kind="press", title="《빛》", url="https://x/s", date="2026-11-09")],
                   career=[dict(year="2026", kind="전시", title="빛", url="https://x/another-record")])
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a]), set())
        self.assertEqual(len(s["beats"][1:-1]), 1)
        self.assertEqual(s["sources"], ["https://x/s"])

    def test_collection_work_fallback_is_a_record_not_invented_practice(self):
        a = artist(shows=[], works=[dict(title="Untitled: Sculpture", date="1999", holder="Museum", url="https://x/work", image="https://x/w.jpg",
                                       first_seen_at="2026-11-10T14:59:59Z")])
        with NO_FACTS, SHARP:
            s = shorts.fmt_artist(page(artists=[a]), set())
        content = s["beats"][1]
        self.assertEqual(content["title"], "《Untitled: Sculpture》")
        self.assertEqual(content["kicker"], "COLLECTION RECORD · 작품 기록")
        self.assertIn(("작품 연도 표기", "1999"), content["rows"])
        self.assertIn(("최초 수집", "2026.11.10"), content["rows"])
        self.assertIn("미술관의 취득일과는 다릅니다", content["say"])
        self.assertNotIn("조각가", content["say"])
        self.assertNotIn("1999년에 소장", content["say"])

    def test_work_fallback_excludes_next_kst_day_missing_and_ambiguous_collection_dates(self):
        for timestamp in (None, "unknown", "2026-11-10", "2026-11-10T15:00:00Z", "2026-11-11T00:00:00+09:00"):
            with self.subTest(first_seen_at=timestamp):
                a = artist(shows=[], works=[dict(title="Work", holder="Museum", url="https://x/work", first_seen_at=timestamp)])
                with NO_FACTS, SHARP:
                    self.assertIsNone(shorts.fmt_artist(page(artists=[a]), set()))

    def test_candidates_preserve_feed_selection_order_not_raw_source_lengths(self):
        first = artist(name="전시 편집 후보", selection=dict(basis="editorial_exhibition"))
        second = artist(name="자료가 많은 작가", press=[dict(title=str(i)) for i in range(10)])
        self.assertEqual([a["name"] for a in shorts.candidates(page(artists=[first, second]))], [first["name"], second["name"]])


class ArtistFactsTest(unittest.TestCase):
    def test_source_local_names_are_not_merged_and_death_uses_snapshot_year(self):
        def connection():
            con = sqlite3.connect(":memory:")
            con.executescript("""
                CREATE TABLE entities(entity_id, canonical_name, entity_type, id_namespace, birth_year, death_year, nationality_text);
                CREATE TABLE works(work_id, artist_entity_id, holding_entity_id, url, first_seen_at);
                INSERT INTO entities VALUES ('person', '김작가', 'person', 'moma', 1946, 2030, 'Serbian');
                INSERT INTO entities VALUES ('google', '김작가', 'person', 'src:google_arts_culture', 1969, NULL, 'American');
                INSERT INTO entities VALUES ('holder', 'The Museum of Modern Art', 'organization', 'moma', NULL, NULL, NULL);
                INSERT INTO works VALUES ('a', 'person', 'holder', 'https://x/a', '2026-11-10T09:00:00+09:00');
                INSERT INTO works VALUES ('b', 'google', 'holder', 'https://x/b', '2026-11-10T09:00:00+09:00');
            """)
            return con
        with mock.patch.object(shorts, "_db", side_effect=connection):
            f = shorts.artist_facts("김작가", asof=dt.date(2026, 11, 10))
            source_local = shorts.artist_facts("김작가", "google", asof=dt.date(2026, 11, 10))
        self.assertEqual(f["born"], 1946)
        self.assertIsNone(f["died"])
        self.assertEqual(f["holdings"], [("뉴욕 현대미술관(MoMA)", 1)])
        self.assertEqual(f["holding_sources"], ["https://x/a"])
        self.assertEqual(source_local["born"], 1969)
        self.assertEqual(source_local["holdings"], [("뉴욕 현대미술관(MoMA)", 1)])
        self.assertEqual(source_local["holding_sources"], ["https://x/b"])

    def test_collection_cutoff_is_exclusive_next_kst_midnight_not_utc_midnight(self):
        def connection():
            con = sqlite3.connect(":memory:")
            con.executescript("""
                CREATE TABLE entities(entity_id, canonical_name, entity_type, id_namespace, birth_year, death_year, nationality_text);
                CREATE TABLE works(work_id, artist_entity_id, holding_entity_id, url, first_seen_at);
                INSERT INTO entities VALUES ('person', '김작가', 'person', 'moma', 1946, NULL, 'Serbian');
                INSERT INTO entities VALUES ('holder', 'The Museum of Modern Art', 'organization', 'moma', NULL, NULL, NULL);
                INSERT INTO works VALUES ('before', 'person', 'holder', 'https://x/before', '2026-11-10T14:59:59Z');
                INSERT INTO works VALUES ('boundary', 'person', 'holder', 'https://x/boundary', '2026-11-10T15:00:00Z');
                INSERT INTO works VALUES ('later', 'person', 'holder', 'https://x/later', '2026-11-11T01:00:00+09:00');
                INSERT INTO works VALUES ('missing', 'person', 'holder', 'https://x/missing', NULL);
                INSERT INTO works VALUES ('invalid', 'person', 'holder', 'https://x/invalid', 'unknown');
                INSERT INTO works VALUES ('dateonly', 'person', 'holder', 'https://x/dateonly', '2026-11-10');
                INSERT INTO works VALUES ('naive', 'person', 'holder', 'https://x/naive', '2026-11-10T14:59:59');
            """)
            return con
        with mock.patch.object(shorts, "_db", side_effect=connection):
            previous = shorts.artist_facts("김작가", asof=dt.date(2026, 11, 9))
            current = shorts.artist_facts("김작가", asof=dt.date(2026, 11, 10))
            following = shorts.artist_facts("김작가", asof=dt.date(2026, 11, 11))
        self.assertEqual(previous["holdings"], [])
        self.assertEqual(current["holdings"], [("뉴욕 현대미술관(MoMA)", 1)])
        self.assertEqual(current["holding_sources"], ["https://x/before"])
        self.assertEqual(following["holdings"], [("뉴욕 현대미술관(MoMA)", 3)])


class ArtistRerenderTest(unittest.TestCase):
    def test_explicit_script_preserves_original_subject_without_rotation_or_history(self):
        s = dict(fmt="artist", subject="원래 작가", title="원래 작가 — 확인된 기록", sources=["https://x/source"],
                 beats=[shorts.beat("hook", "원래 작가", "확인된 기록입니다."), shorts.end_beat()])
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(shorts, "script_for", side_effect=AssertionError("rotation")), \
                mock.patch.object(shorts, "recent_subjects", side_effect=AssertionError("history")), \
                mock.patch.object(shorts, "music_bed", return_value=Path(tmp) / "music.wav"), \
                mock.patch.object(shorts, "renderer", return_value=Path(tmp) / "renderer"), mock.patch.object(shorts.subprocess, "run"):
            meta = shorts.make_one("KR", page(), Path(tmp), voice=False, script=s)
            saved = json.loads((Path(tmp) / "KR.json").read_text(encoding="utf-8"))
        self.assertEqual(meta["subject"], "원래 작가")
        self.assertEqual(saved["subject"], "원래 작가")
        self.assertEqual(saved["script"], [b["say"] for b in s["beats"]])


class RoundupTest(unittest.TestCase):
    def test_closing_skips_same_day_endings_when_there_is_choice_and_one_venue_once(self):
        items = [show(1, end="2026-11-10"), show(2, end="2026-11-12"), show(3, end="2026-11-13", venue="미술관2"),
                 show(4, end="2026-11-14"), show(5, end="2026-11-15"), show(6, end="2026-11-16")]
        got = shorts.roundup_items(page(exhibitions=dict(all=dict(closing=items))), "closing")
        self.assertEqual([e["id"] for e in got], ["evt_2", "evt_4", "evt_5"])

    def test_upcoming_roundup_reads_ordinals_and_dates(self):
        items = [show(i, start=f"2026-11-1{i}", end="2026-12-20") for i in (1, 2, 3)]
        with NO_TR:
            s = shorts.fmt_roundup(page(exhibitions=dict(all=dict(upcoming=items))), "upcoming")
        lists = [b for b in s["beats"] if b["layout"] == "list"]
        self.assertEqual([b["num"] for b in lists], ["01", "02", "03"])
        self.assertTrue(lists[0]["say"].startswith("첫 번째. 서울 미술관1"))
        self.assertEqual(lists[0]["kicker"], "11월 11일 개막 · 내일")

    def test_thin_material_gives_no_roundup(self):
        self.assertIsNone(shorts.fmt_roundup(page(exhibitions=dict(all=dict(upcoming=[show(1, start="2026-11-12")]))), "upcoming"))


class NewsFormatTest(unittest.TestCase):
    def test_filler_topics_and_machine_fragments_are_left_out(self):
        good = [dict(title=f"국립현대미술관 {i}번째 소장품 기증 발표와 전시 계획", date="2026-11-09", topic=t, n_outlets=3, url="u")
                for i, t in ((1, "기관"), (2, "전시·프로그램"), (3, "시장·경매·아트페어"))]
        bad = [dict(title="아이돌 사진전 개최..팬 향한 애정(공식)", date="2026-11-09", topic="그 밖의 소식", n_outlets=40, url="u"),
               dict(title="Séraphine 루이 2분", title_ko="Séraphine 루이 2분", date="2026-11-09", topic="기관", n_outlets=9, url="u")]
        s = shorts.fmt_news(page(news_week=bad + good))
        self.assertEqual(len([b for b in s["beats"] if b["layout"] == "list"]), 3)
        self.assertNotIn("아이돌", " ".join(b["title"] for b in s["beats"]))
        self.assertIn(("보도", "출처 3곳"), s["beats"][1]["rows"])


class RotationTest(unittest.TestCase):
    def test_editions_start_on_different_formats_the_same_morning(self):
        d = dt.date(2026, 11, 10)
        firsts = [shorts.rotation_for(e, d)[0] for e in shorts.EDITIONS]
        self.assertEqual(len(set(firsts)), 4)
        self.assertEqual(set(shorts.rotation_for("KR", d)), set(shorts.ROTATION))

    def test_falls_through_to_the_next_format_with_material(self):
        items = [show(i, start=f"2026-11-1{i}", end="2026-12-20") for i in (1, 2, 3)]
        with NO_TR, NO_FACTS:
            s = shorts.script_for(page(exhibitions=dict(all=dict(upcoming=items))))
        self.assertEqual(s["fmt"], "upcoming")


class WordingTest(unittest.TestCase):
    def test_spoken_rewrites_outlet_counts(self):
        self.assertEqual(shorts.spoken("이번 주 6개 매체가 다뤘다"), "이번 주 언론이 잇따라 다뤘다")
        self.assertEqual(shorts.spoken("백남준, 최근 석 달 동안 51개 매체에 나온 작가"), "백남준, 석 달 사이 51곳에서 이름이 나왔다")

    def test_say_drops_marks_the_voice_would_read(self):
        self.assertEqual(shorts.clean_say("《빛》 · 서울…개막(공식).."), "빛, 서울, 개막.")

    def test_city_inside_venue_is_not_repeated(self):
        self.assertEqual(shorts.loc(dict(venue="서울시립미술관", city="Seoul")), "서울시립미술관")
        self.assertEqual(shorts.loc(dict(venue="Pinault Collection", city="Venice")), "베네치아 Pinault Collection")


if __name__ == "__main__":
    unittest.main()
