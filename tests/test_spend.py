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


class Renewal(unittest.TestCase):
    def test_a_bank_approved_again_keeps_one_copy(self):
        acct = lambda uid, last4, **k: dict({"uid": uid, "name": "Current", "last4": last4}, **k)
        old = {"accounts": {"old1": {"balance": 5}}, "transactions": [{"id": "old1|A", "acct": "old1"}, {"id": "else|A", "acct": "else"}]}
        sessions = {"s1": {"id": "s1", "bank": "Lloyds", "accounts": [acct("old1", "1111", hash="h"), acct("gone", "2222", hash="g")]},
                    "s0": {"id": "s0", "bank": "Other", "accounts": [acct("else", "1111", hash="h")]}}
        new = sessions["s2"] = {"id": "s2", "bank": "Lloyds", "accounts": [acct("new1", "1111", hash="h")]}
        spend.renew(old, sessions, new)
        self.assertEqual([t["id"] for t in old["transactions"]], ["new1|A", "else|A"])
        self.assertEqual(old["accounts"], {"new1": {"balance": 5}})
        self.assertEqual([a["uid"] for a in sessions["s1"]["accounts"]], ["gone"], "an account not approved again keeps its history")
        self.assertIn("s0", sessions)

    def test_accounts_saved_before_the_hash_was_kept(self):
        sessions = {"s1": {"id": "s1", "bank": "L", "accounts": [{"uid": "a", "name": "Current", "last4": "1111"}]}}
        new = sessions["s2"] = {"id": "s2", "bank": "L", "accounts": [{"uid": "b", "hash": "h", "name": "Current", "last4": "1111"}]}
        spend.renew({}, sessions, new)
        self.assertEqual(list(sessions), ["s2"])


if __name__ == "__main__":
    unittest.main()
