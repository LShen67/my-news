"""Run: python -m unittest discover tests"""
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "scripts"))
import spend  # noqa: E402


class Rows(unittest.TestCase):
    def pay(self, ref=None, amount="2.80", day="2026-12-22"):
        return dict({"transaction_amount": {"amount": amount, "currency": "GBP"}, "credit_debit_indicator": "DBIT", "creditor": {"name": "TfL"}, "booking_date": day},
                    **({"entry_reference": ref} if ref else {}))

    def ids(self, *a, uid="acct1"):
        return [r["id"] for r in spend.tx_rows(a, uid)]

    def test_two_equal_fares_are_two_payments(self):
        first = self.ids(self.pay(), self.pay(), self.pay(amount="1.75"))
        self.assertEqual(len(set(first)), 3)
        self.assertEqual(first, self.ids(self.pay(), self.pay(), self.pay(amount="1.75")), "the next fetch finds the same ones")

    def test_references(self):
        self.assertEqual(len(set(self.ids(self.pay("A"), self.pay("A"), self.pay("B")))), 2)
        self.assertNotEqual(self.ids(self.pay("1")), self.ids(self.pay("1"), uid="acct2"), "two banks can use the same number")


if __name__ == "__main__":
    unittest.main()
