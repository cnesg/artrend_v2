import copy
import json
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from artrend_mag import cardnews, shorts, social_caption
from artrend_mag.social_caption import build_caption, build_hashtags, entity_hashtags


def tags(caption):
    return re.findall(r"#([^\s#]+)", caption)


class SocialCaptionTest(unittest.TestCase):
    def test_unicode_names_punctuation_and_casefold_deduplication(self):
        meta = dict(caption="東京国立博物館 · 백남준 · Édouard Manet · 서울시립미술관",
                    hashtags=["#東京 国立博物館", "백 남 준", "Édouard Manet", "éDOUARD-MANET", "서울시립미술관"])
        self.assertEqual(tags(build_caption(meta)), ["東京国立博物館", "백남준", "ÉdouardManet", "서울시립미술관"])
        self.assertEqual(entity_hashtags(["São Paulo", "草間彌生", "국립현대미술관(덕수궁관)"]),
                         ["SãoPaulo", "草間彌生", "국립현대미술관덕수궁관"])
        self.assertEqual(entity_hashtags(["#東京 国立博物館!!!", "Will Cotton"]), ["東京国立博物館", "WillCotton"])

    def test_institution_mention_excludes_prose_prefix_but_keeps_explicit_locality(self):
        result = build_caption(dict(caption="어제 찾은 국립현대미술관의 전시. 도쿄 국립 박물관 소식도 전한다."))
        self.assertEqual(tags(result), ["국립현대미술관", "도쿄국립박물관"])
        self.assertNotIn("#찾은국립현대미술관", result)

    def test_quoted_article_headline_is_not_a_tag(self):
        result = build_caption(dict(format="artist", subject="김작가", caption="김작가\n제목은 「The Future of Museums Looks Different Now」입니다."))
        self.assertEqual(tags(result), ["김작가"])

    def test_generic_attribution_is_preserved_without_mining_any_of_its_entities(self):
        attribution = "정보: 각 미술관·갤러리 공식 페이지, 공개 컬렉션 기록, 언론 보도"
        meta = dict(caption="구겐하임 미술관의 소식\n\n" + attribution,
                    beats=[dict(layout="list", title="구겐하임 미술관의 소식", credit="이미지: 각 기관 공식 페이지 · 언론 보도")])
        result = build_caption(meta)
        self.assertEqual(tags(result), ["구겐하임미술관"])
        self.assertIn(attribution, result)
        self.assertIn("이미지: 각 기관 공식 페이지 · 언론 보도", result)
        self.assertEqual(build_hashtags(dict(caption=attribution)), [])

    def test_generic_gallery_particles_and_institution_descriptors_are_not_names(self):
        meta = dict(caption="갤러리가 지금 거는 전시",
                    slides=[dict(kind="cover", title="갤러리가 지금 거는 전시", body=["공공 아트센터가 신진 작가를 고른다."]),
                            dict(kind="item", title="국립현대미술관 소식", body=["갤러리위 공식 전시 안내"])])
        result = build_caption(meta)
        self.assertIn("#국립현대미술관", result)
        self.assertIn("#갤러리위", result)
        for generic in ("갤러리가", "공공아트센터", "공공아트센터가", "각미술관"):
            self.assertNotIn(generic, tags(result))
        self.assertEqual(entity_hashtags(["갤러리가", "공공 아트센터", "각 미술관", "해당 박물관", "갤러리위"]), ["갤러리위"])

    def test_polluted_ui_title_is_rejected_without_guessing_a_corrected_artist(self):
        meta = dict(caption="오늘의 전시\n01 《Exhibitions Frida》",
                    slides=[dict(kind="item", title="《Exhibitions Frida》", body=["Tate · 런던 · 6월 25일–1월 3일"],
                                 keys=["Exhibitions Frida", "Frida"], foot="이미지·정보: Tate 공식 페이지")])
        result = build_caption(meta)
        self.assertEqual(tags(result), ["Tate"])
        self.assertIn("《Exhibitions Frida》", result)
        self.assertEqual(entity_hashtags(["Exhibitions Frida", "ExhibitionsFrida", "Events Frida"]), [])

    def test_artist_cover_template_recovers_only_the_explicit_named_subject(self):
        title = "Georg Baselitz, 전시와 최근 소식에 함께 등장"
        meta = dict(caption="[ARTREND 유럽판 2026.12.22] " + title,
                    slides=[dict(kind="cover", kicker="인사이트", title=title,
                                 body=["함께 오른 이름: Alex Katz", "공공 아트센터가 고르는 신진 상"]),
                            dict(kind="item", title="《Exhibitions Frida》", body=["Tate · 런던"])])
        result = build_caption(meta)
        self.assertEqual(tags(result), ["GeorgBaselitz"])
        self.assertIn(title, result)
        self.assertNotIn("#AlexKatz", result)
        self.assertNotIn("#Frida", result)

    def test_specific_tags_take_the_five_slots_without_generic_brand_tags(self):
        values = ["ARTREND", "미술", "전시", "전시추천", "서울시립미술관", "東京国立博物館", "Roy Lichtenstein",
                  "Albertina", "Neue Nationalgalerie", "Tate Modern", "#albertina"]
        meta = dict(caption="오늘 고른 기관과 작가\n\n#ARTREND #미술 #한국미술", hashtags=values)
        result = build_caption(meta)
        self.assertEqual(tags(result), ["서울시립미술관", "東京国立博物館", "RoyLichtenstein", "Albertina", "NeueNationalgalerie"])
        self.assertNotIn("#한국미술", result)
        self.assertEqual(len(set(t.casefold() for t in tags(result))), 5)

    def test_sentences_rotation_subjects_and_opaque_identifiers_are_not_entities(self):
        meta = dict(format="news", subject="news:미술관이새로문을연다|외국소식", caption="구겐하임 미술관, 뉴욕 직원 감축",
                    hashtags=["news:미술관이새로문을연다|외국소식", "evt_abcd1234567890", "ent_12345", "2026",
                              "작가가 이번 주 전시를 열었다.", "New Museum Opens A New Building.", "제목이 너무 길어…"])
        result = build_caption(meta)
        self.assertEqual(tags(result), ["구겐하임미술관"])
        self.assertNotIn("직원감축", " ".join(tags(result)))

    def test_existing_cards_use_rendered_subjects_not_old_keywords_or_history_keys(self):
        meta = dict(edition="KR", date="2026-12-22", caption="오늘의 미술\n\n01 백남준\n\n#윤범모광주비엔날레 #추상 #ARTREND #미술 #전시",
                    slides=[dict(kind="cover", title="이번 주 전시 키워드: 사진", body=["《눈을 감으면》 — 서울시립미술관"],
                                 keys=["과거의 전혀 다른 작가"]),
                            dict(kind="item", kicker="작가 · 날짜로 확인한 소식", title="백남준", body=["백남준아트센터의 전시 안내"],
                                 keys=["백남준", "가공된활동제목식별자"]),
                            dict(kind="item", kicker="기관 발표", title="공모 안내", body=["Doosan Yonkang Foundation 공식 발표"],
                                 foot="출처: Doosan Yonkang Foundation 공식 소식"),
                            dict(kind="end", title="오늘의 미술 트렌드", chips=["무관한기관"], keys=[])])
        result = build_caption(meta)
        self.assertIn("#백남준", result)
        self.assertIn("#서울시립미술관", result)
        self.assertIn("#DoosanYonkangFoundation", result)
        self.assertIn("출처: Doosan Yonkang Foundation 공식 소식", result)
        for unrelated in ("윤범모", "가공된활동", "과거의", "무관한기관", "#추상"):
            self.assertNotIn(unrelated, result)
        self.assertLessEqual(len(tags(result)), 5)

    def test_exact_source_records_can_recover_original_foreign_names_without_feed_contamination(self):
        selected = "https://news.example/selected"
        meta = dict(edition="JP", date="2026-12-22", format="news", subject="news:번역된제목",
                    caption="오늘의 뉴스\n· 번역된 원문 소식\n\n정보: 언론 보도\n\n#일본미술 #ARTREND", sources=[selected])
        page = dict(edition="JP", date="2026-12-22", keywords=[dict(label="무관한키워드")],
                    news_week=[dict(url="https://news.example/other", title="Unrelated Museum opens",
                                    org="Unrelated Museum", sources=[dict(url=selected, title="特別展「大狩野派」が東京国立博物館で開催")])],
                    artists=[dict(name="Xu Ning", press=[dict(url=selected)]),
                             dict(name="Nick Cave", press=[dict(url="https://news.example/other")])])
        with tempfile.TemporaryDirectory() as temp:
            feed = Path(temp) / meta["date"]
            feed.mkdir()
            (feed / "JP.json").write_text(json.dumps(page, ensure_ascii=False), encoding="utf-8")
            with mock.patch.object(social_caption, "FEED", Path(temp)):
                result = build_caption(meta)
        self.assertIn("#大狩野派", result)
        self.assertIn("#東京国立博物館", result)
        for unrelated in ("UnrelatedMuseum", "XuNing", "NickCave", "무관한키워드"):
            self.assertNotIn(unrelated, result)

    def test_linked_artist_must_also_be_named_in_rendered_content(self):
        selected = "https://news.example/roy"
        meta = dict(format="news", caption="Roy Lichtenstein 벽화와 Annette 소식", sources=[selected])
        page = dict(artists=[dict(name="Roy Lichtenstein", press=[dict(url=selected)]),
                             dict(name="Nick Cave", press=[dict(url=selected)]),
                             dict(name="Ann", press=[dict(url=selected)]),
                             dict(name="Lichtenstein Foundation", press=[dict(url="https://news.example/elsewhere")])])
        self.assertEqual(build_hashtags(meta, page=page), ["RoyLichtenstein"])

    def test_missing_local_feed_still_uses_existing_reel_caption_and_script(self):
        meta = dict(edition="EUROPE", date="2026-12-22", format="news", kind="roundup", subject="news:비엔나의Albertina는",
                    title="이번 주 미술 뉴스 3", caption="이번 주 미술 뉴스 3\n· 비엔나의 Albertina는 전시회를 연다\n\n#ARTREND #유럽미술",
                    script=["유럽 미술계 소식", "비엔나의 Albertina는 전시회를 연다", "아트렌드"],
                    sources=["https://news.example/albertina"])
        with tempfile.TemporaryDirectory() as temp, mock.patch.object(social_caption, "FEED", Path(temp)):
            result = build_caption(meta)
        self.assertEqual(tags(result), ["Albertina"])
        self.assertIn("비엔나의 Albertina는 전시회를 연다", result)
        self.assertNotIn("#news", result)

    def test_long_caption_reserves_attribution_and_is_non_mutating_and_idempotent(self):
        meta = dict(caption="백남준 전시 소개 " * 400 + "\n\n정보: 전시 안내 · 공개 소장 자료\nhttps://source.example/artwork#details\n\n#ARTREND #미술",
                    image_credit="東京国立博物館 © Jane Doe", hashtags=["백남준", "東京国立博物館"])
        original = copy.deepcopy(meta)
        result = build_caption(meta)
        self.assertLessEqual(len(result), 2200)
        self.assertIn("정보: 전시 안내 · 공개 소장 자료", result)
        self.assertIn("https://source.example/artwork#details", result)
        self.assertIn("이미지: 東京国立博物館 © Jane Doe", result)
        self.assertTrue(result.endswith("#백남준 #東京国立博物館"))
        self.assertIn("…", result)
        self.assertEqual(meta, original)
        self.assertEqual(build_caption(dict(meta, caption=result)), result)

    def test_rendered_image_credit_is_retained_and_oversized_attribution_fails_closed(self):
        meta = dict(caption="전시 소식", slides=[dict(kind="item", title="《빛》", foot="이미지·정보: 서울시립미술관 공식 페이지")])
        result = build_caption(meta)
        self.assertIn("이미지·정보: 서울시립미술관 공식 페이지", result)
        with self.assertRaisesRegex(ValueError, "attribution exceeds"):
            build_caption(dict(caption="소개", image_credit="기관 " * 800, hashtags=["백남준"]))

    def test_source_url_fragments_keep_attribution_without_exceeding_tag_budget(self):
        meta = dict(caption="오늘의 전시\n출처: https://source.example/work#details",
                    hashtags=["백남준", "東京国立博物館", "Roy Lichtenstein", "Albertina", "Neue Nationalgalerie"])
        result = build_caption(meta)
        self.assertIn("https://source.example/work#details", result)
        self.assertEqual(len(tags(result)), 5)
        self.assertTrue(result.endswith("#백남준 #東京国立博物館 #RoyLichtenstein #Albertina"))


class GeneratorHashtagTest(unittest.TestCase):
    def test_roundup_metadata_uses_selected_exhibitions_not_unrelated_feed_artists(self):
        shows = [dict(id=f"evt_{i}", title=f"전시{i}", venue=f"미술관{i}", city="Seoul", start="2026-12-20", end="2027-02-01",
                      level="뜨는 중", reasons=["이번 주 보도"], image="https://images.example/show.jpg", url=f"https://shows.example/{i}")
                 for i in range(4)]
        page = dict(date="2026-12-22", edition="KR", early=shows, artists=[dict(name="무관한작가")])
        with mock.patch.object(shorts, "title_ko", return_value=None):
            script = shorts.fmt_roundup(page, "early")
        self.assertEqual(script["hashtags"], ["미술관0", "전시0", "미술관1", "전시1", "미술관2"])
        self.assertNotIn("전시3", script["hashtags"])
        self.assertNotIn("무관한작가", script["hashtags"])
        caption = shorts.caption_for(script, "KR")
        self.assertIn("#미술관0", caption)
        self.assertIn("정보:", caption)
        self.assertLessEqual(len(tags(caption)), 5)

    def test_card_builders_preserve_foreign_selected_entities_as_plain_values(self):
        page = dict(official=[dict(title="New exhibition announced", org="東京国立博物館", date="2026-12-22")],
                    galleries=dict(openings=[dict(title="Édouard Manet", venue="Musée d’Orsay", city="Paris", artists=["Édouard Manet"],
                                                   start="2026-12-22", end="2027-03-01")]),
                    artists=[dict(name="Unrelated Artist")])
        official = list(cardnews.from_official(page))[0]
        gallery = list(cardnews.from_galleries(page))[0]
        self.assertEqual(official["hashtags"], ["東京国立博物館"])
        self.assertEqual(gallery["hashtags"], ["MuséedOrsay", "ÉdouardManet", "Paris"])
        self.assertTrue(all(not tag.startswith("#") for tag in official["hashtags"] + gallery["hashtags"]))
        self.assertNotIn("UnrelatedArtist", gallery["hashtags"])


if __name__ == "__main__":
    unittest.main()
