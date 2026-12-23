import collections
import copy
import datetime as dt
import sqlite3
import unittest
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from artrend_mag import why
from artrend_mag.daily_trend import Trend
from artrend_mag.web_export import Exporter, show_key, uniq_shows

D = dt.date(2026, 11, 26)


def selection(shows=1, press=1):
    return dict(basis="ranked_channels", asof=D.isoformat(),
                reason="전시와 최근 소식" if shows and press else "여러 출처의 최근 소식" if press else "여러 출처의 전시 정보",
                window=dict(exhibitions=dict(start="2026-10-27", end="2026-12-26"),
                            press=dict(start="2026-11-20", end="2026-11-26")),
                counts=dict(exhibition_sources=shows, press_outlets=press, channels=shows + press),
                score=shows + press + (5 if shows and press else 0))


def show(**kw):
    row = dict(id="e1", title="빛의 경로", venue="서울시립미술관", kind="museum", type="exhibition",
               start="2026-11-21", end="2026-12-20", status="전시 중", artists=["김작가"], url="https://museum.test/light")
    return dict(row, **kw)


def press(**kw):
    row = dict(title="김작가, 빛의 경로에서 신작 공개", outlet="문화일보", date="2026-11-25",
               url="https://press.test/light", n_outlets=1)
    return dict(row, **kw)


def artist(**kw):
    return dict(dict(name="김작가", shows=[show()], press=[press()], selection=selection()), **kw)


class ArtistVB:
    def __init__(self):
        self.events = {}
        self.sources = {"g1": dict(source_kind="gallery", name="같은 전시장"),
                        "g2": dict(source_kind="museum", name="같은 전시장")}
        self.entities = {"a": dict(canonical_name="김작가", entity_type="person"),
                         "b": dict(canonical_name="박작가", entity_type="person"),
                         "c": dict(canonical_name="이작가", entity_type="person")}
        self.participants = collections.defaultdict(list)
        self.event_evidence = {}
        self.con = SimpleNamespace(execute=lambda *_: [])

    def add_show(self, key, start="2026-11-21", end="2026-12-20", source="g1", artists=("a",), edition="KR", **fields):
        row = dict(event_id=key, title=f"전시 {key}", source_id=source, event_type="exhibition", edition_region=edition,
                   start_date=start, end_date=end, start_precision="day", city="Seoul", country_code="KR",
                   organizer_entity_id=None, announced_date=None, url=f"https://museum.test/{key}")
        row.update(fields)
        self.events[key] = row
        self.participants[key] = [dict(entity_id=eid, name_as_listed=self.entities[eid]["canonical_name"],
                                      role="artist", extraction_method="structured_field") for eid in artists]
        return row

    def entity_link(self, eid, name=None):
        return name or eid

    def event_link(self, eid):
        return self.events[eid]["title"]

    def source_label(self, article, bare=False):
        return article.get("publisher") or article["source_id"]

    def ko_of(self, *args):
        return None

    def stories(self, *args):
        return []

    def notes_by_url(self, *args):
        return {}


def story(eid="a", outlets=("o1",), title="김작가, 빛의 경로 전시", key="a1", date="2026-11-25"):
    a = dict(article_id=key, title=title, canonical_url=f"https://press.test/{key}", source_id="o1", publisher="문화일보",
             published_at=date, excerpt=None)
    name = {"a": "김작가", "b": "박작가", "c": "이작가"}[eid]
    return dict(lead=a, members=[a], names=[(name, eid)], outlets=list(outlets), topic_label="전시")


def rank(vb, stories, edition="KR"):
    tr = Trend(vb, edition, D)
    with patch("artrend_mag.editorial.load_notes_upto", return_value={"awards": {}}), patch.object(tr, "so_what", return_value=""):
        tr.artists_axis(stories)
    return tr


def exporter(vb):
    out = object.__new__(Exporter)
    out.vb, out.images = vb, {}
    return out


class WhyTest(unittest.TestCase):
    def test_cause_named_by_most_titles_wins(self):
        self.assertEqual(why.driver(["작가 A 회고전 개막", "A 회고전 리뷰", "A, 수상"])[0], "대규모 회고전")
        self.assertEqual(why.driver(["경매서 30억 원에 낙찰…최고가"])[0], "경매 기록")
        self.assertIsNone(why.driver(["새 소식", ""]))
        self.assertEqual(why.driver(["공모전 선정작가 B 개인전", "B 개인전 개막"])[0], "수상·선정")

    def test_abroad_is_read_from_the_korean_desk_only(self):
        t = ["백남준아트센터, 상파울루 미술관과 공동기획전 개막"]
        self.assertEqual(why.driver(t, "KR")[0], "해외 기관 진출")
        self.assertIsNone(why.driver(["런던 테이트 전시"], "EUROPE"))

    def test_director_title_is_not_an_acquisition(self):
        self.assertIsNone(why.driver(["문화재연구소장 발표"]))

    def test_keyword_reasons_by_kind(self):
        self.assertEqual(why.keyword(dict(label="경주아트페어", kind="행사"))[0], "페어 주간")
        self.assertIn("재평가", why.keyword(dict(label="회고전", kind="형식"))[1])
        self.assertEqual(why.keyword(dict(label="판화", kind="매체", examples=[]))[0], "판화 전시 잇따름")

    def test_show_closing_and_opening(self):
        self.assertEqual(why.show(dict(title="풍경", status="종료 D-4", artists=["a", "b"]))[0], "곧 종료")
        self.assertEqual(why.show(dict(title="풍경", status="개막 D-1", artists=[]))[0], "곧 개막")


class ArtistReasonTest(unittest.TestCase):
    def assert_editorial_prose(self, text):
        self.assertTrue(text.endswith("."))
        self.assertNotRegex(text, r"\d{4}-\d{2}-\d{2}|±\d+일|최근 \d+일|\d+(?:개|곳) 출처")
        for inventory in ("목록 선정", "집계", "기사·공지", "출처명", "「", "보도 증가로 해석", "보도가 늘어서 선정"):
            self.assertNotIn(inventory, text)

    def test_all_editions_explain_the_current_opportunity_not_the_source_inventory(self):
        for edition in ("KR", "JP", "AMERICAS", "EUROPE"):
            with self.subTest(edition=edition):
                result = why.artist(artist(), edition)
                self.assertIsInstance(result, tuple)
                self.assertEqual(len(result), 2)
                self.assertEqual(result[0], "전시와 최근 소식")
                self.assertIn("서울시립미술관의 《빛의 경로》에 참여하고 있다.", result[1])
                self.assertIn("지금 전시에서 작품을 직접 보며 작가의 작업을 살펴볼 때다.", result[1])
                self.assertNotIn("문화일보", result[1])
                self.assertNotIn(press()["title"], result[1])
                self.assertNotIn("주목하는 작가라는", result[1])
                self.assert_editorial_prose(result[1])

    def test_names_and_roster_size_do_not_prove_a_solo_or_museum_motive(self):
        for names in (["Sarah Sze"], ["Sarah Sze", "Other Artist"]):
            with self.subTest(names=names):
                a = artist(name="Sarah Sze", press=[], selection=dict(asof=D.isoformat()),
                           shows=[show(title="Sarah Sze: Forever", venue="MoMA", artists=names)])
                label, text = why.artist(a, "AMERICAS")
                self.assertEqual(label, "전시 확인")
                self.assertIn("참여하고 있다", text)
                self.assertIn("MoMA의 《Sarah Sze: Forever》", text)
                for claim in ("개인전", "가치를 인정", "인정받", "기획전 초대", "보도 집중", "기사도 이어"):
                    self.assertNotIn(claim, text)

    def test_future_retrospective_overrides_a_stale_on_view_status(self):
        a = artist(shows=[show(title="김작가 회고전", start="2026-12-01", end="2027-03-01", status="전시 중")],
                   press=[], selection=dict(asof=D.isoformat()))
        label, text = why.artist(a)
        self.assertEqual(label, "곧 개막")
        self.assertIn("《김작가 회고전》에 참여할 예정이다.", text)
        self.assertIn("개막을 앞둔 지금", text)
        self.assertNotIn("전시 중", text)
        self.assertNotIn("열렸다", text)
        self.assert_editorial_prose(text)

    def test_date_boundaries_and_unknown_end_are_not_inferred(self):
        cases = [("2026-11-26", "2026-11-26", "참여하고 있다", "지금 전시에서 작품을 직접 보며"),
                 ("2026-11-27", "2026-12-01", "참여할 예정이다", "개막을 앞둔 지금"),
                 ("2026-11-01", "2026-11-25", "참여했다", "전시가 끝난 지금"),
                 ("2026-11-25", None, "참여 작가로 확인된다", "종료일이 확인되지 않아")]
        for start, end, action, opportunity in cases:
            with self.subTest(start=start, end=end):
                a = artist(shows=[show(start=start, end=end)], press=[], selection=dict(asof=D.isoformat()))
                text = why.artist(a)[1]
                self.assertIn(action, text)
                self.assertIn(opportunity, text)
                self.assert_editorial_prose(text)
                if end is None:
                    self.assertIn("현재 관람 가능 여부는 알 수 없지만", text)
                    self.assertNotIn("전시 중", text)
                    self.assertNotIn("직접 보며", text)
                if end and end < D.isoformat():
                    self.assertNotIn("직접 보며", text)

    def test_missing_asof_does_not_turn_a_schedule_into_an_on_view_claim(self):
        a = artist(press=[], selection={})
        text = why.artist(a)[1]
        self.assertIn("참여 작가로 확인된다", text)
        self.assertIn("현재 관람 가능 여부는 알 수 없지만", text)
        self.assertNotIn("참여하고 있다", text)
        self.assertNotIn("직접 보며", text)

    def test_missing_invalid_or_imprecise_sources_are_insufficient(self):
        for invalid in (dict(start=None), dict(start="2026-02-30"), dict(start="2026-12-21"),
                        dict(start_precision="month"), dict(url=None), dict(title="")):
            with self.subTest(invalid=invalid):
                a = artist(shows=[show(**invalid)], press=[])
                self.assertEqual(why.artist(a)[0], "근거 부족")
                self.assertEqual(why.artist_evidence(a), [])
        for invalid in (dict(date=None), dict(date="2026-02-30"), dict(url=None), dict(title=""),
                        dict(date="2026-11-19"), dict(date="2026-11-27")):
            with self.subTest(invalid=invalid):
                p = press(title="김작가의 신작 공개")
                p.update(invalid)
                self.assertEqual(why.artist(artist(shows=[], press=[p]))[0], "근거 부족")
                self.assertEqual(why.artist_evidence(artist(shows=[], press=[p])), [])

    def test_recent_press_boundaries_keep_both_endpoints(self):
        for date in ("2026-11-20", "2026-11-26"):
            with self.subTest(date=date):
                a = artist(shows=[], press=[press(title="김작가의 신작 공개", date=date, source_kind="media")])
                self.assertIn("작가의 신작을 다룬 보도가 나왔다", why.artist(a)[1])
                self.assertEqual(why.artist_evidence(a)[0]["date"], date)

    def test_no_evidence_never_becomes_press_attention_or_a_category_claim(self):
        a = artist(shows=[], press=[], cats=["전시 중", "개인전"])
        label, text = why.artist(a)
        self.assertEqual(label, "근거 부족")
        self.assertIn("근거가 부족", text)
        self.assertNotIn("보도 집중", text)
        self.assertNotIn("여러 매체가 이 작가를 다뤘다", text)
        self.assertEqual(why.keyword(dict(label="김작가", kind="작가", examples=[]))[0], "근거 부족")

    def test_raw_unique_counts_stay_separate_from_the_narrative_and_are_not_mutated(self):
        a = artist(selection=selection(2, 1), shows=[show(), show(id="e2"), show(id="e3")],
                   press=[press(n_outlets=99), press(n_outlets=99)])
        before = copy.deepcopy(a)
        evidence = why.artist_evidence(a)
        text = why.artist(a)[1]
        self.assertNotIn("2개 출처", text)
        self.assertNotIn("1곳 출처", text)
        self.assertNotIn("3개 출처", text)
        self.assertNotIn("99곳", text)
        self.assertNotIn("기관 2곳", text)
        self.assert_editorial_prose(text)
        self.assertEqual(a, before)
        self.assertEqual(why.artist_evidence(a), evidence)
        self.assertEqual(a["selection"], selection(2, 1))

    def test_strongest_dated_show_and_named_press_lead_the_evidence(self):
        live = show(id="live", title="지금의 빛")
        relevant = press(title="김작가 신작 공개", source_kind="media")
        a = artist(shows=[show(id="ended", title="지난 전시", start="2026-11-01", end="2026-11-20"),
                          show(id="soon", title="다음 전시", start="2026-11-28"), live, dict(live)],
                   press=[press(title="다른 작가의 수상", date="2026-11-26", url="https://press.test/other"), relevant, relevant])
        text = why.artist(a)[1]
        self.assertIn("지금의 빛", text)
        self.assertIn("작가의 신작을 다룬 보도가 나왔다", text)
        self.assertIn("새로 소개된 작업을 살펴볼 때다", text)
        self.assertNotIn("지난 전시", text)
        self.assertNotIn("다른 작가의 수상", text)
        evidence = why.artist_evidence(a)
        self.assertEqual([e["kind"] for e in evidence[:2]], ["exhibition", "press"])
        self.assertEqual(evidence[0]["title"], "지금의 빛")
        self.assertEqual(evidence[1]["title"], relevant["title"])
        self.assertEqual(len(evidence), len({(e["kind"], e["url"]) for e in evidence}))
        for e in evidence:
            self.assertTrue(e["date"])
            self.assertTrue(e["url"])
            self.assertIn("venue" if e["kind"] == "exhibition" else "outlet", e)

    def test_unrelated_press_title_does_not_manufacture_a_cause(self):
        title = "다른 미술관, 새 관장 임명과 작품 기증 발표"
        a = artist(shows=[], press=[press(title=title)], selection=selection(0, 2))
        label, text = why.artist(a)
        self.assertEqual(label, "근거 부족")
        self.assertNotIn(title, text)
        self.assertIn("구체적인 활동 근거가 부족", text)
        self.assertNotIn("기관이 작품의 가치를 인정", text)
        self.assertEqual(why.artist_evidence(a)[0]["title"], title)
        self.assertFalse(why.artist_named("백남준", "백남준아트센터, 수험생 할인"))
        self.assertFalse(why.artist_named("Ann", "Joann wins a prize"))

    def test_named_but_unrelated_events_do_not_become_the_artists_activity(self):
        for title in ("김작가가 방문한 다른 작가 회고전", "김작가도 축하한 박작가 수상",
                      "김작가, 박작가의 신작 공개 현장을 찾다", "다른김작가 신작 공개", "백남준아트센터 신작 공개"):
            with self.subTest(title=title):
                name = "백남준" if title.startswith("백남준") else "김작가"
                a = artist(name=name, press=[press(title=title, source_kind="media")])
                text = why.artist(a)[1]
                self.assertNotIn("회고전", text)
                self.assertNotIn("수상", text)
                self.assertNotIn("신작", text)
                self.assertIn("지금 전시에서 작품을 직접 보며", text)
                self.assertEqual(why.artist(dict(a, shows=[]))[0], "근거 부족")

    def test_explicit_work_and_interview_relations_work_across_editions(self):
        cases = [("KR", "김작가", "김작가의 신작 공개", "작가의 신작을 다룬", "새로 소개된 작업을 살펴볼 계기다"),
                 ("JP", "草間彌生", "草間彌生の新作", "작가의 신작을 다룬", "새로 소개된 작업을 살펴볼 계기다"),
                 ("AMERICAS", "Sarah Sze", "New work by Sarah Sze", "작가의 신작을 다룬", "새로 소개된 작업을 살펴볼 계기다"),
                 ("EUROPE", "Peter Doig", "Interview with Peter Doig", "작가의 인터뷰를 실은", "작가의 이야기를 직접 들어볼 계기다")]
        for edition, name, title, topic, opportunity in cases:
            with self.subTest(edition=edition):
                a = artist(name=name, shows=[], press=[press(title=title, source_kind="media")], selection=selection(0, 1))
                label, text = why.artist(a, edition)
                self.assertEqual(label, "여러 출처의 최근 소식")
                self.assertIn(topic, text)
                self.assertIn(opportunity, text)
                self.assertNotIn(title, text)
                self.assert_editorial_prose(text)

    def test_ambiguous_newer_mention_does_not_hide_an_explicit_older_work_story(self):
        a = artist(press=[press(title="김작가가 방문한 박작가 회고전", date="2026-11-26", url="https://press.test/visit"),
                          press(title="김작가의 신작 공개", source_kind="media")])
        text = why.artist(a)[1]
        self.assertIn("작가의 신작을 다룬 보도가 나왔다", text)
        self.assertNotIn("회고전", text)
        self.assertEqual(why.artist_evidence(a)[1]["title"], "김작가가 방문한 박작가 회고전")

    def test_gallery_announcement_is_not_a_venue_or_independent_press_claim(self):
        a = artist(name="Marina Abramović",
                   shows=[show(title="Neue Nationalgalerie, Berlin", venue="Lisson Gallery",
                               venue_basis="organizer_or_source")],
                   press=[press(title="New works by Marina Abramović", outlet="Lisson Gallery",
                                source_kind="gallery")])
        label, text = why.artist(a)
        self.assertIn("Lisson Gallery에서 안내한", text)
        self.assertIn("작가의 신작을 다룬 갤러리 공지가 나왔다", text)
        self.assertNotIn("Lisson Gallery에서 전시", text)
        self.assertNotIn("독립 언론", text)
        self.assertNotIn("보도", text)
        self.assert_editorial_prose(text)

    def test_sale_shortlist_acquisition_and_hammer_remain_evidence_not_merit_claims(self):
        cases = [("김작가 작품, 경매에서 3억원에 낙찰", "김작가"), ("Kim shortlisted for the Turner Prize", "Kim"),
                 ("김작가 작품 기증 발표", "김작가"), ("Felipe Baeza: Anima, Hammer Museum", "Felipe Baeza")]
        for title, name in cases:
            with self.subTest(title=title):
                a = artist(name=name, shows=[], press=[press(title=title)], selection=selection(0, 2))
                label, text = why.artist(a)
                self.assertEqual(label, "여러 출처의 최근 소식" if name == "김작가" else "근거 부족")
                self.assertNotIn(title, text)
                self.assertEqual(why.artist_evidence(a)[0]["title"], title)
                for claim in ("새 가격 기록", "수상했다", "상을 받거나", "가치를 인정", "시장 평가가 달라", "대규모 회고전"):
                    self.assertNotIn(claim, text)
                self.assert_editorial_prose(text)

    def test_unknown_publisher_kind_is_not_promoted_to_reporting(self):
        a = artist(shows=[], press=[press(title="김작가의 신작 공개")])
        text = why.artist(a)[1]
        self.assertIn("작가의 신작을 다룬 글이 나왔다", text)
        self.assertNotIn("보도", text)

    def test_reporting_does_not_change_the_verified_exhibition_state(self):
        cases = [("2026-11-01", "2026-11-25", "전시가 끝난 지금"),
                 ("2026-11-01", None, "현재 관람 가능 여부는 알 수 없지만"),
                 ("2026-11-27", "2026-12-20", "개막을 앞두고")]
        for start, end, opportunity in cases:
            with self.subTest(start=start, end=end):
                a = artist(shows=[show(start=start, end=end)],
                           press=[press(title="김작가 회고전, 다음 달 개막", source_kind="media")])
                text = why.artist(a)[1]
                self.assertIn("작가의 회고전을 다룬 보도가 나왔다", text)
                self.assertIn(opportunity, text)
                self.assertNotIn("참여하고 있다", text)
                self.assertNotIn("직접 보며", text)

    def test_screenshot_fixture_keeps_the_current_show_and_other_retrospective_distinct(self):
        selected = selection(1, 4)
        selected.update(asof="2026-12-01", window=dict(exhibitions=dict(start="2026-11-01", end="2026-12-31"),
                                                      press=dict(start="2026-11-25", end="2026-12-01")))
        retrospective = '"스마트폰 사진 무료 인화부터 거장 문선호 회고전까지"… 양재 aT센터서...'
        festival = "제11회 대한민국사진축전 12월 3일 개막-문선호 회고전부터 AI이미지까지"
        a = artist(name="문선호", selection=selected,
                   shows=[show(title="《확산의 물결》", start="2026-11-25", end="2027-03-21", artists=["문선호", "이경모"],
                               venue_basis="organizer_or_source")],
                   press=[press(title=retrospective, date="2026-11-26", outlet="woodkorea.co.kr", source_kind="media"),
                          press(title=festival, source_kind="media", url="https://press.test/festival",
                                excerpt="12월 3일부터 6일까지 aT센터에서 열리는 대한민국사진축전은 문선호 회고전을 소개한다.")])
        before = copy.deepcopy(a)
        label, text = why.artist(a)
        self.assertEqual(label, "전시와 최근 소식")
        self.assertEqual(text, "서울시립미술관에서 안내한 《확산의 물결》에 참여하고 있다. "
                         "최근에는 작가의 회고전을 다룬 보도가 나왔다. "
                         "전시에서 작품을 보고 관련 글을 함께 읽으며 그동안의 작업을 돌아볼 때다.")
        for unsupported in ("《확산의 물결》 회고전", "회고전이 열렸다", "보도를 이끌", "보도가 이어", "거장", "대규모", "AI이미지"):
            self.assertNotIn(unsupported, text)
        self.assert_editorial_prose(text)
        self.assertEqual([e["title"] for e in why.artist_evidence(a)], ["《확산의 물결》", retrospective, festival])
        self.assertEqual(a, before)

    def test_representative_and_new_work_reporting_provides_a_concrete_reading_opportunity(self):
        a = artist(name="이슬기", shows=[show(title="《요모조모 이슬기》", artists=["이슬기"])],
                   press=[press(title="이불에 속담을 새기다… 이슬기 대표작·신작 70여 점 공개", source_kind="media")])
        text = why.artist(a)[1]
        self.assertIn("《요모조모 이슬기》에 참여하고 있다", text)
        self.assertIn("대표작과 신작을 함께 소개하는 보도가 나왔다", text)
        self.assertIn("기존 작업과 새 작업을 나란히 살펴볼 때다", text)
        self.assertNotIn("70", text)
        self.assertNotIn("개인전", text)
        self.assert_editorial_prose(text)

    def test_exhibition_brackets_are_normalized_without_rewriting_evidence_titles(self):
        cases = [("빛의 경로", "《빛의 경로》"), ("《빛의 경로》", "《빛의 경로》"),
                 ("《 《빛의 경로》 》", "《빛의 경로》"), ("《빛》과 《경로》", "《빛》과 《경로》"),
                 ("서울 기획전 《빛의 경로》", "서울 기획전 《빛의 경로》")]
        for title, rendered in cases:
            with self.subTest(title=title):
                a = artist(shows=[show(title=title)], press=[])
                text = why.artist(a)[1]
                self.assertIn(f"서울시립미술관의 {rendered}에 참여하고 있다.", text)
                self.assertNotIn("《《", text)
                self.assertNotIn("》》", text)
                self.assertEqual(why.artist_evidence(a)[0]["title"], title)


class ArtistSelectionTest(unittest.TestCase):
    def test_rank_counts_unique_sources_and_outlets_at_the_exact_boundaries(self):
        vb = ArtistVB()
        vb.add_show("ending", start="2026-10-01", end="2026-10-27")
        vb.add_show("duplicate", source="g1")
        vb.add_show("starting", start="2026-12-26", end="2026-12-31", source="g2")
        vb.add_show("too_old", start="2026-10-01", end="2026-10-26", source="old")
        vb.add_show("too_late", start="2026-12-27", end="2027-01-01", source="future")
        stories = [story(outlets=("o1", "o1", "o2")), story(outlets=("o2",), key="a2")]
        tr = rank(vb, stories)
        p = tr.people[0]
        self.assertEqual((p["shows"], p["press"]), (2, 2))
        self.assertEqual(p["selection"], selection(2, 2))
        card = exporter(vb).artists(tr, dict(featured=[], opened=[], upcoming=[]), stories, D)[0]
        self.assertEqual(card["selection"], selection(2, 2))
        text = card["summary"][0]
        self.assertNotIn("2개 출처", text)
        self.assertNotIn("기관 2곳", text)
        self.assertIn("지금 전시에서 작품을 직접 보며", text)

    def test_cross_channel_bonus_and_order_stay_unchanged(self):
        vb = ArtistVB()
        vb.add_show("cross", artists=("a",))
        vb.add_show("one", artists=("c",))
        vb.add_show("two", source="g2", artists=("c",))
        tr = rank(vb, [story("b", outlets=tuple(f"o{i}" for i in range(6)), title="박작가 작품", key="b"), story()])
        self.assertEqual([p["name"] for p in tr.people], ["김작가", "박작가", "이작가"])
        self.assertEqual([p["selection"]["score"] for p in tr.people], [7, 6, 2])
        self.assertEqual([p["selection"]["reason"] for p in tr.people], ["전시와 최근 소식", "여러 출처의 최근 소식", "여러 출처의 전시 정보"])

    def test_export_keeps_raw_counts_before_replacing_them_with_source_lists(self):
        vb = ArtistVB()
        vb.add_show("a")
        st = story(outlets=("o1", "o2", "o2"))
        tr = rank(vb, [st])
        before = copy.deepcopy(tr.people)
        card = exporter(vb).artists(tr, dict(featured=[], opened=[], upcoming=[]), [st], D)[0]
        self.assertIsInstance(card["shows"], list)
        self.assertIsInstance(card["press"], list)
        self.assertEqual(card["selection"], selection(1, 2))
        self.assertEqual(tr.people, before)
        self.assertEqual(card["summary"], [card["why"][1]])
        self.assertEqual(len(card["why"]), 2)
        self.assertEqual([e["kind"] for e in card["reason_evidence"]], ["exhibition", "press"])

    def test_each_fallback_section_is_an_editorial_candidate_not_a_solo_or_press_rank(self):
        for section in ("featured", "opened", "upcoming"):
            with self.subTest(section=section):
                vb = ArtistVB()
                ev = vb.add_show("group", start="2026-11-28" if section == "upcoming" else "2026-11-24", artists=("a", "b"))
                tr, out = Trend(vb, "KR", D), exporter(vb)
                ex = dict(featured=[], opened=[], upcoming=[])
                ex[section] = [out.event_row(ev, tr)]
                cards = out.artists(tr, ex, [], D)
                self.assertEqual([c["entity_id"] for c in cards], ["a", "b"])
                for card in cards:
                    self.assertEqual(card["selection"]["basis"], "editorial_exhibition")
                    self.assertEqual(card["selection"]["section"], section)
                    self.assertEqual(card["selection"]["counts"], dict(exhibition_sources=None, press_outlets=None, channels=None))
                    self.assertNotIn("score", card["selection"])
                    self.assertEqual(card["why"][0], "전시 일정에서 선정")
                    self.assertIn("참여", card["why"][1])
                    self.assertIn("작가의 작업을", card["why"][1])
                    self.assertNotIn("선정", card["why"][1])
                    self.assertNotIn("보도", card["why"][1])
                    self.assertNotIn("개인전", card["why"][1])
                    self.assertNotIn("개인전", card["cats"])
                    self.assertEqual(card["press"], [])
                    if section == "upcoming":
                        self.assertIn("참여할 예정이다", card["why"][1])
                        self.assertIn("개막을 앞둔 지금", card["why"][1])
                        self.assertNotIn("전시 중", card["why"][1])

    def test_ongoing_only_evidence_selects_both_artists_in_every_edition(self):
        names = {"KR": ("김작가", "박작가"), "JP": ("草間彌生", "奈良美智"),
                 "AMERICAS": ("Sarah Sze", "Julie Mehretu"), "EUROPE": ("Mona Hatoum", "Olafur Eliasson")}
        for edition, participants in names.items():
            with self.subTest(edition=edition):
                vb = ArtistVB()
                for eid, name in zip(("a", "b"), participants):
                    vb.entities[eid]["canonical_name"] = name
                ev = vb.add_show("ongoing", start="2026-06-01", end="2027-03-01", artists=("a", "b"), edition=edition)
                vb.participants[ev["event_id"]][1]["role"] = "exhibitor"
                tr, out = rank(vb, [], edition), exporter(vb)
                self.assertEqual(getattr(tr, "people", []), [])
                ex = out.exhibitions(tr, D)
                self.assertTrue(all(not ex[s] for s in ("featured", "opened", "upcoming")))
                cards = out.artists(tr, ex, [], D)
                self.assertEqual([c["name"] for c in cards], list(participants))
                self.assertEqual([c["entity_id"] for c in cards], ["a", "b"])
                for card in cards:
                    self.assertEqual(card["selection"]["basis"], "editorial_exhibition")
                    self.assertEqual(card["selection"]["section"], "open_now")
                    self.assertEqual(card["selection"]["exhibition_id"], ev["event_id"])
                    self.assertEqual(card["selection"]["window"]["exhibitions"],
                                     dict(start=D.isoformat(), end=D.isoformat(), basis="overlap"))
                    self.assertEqual(card["selection"]["counts"], dict(exhibition_sources=None, press_outlets=None, channels=None))
                    self.assertNotIn("score", card["selection"])
                    self.assertEqual([(s["id"], s["start"], s["end"], s["status"]) for s in card["shows"]],
                                     [(ev["event_id"], "2026-06-01", "2027-03-01", "전시 중")])
                    self.assertEqual(card["reason_evidence"][0]["date"], "2026-06-01")
                    self.assertEqual(card["reason_evidence"][0]["url"], ev["url"])
                    self.assertEqual(card["press"], [])
                    self.assertIn("참여하고 있다", card["why"][1])
                    self.assertNotIn("개막을 앞", card["why"][1])

    def test_ongoing_selection_is_not_truncated_by_the_exhibition_browser(self):
        vb = ArtistVB()
        for i in range(80):
            vb.add_show(f"unnamed-{i}", start="2026-06-01", artists=())
        ev = vb.add_show("named-after-display-cap", start="2026-06-01", end="2027-03-01")
        tr, out = rank(vb, []), exporter(vb)
        ex = out.exhibitions(tr, D)
        self.assertEqual(ex["open_count"], 81)
        self.assertNotIn(ev["event_id"], [s["id"] for s in ex["all"]["open_now"]])
        cards = out.artists(tr, ex, [], D)
        self.assertEqual([c["entity_id"] for c in cards], ["a"])
        self.assertEqual(cards[0]["selection"]["exhibition_id"], ev["event_id"])

    def test_ranked_precedence_and_editorial_section_order_survive_duplicates(self):
        vb = ArtistVB()
        featured = vb.add_show("featured", artists=("a", "b"))
        opened = vb.add_show("opened", artists=("b",))
        ongoing = vb.add_show("ongoing", start="2026-06-01", artists=("c",))
        st = story()
        tr, out = rank(vb, [st]), exporter(vb)
        before = copy.deepcopy(tr.people)
        ex = dict(featured=[out.event_row(featured, tr)], opened=[out.event_row(opened, tr)],
                  upcoming=[], all=dict(open_now=[out.event_row(ongoing, tr)]))
        cards = out.artists(tr, ex, [st], D)
        self.assertEqual([c["entity_id"] for c in cards], ["a", "b", "c"])
        self.assertEqual(cards[0]["selection"], selection())
        self.assertEqual(cards[1]["selection"]["section"], "featured")
        self.assertEqual(cards[2]["selection"]["section"], "open_now")
        self.assertEqual(tr.people, before)

    def test_nine_person_cap_keeps_ranked_artists_before_either_editorial_participant(self):
        for ranked_count in (8, 9, 12):
            with self.subTest(ranked_count=ranked_count):
                vb = ArtistVB()
                ev = vb.add_show("two-artists", start="2026-06-01", artists=("a", "b"))
                tr, out = Trend(vb, "KR", D), exporter(vb)
                tr.people = [dict(entity_id=f"ranked-{i}", name=f"Ranked Artist {i}", shows=0, press=2,
                                  selection=selection(0, 2)) for i in range(ranked_count)]
                cards = out.artists(tr, dict(featured=[], opened=[], upcoming=[]), [], D)
                expected = [f"ranked-{i}" for i in range(min(ranked_count, 9))]
                if ranked_count == 8:
                    expected.append("a")
                    self.assertEqual(cards[-1]["selection"]["exhibition_id"], ev["event_id"])
                self.assertEqual([c["entity_id"] for c in cards], expected)
                self.assertEqual(len(cards), 9)
                self.assertTrue(all(c["selection"] == selection(0, 2) for c in cards[:min(ranked_count, 9)]))

    def test_editorial_start_and_ongoing_overlap_boundaries(self):
        cases = [("opened", "2026-11-20", "2026-11-25", "opened", "종료"),
                 ("upcoming", "2026-12-10", "2027-03-01", "upcoming", "개막 예정"),
                 ("featured", "2026-06-01", "2026-11-26", "open_now", "전시 중"),
                 ("open_now", "2026-11-26", "2026-11-26", "open_now", "전시 중")]
        for section, start, end, expected_section, status in cases:
            with self.subTest(section=section, start=start, end=end):
                vb = ArtistVB()
                ev = vb.add_show("boundary", start=start, end=end)
                tr, out = Trend(vb, "KR", D), exporter(vb)
                ex = dict(featured=[], opened=[], upcoming=[])
                if section != "open_now":
                    ex[section] = [out.event_row(ev, tr)]
                card = out.artists(tr, ex, [], D)[0]
                self.assertEqual(card["selection"]["section"], expected_section)
                self.assertEqual(card["shows"][0]["status"], status)
                self.assertEqual(card["reason_evidence"][0]["date"], start)

    def test_ongoing_order_and_identity_deduplication_are_deterministic(self):
        vb = ArtistVB()
        vb.add_show("z-later", start="2026-06-01", end="2026-12-02", artists=("b",))
        first = vb.add_show("a-first", start="2026-06-01", end="2026-12-01")
        alias = vb.add_show("b-alias", start="2026-06-01", end="2026-12-01")
        vb.participants[alias["event_id"]][0]["name_as_listed"] = "Kim Artist"
        tr, out = Trend(vb, "KR", D), exporter(vb)
        cards = out.artists(tr, dict(featured=[], opened=[], upcoming=[]), [], D)
        self.assertEqual([c["entity_id"] for c in cards], ["a", "b"])
        self.assertEqual(cards[0]["selection"]["exhibition_id"], first["event_id"])
        self.assertEqual(cards[0]["name"], "김작가")

    def test_invalid_first_name_does_not_hide_the_second_named_participant(self):
        vb = ArtistVB()
        vb.entities["a"]["canonical_name"] = "Room 1"
        vb.add_show("two-artists", start="2026-06-01", artists=("a", "b"))
        tr, out = Trend(vb, "KR", D), exporter(vb)
        cards = out.artists(tr, dict(featured=[], opened=[], upcoming=[]), [], D)
        self.assertEqual([c["entity_id"] for c in cards], ["b"])

    def test_ongoing_source_identity_and_evidence_link_are_not_replaced_by_a_namesake(self):
        vb = ArtistVB()
        vb.entities["namesake"] = dict(vb.entities["a"])
        own = vb.add_show("own", start="2026-06-01", end="2026-12-01", url=None)
        vb.event_evidence[own["event_id"]] = [dict(url="https://museum.test/verified-own")]
        vb.add_show("namesake", start="2026-06-01", end="2026-12-02", source="g2", artists=("namesake",))
        tr, out = Trend(vb, "KR", D), exporter(vb)
        cards = out.artists(tr, dict(featured=[], opened=[], upcoming=[]), [], D)
        self.assertEqual([c["entity_id"] for c in cards], ["a"])
        self.assertEqual([s["id"] for s in cards[0]["shows"]], [own["event_id"]])
        self.assertEqual(cards[0]["reason_evidence"][0]["url"], "https://museum.test/verified-own")

    def test_editorial_candidates_require_valid_dated_regional_participation(self):
        cases = [dict(start=None), dict(start="2026-13-01"), dict(start_precision="month"),
                 dict(start="2026-06-01", end=None), dict(end="2026-13-01"), dict(end="2026-11-01"),
                 dict(end_precision="month"), dict(start="2026-10-01", end="2026-11-25"),
                 dict(start="2026-11-19", end="2026-11-25"),
                 dict(start="2026-12-11", end="2027-03-01"), dict(event_type="award"),
                 dict(artists=("a", "b", "c")), dict(artists=()), dict(url=None), dict(title=None),
                 dict(edition="JP"), dict(announced_date="2026-11-27")]
        for fields in cases:
            with self.subTest(fields=fields):
                vb = ArtistVB()
                ev = vb.add_show("invalid", **fields)
                tr, out = Trend(vb, "KR", D), exporter(vb)
                row = dict(out.event_row(ev, tr), artists=["김작가"])
                ex = dict(featured=[row], opened=[row], upcoming=[row], all=dict(open_now=[row]))
                self.assertEqual(out.artists(tr, ex, [], D), [])

    def test_ongoing_names_require_artist_or_exhibitor_relations_not_title_or_roster(self):
        for role in ("curator", "organizer", "resident"):
            with self.subTest(role=role):
                vb = ArtistVB()
                ev = vb.add_show("김작가", start="2026-06-01")
                vb.participants[ev["event_id"]][0]["role"] = role
                tr, out = Trend(vb, "KR", D), exporter(vb)
                ex = dict(featured=[], opened=[], upcoming=[], all=dict(open_now=[dict(out.event_row(ev, tr), artists=["김작가"])]))
                self.assertEqual(out.artists(tr, ex, [], D), [])

    def test_editorial_candidates_reject_title_inference_even_when_stored_as_participants(self):
        for method in ("title_pattern", "name_match", None):
            with self.subTest(method=method):
                vb = ArtistVB()
                vb.entities["a"]["canonical_name"] = "Exhibitions Frida"
                ev = vb.add_show("title-fragment", start="2026-06-01", artists=("a", "b"))
                vb.participants[ev["event_id"]][0].update(extraction_method=method, confidence="high")
                tr, out = Trend(vb, "KR", D), exporter(vb)
                cards = out.artists(tr, dict(featured=[], opened=[], upcoming=[]), [], D)
                self.assertEqual([card["entity_id"] for card in cards], ["b"])

    def test_cluster_uses_the_exact_member_naming_this_artist_not_the_unrelated_lead(self):
        vb = ArtistVB()
        vb.add_show("a")
        st = story(title="다른 미술관의 관장 선임", key="unrelated")
        member = dict(st["lead"], article_id="named", title="김작가 신작 공개", canonical_url="https://press.test/named")
        st["members"].append(member)
        tr = rank(vb, [st])
        card = exporter(vb).artists(tr, dict(featured=[], opened=[], upcoming=[]), [st], D)[0]
        self.assertEqual(card["press"][0]["title"], member["title"])
        self.assertEqual(card["press"][0]["url"], member["canonical_url"])
        self.assertIn("작가의 신작을 다룬", card["why"][1])
        self.assertNotIn(member["title"], card["why"][1])
        self.assertEqual(card["reason_evidence"][1]["title"], member["title"])
        self.assertNotIn(st["lead"]["title"], card["why"][1])

    def test_page_does_not_prepend_a_second_reason_or_duplicate_the_summary(self):
        vb = ArtistVB()
        vb.add_show("a")
        out = exporter(vb)
        with ExitStack() as stack:
            for method in ("story_rows", "rookie", "week_news", "galleries", "official", "institution_watch", "world_top", "briefing",
                           "market_board", "top", "criticism", "critique", "fairs"):
                stack.enter_context(patch.object(out, method, return_value=[]))
            stack.enter_context(patch("artrend_mag.web_export.daily_trend.headlines", return_value=[]))
            stack.enter_context(patch("artrend_mag.web_export.early.Early")) .return_value.run.return_value = []
            stack.enter_context(patch("artrend_mag.web_export.keywords.hot", return_value=[]))
            stack.enter_context(patch("artrend_mag.web_export.keywords.fill", return_value=[]))
            card = out.page("KR", D)["artists"][0]
        self.assertEqual(card["summary"], [card["why"][1]])
        self.assertEqual(card["summary"][0].count("《전시 a》"), 1)

    def test_collection_counts_are_scoped_records_not_a_profile_or_total_holdings(self):
        vb = ArtistVB()
        con = sqlite3.connect(":memory:")
        self.addCleanup(con.close)
        con.executescript("""
            CREATE TABLE entities(entity_id, canonical_name, entity_type, id_namespace, birth_year, death_year, nationality_text);
            CREATE TABLE events(event_id, event_type, title, start_date, url, organizer_entity_id, source_id, city);
            CREATE TABLE event_participants(entity_id, event_id, role);
            CREATE TABLE works(artist_entity_id, holding_entity_id, first_seen_at);
            INSERT INTO entities VALUES('a', '김작가', 'person', 'test', NULL, NULL, NULL);
            INSERT INTO works VALUES('a', 'm1', '2026-11-26T14:59:59Z'), ('a', 'm2', '2026-11-25T10:00:00+09:00'),
                                    ('a', 'future', '2026-11-26T15:00:00Z'), ('a', 'unknown', NULL);
        """)
        vb.con = con
        out = exporter(vb)
        result = out.artist_record("a", "김작가", D, set())
        self.assertIsNone(result["profile"])
        self.assertEqual(result["record"], "수집 자료에서 확인한 작품 2점(소장처 2곳)")
        self.assertNotIn("미술관 소장 작품", result["record"])
        con.execute("UPDATE entities SET birth_year = 1980, nationality_text = 'Korean'")
        self.assertEqual(out.artist_record("a", "김작가", D, set())["profile"], "1980년생 · 한국")


class ShowKeyTest(unittest.TestCase):
    def test_same_show_listed_twice_collapses(self):
        a = "서서울미술관 뉴미디어 신진작가전 《탈피하지 못하는 뱀은》"
        b = "2026 서서울미술관 뉴미디어 신진작가전 《탈피하지 못하는 뱀은》"
        self.assertEqual(show_key(a, "서울시립미술관"), show_key(b, "서울시립 서서울미술관"))
        self.assertEqual(len(uniq_shows([dict(title=a), dict(title=b)])), 1)

    def test_short_generic_titles_stay_apart_by_venue(self):
        self.assertEqual(len(uniq_shows([dict(title="개인전", venue="A"), dict(title="개인전", venue="B")])), 2)


class RookieReaderTest(unittest.TestCase):
    def test_desk_notes_are_not_shown_to_readers(self):
        from artrend_mag.web_export import reader_why, rookie_points
        self.assertIsNone(reader_why("보도 요약에 선정 사유 문장 없음."))
        self.assertIsNone(reader_why("e-flux 공지 — 수상(본문은 이미지 캡션 위주라 사유 미확인)."))
        self.assertEqual(reader_why("e-flux 공지 — 수상과 신작 전시."), "수상과 신작 전시.")
        c = dict(checks=[dict(rule="R02 초기 경력", ok=True, detail="보도로 확인된 가장 이른 개인전 2023년 · 최근 기사 위주 검색이라 더 이른 이력이 있을 수 있음"),
                         dict(rule="R03 독립 확인", ok=None, detail="이름 검색을 하지 않음 — 편집자 확인 필요"),
                         dict(rule="R05 후속 지원", ok=True, detail="상에 딸린 후속 지원: 상금 2,000만원")])
        pts = rookie_points(c, None)
        self.assertEqual(pts, ["2023년부터 개인전을 열어 온 경력 초기 작가다.", "수상 뒤 이어지는 지원: 상금 2,000만원"])
        self.assertFalse(any("검색" in p or "확인 필요" in p for p in pts))

    def test_homonym_career_is_withheld(self):
        from artrend_mag.web_export import rookie_points
        c = dict(checks=[dict(rule="R02", ok=True, detail="보도로 확인된 가장 이른 개인전 2026년"),
                         dict(rule="R03", ok=None, detail="… — 동명이인 기사가 많아 같은 사람인지 편집자 확인 전에는 통과로 보지 않음")])
        self.assertEqual(rookie_points(c, None), [])


if __name__ == "__main__":
    unittest.main()
