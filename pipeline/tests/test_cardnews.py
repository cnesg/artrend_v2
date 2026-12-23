import unittest

from artrend_mag import cardnews


def page():
    show = dict(title="《빛》", venue="서울시립미술관", city="Seoul", start="2026-11-01", end="2027-02-14", status="개막 9일째",
                level="뜨는 중", reasons=["이번 주 4개 매체가 다뤘다"], image="https://x/a.jpg", artists=["김작가"])
    return dict(
        date="2026-11-10",
        headlines=[dict(title="이번 주 전시 키워드: 판화", dek="전시 3곳", points=["판화가 돌아왔다."], what=[], image=None)],
        top=dict(hero=[0]),
        early=[show, dict(show, title="《다른 전시》", venue="리움", artists=["이작가"])],
        artists=[dict(name="김작가", shows=[dict(show, url="https://x/kim")], press=[], image="https://x/a.jpg"),
                 dict(name="박작가", shows=[dict(show, title="《박작가의 전시》", venue="리움", url="https://x/park")], press=[], image=None)],
        official=[dict(title="소장품 기증 발표", title_ko=None, org="국립현대미술관", date="2026-11-09", weight=2, url="u")],
        stories=[dict(title="미술관 새 관장 선임", title_ko=None, topic="기관·정책·제도", bullets=["9일 발표됐다."], lead="", outlet="a.kr",
                      n_outlets=3, short=False)],
        rookie=dict(people=[], awards=[]), fairs=[], galleries=dict(openings=[]), keywords=[dict(label="판화")],
    )


class CardnewsPlanTest(unittest.TestCase):
    def test_one_slide_per_kind_and_no_repeated_subject(self):
        slides = cardnews.plan(page(), set(), None)
        self.assertEqual(slides[0]["kind"], "cover")
        kinds = [s["kicker"].split(" · ")[0] for s in slides[1:]]
        self.assertEqual(kinds, ["먼저 가볼 곳", "작가", "기관 발표", "뉴스"])
        # the early-signal show already brought 김작가 in, so the artist slide moves on to someone else
        self.assertEqual(slides[2]["title"], "박작가")

    def test_recent_subjects_are_skipped_when_fresh_ones_exist(self):
        slides = cardnews.plan(page(), {cardnews.norm("《빛》")}, None)
        self.assertEqual(slides[1]["title"], "《다른 전시》")

    def test_todays_short_artist_is_left_to_the_video(self):
        p = page()
        p["early"] = []
        slides = cardnews.plan(p, set(), "김작가")
        self.assertNotIn("김작가", [s["title"] for s in slides])


class ArtistStoryTest(unittest.TestCase):
    def test_no_bio_or_press_uses_dated_exhibition_instead_of_hype_summary(self):
        p = page()
        p["artists"] = [dict(p["artists"][0], summary=["여러 매체가 주목하는 영상 작가"], why=["주목", "전시와 보도에 함께 떴다"])]
        slides = list(cardnews.from_artists(p, set()))
        self.assertEqual(len(slides), 1)
        self.assertEqual(len(slides[0]["body"]), 1)
        text = " ".join(slides[0]["body"])
        self.assertIn("2026년 11월 1일", text)
        self.assertIn("서울시립미술관", text)
        self.assertNotIn("영상 작가", text)
        self.assertNotIn("매체", text)
        self.assertNotIn("보도", text)
        self.assertEqual(slides[0]["sources"], ["https://x/kim"])

    def test_count_only_profile_is_not_used_as_bio_and_record_is_scoped(self):
        p = page()
        p["artists"] = [dict(name="Sarah Sze", profile="휘트니미술관 소장 10점", record="수집 자료에서 확인한 작품 10점(소장처 1곳)",
                             summary=["미술관이 인정한 작가"], press=[], shows=[], image=None)]
        slide = list(cardnews.from_artists(p, set()))[0]
        self.assertEqual(slide["kicker"], "작가 · 확인된 활동·소장 기록")
        self.assertEqual(len(slide["body"]), 1)
        self.assertIn("수집 자료에서 확인한 소장 작품은 10점", slide["body"][0])
        self.assertIn("전체 소장량", slide["body"][0])
        self.assertNotIn("인정한", slide["body"][0])
        self.assertNotIn("휘트니미술관 소장 10점", slide["body"][0])

    def test_summary_alone_cannot_supply_missing_sources_or_an_invented_bio(self):
        p = page()
        p["artists"] = [dict(name="김작가", summary=["이번 주 모든 매체가 주목하는 조각가"], profile="소장 57점")]
        self.assertEqual(list(cardnews.from_artists(p, set())), [])

    def test_exact_article_price_and_gallery_announcement_survive_without_endorsement(self):
        p = page()
        original = "Kim: a work sold for $2.4 million"
        p["artists"] = [dict(name="김작가", shows=[], press=[dict(title=original, title_ko="김작가 작품 240만 달러 낙찰", date="2026-11-09",
                                                              url="https://x/price", outlet="Gallery", source_kind="gallery")],
                             reason_evidence=[dict(kind="press", title=original, date="2026-11-09", url="https://x/price", outlet="Gallery")])]
        slide = list(cardnews.from_artists(p, set()))[0]
        self.assertIn(original, slide["body"][0])
        self.assertIn("2026년 11월 9일", slide["body"][0])
        self.assertIn("기사·공지", slide["body"][0])
        self.assertNotIn("언론이", slide["body"][0])
        self.assertNotIn("인정", slide["body"][0])

    def test_source_label_does_not_become_exhibition_location(self):
        p = page()
        a = dict(p["artists"][0])
        a["shows"] = [dict(a["shows"][0], title="Neue Nationalgalerie, Berlin", venue="Lisson Gallery", city="London",
                           venue_basis="organizer_or_source", end=None, status="종료")]
        p["artists"] = [a]
        text = " ".join(list(cardnews.from_artists(p, set()))[0]["body"])
        self.assertIn("Lisson Gallery의 안내", text)
        self.assertNotIn("Lisson Gallery에서", text)
        self.assertIn("종료일은 확인되지 않았습니다", text)
        self.assertNotIn("개인전", text)

    def test_nomination_is_not_turned_into_achievement(self):
        p = page()
        p["artists"] = [dict(name="김작가", career=[dict(year="2025", kind="수상", role="nominee", title="Art Prize shortlist",
                                                      venue="Prize Foundation", url="https://x/nominee")], record="수상 9회")]
        slide = list(cardnews.from_artists(p, set()))[0]
        self.assertIn("2025년 후보 기록", slide["body"][0])
        self.assertNotIn("수상", slide["body"][0])
        self.assertNotIn("날짜로 확인한 소식", slide["kicker"])

    def test_out_of_snapshot_articles_and_duplicate_blocks_are_left_out(self):
        p = page()
        a = dict(p["artists"][0])
        a["shows"] = a["shows"] * 2
        a["press"] = [dict(title="미래 기사", date="2026-11-11", outlet="Source", url="https://x/future")]
        a["career"] = [dict(year="2026", kind="전시", title="빛", url="https://x/another-record")]
        p["artists"] = [a]
        slide = list(cardnews.from_artists(p, set()))[0]
        self.assertEqual(len(slide["body"]), 1)
        self.assertEqual(slide["sources"], ["https://x/kim"])
        self.assertNotIn("미래 기사", " ".join(slide["body"]))

    def test_collection_work_fallback_does_not_infer_medium_or_acquisition_year(self):
        p = page()
        p["artists"] = [dict(name="김작가", works=[dict(title="Untitled: Sculpture", date="1999", holder="Museum", url="https://x/work",
                                                     first_seen_at="2026-11-10T14:59:59Z")])]
        slide = list(cardnews.from_artists(p, set()))[0]
        self.assertIn("공개 컬렉션의 작품 기록", slide["body"][0])
        self.assertIn("Untitled: Sculpture", slide["body"][0])
        self.assertNotIn("조각가", slide["body"][0])
        self.assertNotIn("1999년에 소장", slide["body"][0])
        self.assertIn("2026년 11월 10일에 처음 수집", slide["body"][0])
        self.assertIn("미술관의 취득일과는 다릅니다", slide["body"][0])

    def test_work_fallback_uses_snapshot_availability_not_current_db_presence(self):
        p = page()
        p["artists"] = [dict(name="김작가", works=[dict(title="After cutoff", holder="Museum", url="https://x/later", first_seen_at="2026-11-10T15:00:00Z"),
                                                     dict(title="No collection date", holder="Museum", url="https://x/missing")])]
        self.assertEqual(list(cardnews.from_artists(p, set())), [])


class SeriesTest(unittest.TestCase):
    def test_weekday_series(self):
        import datetime as dt
        self.assertEqual(cardnews.series_of(dt.date(2026, 11, 9))["key"], "rookie")   # Monday
        self.assertEqual(cardnews.series_of(dt.date(2026, 11, 13))["key"], "weekend")  # Friday

    def test_series_leads_and_set_stays_mixed(self):
        import datetime as dt
        slides = cardnews.plan(page(), set(), None, cardnews.series_of(dt.date(2026, 11, 13)))
        self.assertEqual(slides[0]["kicker"], "금요일 · 주말 전시")
        kinds = [s["kicker"].split(" · ")[0] for s in slides[1:]]
        self.assertEqual(kinds[:2], ["먼저 가볼 곳", "먼저 가볼 곳"])
        self.assertIn("기관 발표", kinds)

    def test_thin_series_falls_back_to_mixed_set(self):
        import datetime as dt
        slides = cardnews.plan(page(), set(), None, cardnews.series_of(dt.date(2026, 11, 9)))  # no rookies in the fixture
        self.assertNotEqual(slides[0]["kicker"], "월요일 · 신진")


if __name__ == "__main__":
    unittest.main()
