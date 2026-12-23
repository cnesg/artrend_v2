import unittest

from artrend_mag import daily_trend as D


class SameStoryTest(unittest.TestCase):
    def test_retold_sale_counts_every_outlet_but_not_the_neighbour(self):
        st = dict(lead=dict(title="Van Gogh’s record-breaking ‘Blossoming Chestnut Trees’: the $190m sale", canonical_url="a"),
                  members=[dict(title=t, canonical_url=str(i)) for i, t in enumerate([
                      "A Record-Shattering Van Gogh Led Sotheby’s Most Valuable Evening Ever",
                      "Gemälde von Vincent van Gogh erzielt Rekord",
                      "Kandinsky sells for $85.8m"])])
        got = [m["title"] for m in D.same_story(st)]
        self.assertEqual(len(got), 3)
        self.assertNotIn("Kandinsky sells for $85.8m", got)


if __name__ == "__main__":
    unittest.main()
