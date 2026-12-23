import unittest

from artrend_mag import ko_polish as K


class FunctionWordLanguageTest(unittest.TestCase):
    def test_short_english_headline_is_english(self):
        from artrend_mag import translation as T
        self.assertTrue(T._english_by_function_words("Huguette Caland: A Life in a Few Lines", ["Huguette", "Caland", "A", "Life", "in", "a", "Few", "Lines"]))
        self.assertFalse(T._english_by_function_words("Britto arts trust bei asia now in paris", "Britto arts trust bei asia now in paris".split()))
        self.assertFalse(T._english_by_function_words("Koen van den Broek", ["Koen", "van", "den", "Broek"]))
        self.assertFalse(T._english_by_function_words("La mostra di Roma e il museo", "La mostra di Roma e il museo".split()))


class MoneyParticleTest(unittest.TestCase):
    def test_sells_for_and_particle(self):
        self.assertEqual(K.post_edit("칸딘스키 회화는 새로운 경매 기록에 8,580만 달러을 위해 판매되었다", "Kandinsky Painting Sells for $85.8M"),
                         "칸딘스키 회화는 새로운 경매 기록에 8,580만 달러에 팔렸다")
        self.assertEqual(K.post_edit("그림은 1,510만 달러을 기록했다.", "x"), "그림은 1,510만 달러를 기록했다.")
        self.assertEqual(K.post_edit("16th 세기 원고", "16th-century"), "16세기 원고")
        self.assertEqual(K.post_edit("제조원가 상승", "x"), "제조원가 상승")


class PostEditTest(unittest.TestCase):
    def test_house_possessive_money_and_particle(self):
        got = K.reader_ko("Sotheby’s Opens November’s Marquee Auction Week With a $378.7 Million Sale and a Record-Setting Kusama",
                          "Sotheby 's는 11 월의 Marquee Auction Week를 $ 378.7 백만 판매와 기록적인 Kusama로 엽니 다.", "en")
        self.assertEqual(got, "소더비는 11월의 메이저 경매 주간을 3억 7,870만 달러 판매와 기록적인 쿠사마로 연다.")

    def test_date_order_and_evening_sale(self):
        got = K.reader_ko("Record $85.8 Million Kandinsky Leads Christie’s November 2026 New York Evening Sale",
                          "기록적인 $ 85.8 백만 Kandinsky는 Christie의 11월 2026 뉴욕 저녁 판매를 이끌고 있습니다", "en")
        self.assertEqual(got, "기록적인 8,580만 달러 칸딘스키는 크리스티의 2026년 11월 뉴욕 이브닝 경매를 이끌고 있다")

    def test_amounts(self):
        self.assertEqual(K.ko_amount(4.9e6), "490만")
        self.assertEqual(K.ko_amount(1.8e8), "1억 8,000만")
        self.assertEqual(K.ko_amount(25000), "2만 5,000")
        self.assertEqual(K.reader_ko("Un Van Gogh da 180 milioni di dollari", "180 milioni di dollari의 반 고흐", "it"),
                         "1억 8,000만 달러의 반 고흐")

    def test_unknown_letter_restored_from_original(self):
        self.assertEqual(K.reader_ko("Mladen Miljanović awarded Balkan Contemporary Art Prize 2026",
                                     "Mladen Miljanovi ⁇ 는 발칸 현대 미술상 2026을 수상했습니다.", "en"),
                         "Mladen Miljanović는 발칸 현대 미술상 2026을 수상했다.")

    def test_invented_name_and_broken_bracket_fall_back(self):
        self.assertIsNone(K.reader_ko("Pedro González-Trevijano. Reflexión sobre diez magnicidios históricos",
                                      "페드로 Migulez-Trevijano. 열 역사적 거대함에 반영", "es"))
        self.assertIsNone(K.reader_ko("「最優秀ギャラリーグループ展賞」は「Horror」【ARTnews Awards 2026】",
                                      "\"ART 갤러리 그룹 전시 상\"은 \"Ho】or\"【ARTnews Awards 2026】", "ja"))

    def test_headline_in_title_case_is_translated_but_bylines_are_not(self):
        self.assertEqual(K.reader_ko("Hockney and His Beverly Hills Patron", "호크니와 그의 비벌리 힐스 후원자", "en"),
                         "호크니와 그의 비벌리 힐스 후원자")
        self.assertIsNone(K.reader_ko("Nina Wakeford by Ksenia M. Soboleva", "니나 웨이크포드, Ksenia M. Soboleva", "en"))

    def test_spacing_and_endings(self):
        self.assertEqual(K.polish("당신은 인간 외계인이 아닙니다"), "당신은 인간 외계인이 아니다")
        self.assertEqual(K.polish("'우리는 여전히 여기에있다'"), "'우리는 여전히 여기에 있다'")
        self.assertEqual(K.polish("토리노에서 전시 된 걸작"), "토리노에서 전시된 걸작")

    def test_english_prep(self):
        self.assertEqual(K.prepare_en("Kandinsky Leads Christie’s Evening Sale; Could Net $1.3M"),
                         "Kandinsky Leads Christie’s evening auction; could sell for $1.3 million")


if __name__ == "__main__":
    unittest.main()
