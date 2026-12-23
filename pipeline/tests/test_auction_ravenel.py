import datetime as dt
import unittest

from artrend_mag.auctions import ravenel as R

HIS = ("<script>var transactionList = [{'auction':null,'auctionName':'\\u7F85\\u8299\\u5967\\u53F0\\u53172026\\u6625"
       "\\u5B63\\u62CD\\u8CE3\\u6703','auctionUidStr':'1fe352e3-5947-49a7-855c-3d76990834e1','themeName':'\\u73FE\\u4EE3"
       "\\u8207\\u7576\\u4EE3\\u85DD\\u8853','transactionUrl':'/file/transaction/b9592c07/zh-TW/20260524tw','uid':{}},"
       "{'auction':null,'auctionName':'x','auctionUidStr':'b2001d7e','themeName':'','transactionUrl':"
       "'/file/transaction/6e08/zh-TW/20160529tw'}]; var dwrs = 1;</script>")


def cv(t, **kw):
    return [{"displayName": k, "value": v} for k, v in kw.items()]


SOLD = {"uidStr": "44d7", "sn": "001", "name": "年金機構", "material": "鉛筆 紙本", "artistList": [{"name": "山崎龍一"}],
        "estimateCurrencyValue": cv(0, TWD="50000-100000", HKD="12000-25000"),
        "finalCurrencyValue": cv(0, TWD="72000", HKD="17866")}
PASSED = {"uidStr": "dfd5", "sn": "002", "name": "無題", "material": "色鉛筆 紙本", "artistList": [{"name": "韓忠錫"}],
          "estimateCurrencyValue": cv(0, TWD="30000-60000", HKD="7000-15000"),
          "finalCurrencyValue": cv(0, TWD="0", HKD="0")}
KW = dict(sale_id="s", sale_name="n", sale_date="2026-05-24", location="Taipei", currency="TWD", sold_n=1, offered_n=2)


class RavenelTest(unittest.TestCase):
    def test_sales_and_dates(self):
        sales = R.parse_sales(HIS)
        self.assertEqual(sales[0], ("1fe352e3-5947-49a7-855c-3d76990834e1", "羅芙奧台北2026春季拍賣會", "現代與當代藝術",
                                    dt.date(2026, 5, 24)))
        self.assertEqual(sales[1][3], dt.date(2016, 5, 29))

    def test_sold_lot_is_premium_in_sale_currency(self):
        r = R.parse_lot(SOLD, **KW)
        self.assertEqual((r["price"], r["price_basis"], r["status"], r["currency"]), (72000.0, "premium", "sold", "TWD"))
        self.assertEqual((r["est_low"], r["est_high"]), (50000.0, 100000.0))
        self.assertEqual((r["lot_number"], r["artist"], r["medium"]), ("001", "山崎龍一", "鉛筆 紙本"))

    def test_hkd_sale_reads_hkd_columns(self):
        r = R.parse_lot(SOLD, **dict(KW, currency="HKD"))
        self.assertEqual((r["price"], r["est_low"], r["est_high"]), (17866.0, 12000.0, 25000.0))

    def test_zero_final_price_is_unsold(self):
        r = R.parse_lot(PASSED, **KW)
        self.assertEqual((r["price"], r["status"]), (None, "unsold"))


if __name__ == "__main__":
    unittest.main()
