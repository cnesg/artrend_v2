import unittest

from artrend_mag import news_digest as N


def art(i, title, day, pub, lang="en"):
    return dict(article_id=str(i), title=title, published_at=f"2026-11-{day:02d}", publisher=pub, lang=lang)


class EntityMergeTest(unittest.TestCase):
    def outlets(self, rows):
        return sorted(sorted({a["publisher"] for a in st}) for st in N.cluster(rows))

    def test_same_sale_told_in_other_words_and_languages(self):
        rows = [art(1, "Kandinsky Painting Sells for $85.8M at Christie’s, a New Auction Record", 18, "Artnet"),
                art(2, "Record-breaking $85.8 million Kandinsky leads Christie's evening sale", 18, "Artsy"),
                art(3, "Il nuovo record d’asta di Kandinsky da Christie’s: $85.8 milioni", 18, "Artribune", "it"),
                art(4, "Kandinsky retrospective opens in Basel", 18, "Monopol")]
        self.assertIn(["Artnet", "Artribune", "Artsy"], self.outlets(rows))
        self.assertIn(["Monopol"], self.outlets(rows))

    def test_one_shared_name_needs_the_same_day(self):
        rows = [art(1, "Hilma af Klint Sale Questioned, Politely", 17, "Artnet"),
                art(2, "Rare Hilma af Klint Work Heads to Auction", 17, "Hyperallergic"),
                art(3, "What Does Frida Kahlo Mean Today?", 14, "Hyperallergic"),
                art(4, "Why Did Christie’s Pull a Frida Kahlo Painting From Auction?", 18, "Artnet")]
        got = self.outlets(rows)
        self.assertIn(["Artnet", "Hyperallergic"], got)
        self.assertIn(["Hyperallergic"], got)
        self.assertIn(["Artnet"], got)

    def test_possessive_ends_a_name(self):
        self.assertIn("frida kahlo", N.anchors("Just Hours Before Auction, Christie’s Withdraws Frida Kahlo Painting"))
        self.assertNotIn("christie", N.anchors("Christie’s Withdraws Frida Kahlo Painting"))  # houses are not anchors

    def test_two_sales_in_one_auction_week_stay_apart(self):
        rows = [art(1, "Restitution Claim on $180M Van Gogh Shakes Up Sotheby's Marquee Week", 16, "Hyperallergic"),
                art(2, "Sotheby’s Opens November’s Marquee Auction Week With a $378.7 Million Sale and a Record Kusama", 17, "Observer"),
                art(3, "At $378.7M Sotheby’s Sale, Records Fall for Yayoi Kusama, Jonas Wood", 17, "Artnet")]
        self.assertEqual(self.outlets(rows), [["Artnet", "Observer"], ["Hyperallergic"]])


if __name__ == "__main__":
    unittest.main()


class StageOnlyTest(unittest.TestCase):
    def test_stage_news_is_not_art_news(self):
        self.assertTrue(N.stage_only("시흥시 첫 전문예술 공연장 '시흥아트센터' 개관식"))
        self.assertTrue(N.stage_only("Royal Opera House announces new season"))

    def test_stage_venue_showing_art_stays(self):
        self.assertFalse(N.stage_only("공연장 로비에서 여는 사진전"))
        self.assertFalse(N.stage_only("Opera house commissions a mural by Julie Mehretu, artist"))
        self.assertFalse(N.stage_only("기안84, 3년 만에 개인전 연다"))
