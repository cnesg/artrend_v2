import datetime as dt
import unittest
from unittest.mock import patch

from artrend_mag import web_export as web


class RookieSourceTest(unittest.TestCase):
    def test_sources_follow_story_ids_not_names_or_award_titles(self):
        candidate = dict(name="동명이인", edition="KR", story="story-a", award="공통 상",
                         status="관찰 후보", track="rookie", checks=[], weight={"points": 0})
        packet = dict(candidates={"a": candidate, "b": dict(candidate, story="missing")}, editions={"KR": {
            "rookie": [dict(key="story-a", title="확인된 선정 보도", url="https://example.org/a", date="2026-12-10"),
                       dict(key="story-b", title="다른 사람 보도", url="https://example.org/b", date="2026-12-11")],
            "major": []}})
        notes = {"awards": {"story-a": dict(award="공통 상", edition_region="KR", winners=[])}}
        with patch.object(web.editorial, "load_notes_upto", return_value=notes), \
             patch.object(web.editorial, "load_packets_upto", return_value=[packet]), \
             patch.object(web.editorial, "award_weight", return_value={"points": 0}):
            result = web.Exporter.__new__(web.Exporter).rookie("KR", dt.date(2026, 12, 17))
        self.assertEqual(result["people"][0]["sources"], [dict(url="https://example.org/a", date="2026-12-10", title="확인된 선정 보도")])
        self.assertEqual(result["people"][1]["sources"], [])
        self.assertEqual(result["awards"][0]["url"], "https://example.org/a")
        self.assertEqual(result["awards"][0]["date"], "2026-12-10")

    def test_missing_or_unsafe_packet_url_does_not_become_evidence(self):
        candidate = dict(name="작가", edition="KR", story="a", award="상", status="관찰 후보",
                         track="rookie", checks=[], weight={"points": 0})
        packet = dict(candidates={"a": candidate}, editions={"KR": {"rookie": [dict(key="a", url="javascript:alert(1)")]}})
        with patch.object(web.editorial, "load_notes_upto", return_value={}), \
             patch.object(web.editorial, "load_packets_upto", return_value=[packet]):
            result = web.Exporter.__new__(web.Exporter).rookie("KR", dt.date(2026, 12, 17))
        self.assertEqual(result["people"][0]["sources"], [])


if __name__ == "__main__":
    unittest.main()
