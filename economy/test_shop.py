from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from unittest.mock import patch

from django.db import IntegrityError, connections, transaction
from django.test import TestCase, TransactionTestCase, skipUnlessDBFeature
from rest_framework.test import APIClient

from accounts.models import User
from economy.models import CoinTransaction, ShopPurchase


def buy(client, code="bubble", price=2):
    return client.post("/v1/shop/purchases", {"itemCode": code, "expectedPrice": price}, format="json")


def equip(client, code):
    return client.put("/v1/shop/equipped", {"itemCode": code}, format="json")


class ShopTests(TestCase):
    def setUp(self):
        self.member = User.objects.create_user("buyer@example.com", "Buyer", coin_balance=10, credit=30)
        self.other = User.objects.create_user("other@example.com", "Other", coin_balance=3)
        self.client = APIClient()
        self.client.force_authenticate(self.member)

    def test_account_required_and_status_checked_again_after_authentication(self):
        for member, expected in ((None, 401), (self.other, 403)):
            if member:
                member.status = User.Status.SUSPENDED
            self.client.force_authenticate(member)
            self.assertEqual(self.client.get("/v1/shop").status_code, expected)
            self.assertEqual(buy(self.client).status_code, expected)
            self.assertEqual(equip(self.client, None).status_code, expected)
        self.client.force_authenticate(self.member)
        for status in (User.Status.SUSPENDED, User.Status.DELETED):
            User.objects.filter(pk=self.member.pk).update(status=status)
            self.assertEqual(buy(self.client).status_code, 403)
            self.assertEqual(equip(self.client, None).status_code, 403)
        self.assertFalse(CoinTransaction.objects.exists())
        self.assertFalse(ShopPurchase.objects.exists())

    def test_purchase_equips_and_creates_one_scoped_debit_shown_in_wallet_history(self):
        initial = self.client.get("/v1/shop").json()["data"]
        self.assertEqual(initial["coinBalance"], 10)
        self.assertIsNone(initial["equippedCode"])
        self.assertFalse(any(item["owned"] for item in initial["items"]))
        response = buy(self.client)
        self.assertEqual(response.status_code, 201)
        data = response.json()["data"]
        self.assertEqual((data["coinBalance"], data["equippedCode"]), (8, "bubble"))
        self.assertEqual([row["code"] for row in data["items"] if row["owned"]], ["bubble"])
        self.assertEqual(buy(self.client).status_code, 200)
        self.assertEqual(self.client.get("/v1/shop").json()["data"], data)
        order = ShopPurchase.objects.get()
        self.assertEqual((order.user_id, order.item_code, order.is_equipped), (self.member.pk, "bubble", True))
        debit = CoinTransaction.objects.get()
        self.assertEqual((debit.user_id, debit.amount, debit.balance_after), (self.member.pk, -2, 8))
        self.member.refresh_from_db()
        self.assertEqual((self.member.coin_balance, self.member.credit), (8, 30))
        self.assertEqual(self.client.get("/v1/me/wallet").json(), {"data": {"coinBalance": 8}})
        entry = self.client.get("/v1/me/coin-transactions").json()["data"]["transactions"][0]
        self.assertEqual((entry["type"], entry["refType"], entry["refId"]), ("SHOP_PURCHASE", "SHOP_ORDER", str(order.pk)))

    def test_other_members_cannot_read_or_equip_purchases(self):
        buy(self.client)
        self.client.force_authenticate(self.other)
        data = self.client.get("/v1/shop").json()["data"]
        self.assertEqual(data["coinBalance"], 3)
        self.assertIsNone(data["equippedCode"])
        self.assertFalse(any(item["owned"] for item in data["items"]))
        self.assertEqual(equip(self.client, "bubble").status_code, 403)
        self.assertEqual(self.client.get("/v1/me/coin-transactions").json()["data"]["transactions"], [])
        self.assertEqual(buy(self.client, "bulb", 3).json()["data"]["coinBalance"], 0)

    def test_owned_item_retry_does_not_override_choice_or_charge_again(self):
        buy(self.client)
        self.assertEqual(buy(self.client, "bulb", 3).json()["data"]["equippedCode"], "bulb")
        self.assertEqual(buy(self.client).json()["data"]["equippedCode"], "bulb")
        self.assertEqual(equip(self.client, "bubble").json()["data"]["equippedCode"], "bubble")
        self.assertEqual(equip(self.client, "stall").status_code, 403)
        self.assertEqual(ShopPurchase.objects.get(is_equipped=True).item_code, "bubble")
        self.assertIsNone(equip(self.client, None).json()["data"]["equippedCode"])
        self.assertIsNone(buy(self.client).json()["data"]["equippedCode"])
        self.assertEqual(ShopPurchase.objects.count(), 2)
        self.assertEqual(CoinTransaction.objects.count(), 2)
        self.member.refresh_from_db()
        self.assertEqual(self.member.coin_balance, 5)

    def test_validation_price_changes_and_insufficient_funds_do_not_mutate(self):
        self.client.force_authenticate(self.other)
        for body in (
            [], {"itemCode": "bubble"}, {"itemCode": "bubble", "expectedPrice": 2, "userId": self.member.pk},
            {"itemCode": ["bubble"], "expectedPrice": 2},
            *({"itemCode": "bubble", "expectedPrice": value} for value in (True, 2.0, -2, 0, "2", None)),
        ):
            with self.subTest(body=body):
                self.assertEqual(self.client.post("/v1/shop/purchases", body, format="json").status_code, 400)
        self.assertEqual(self.client.put("/v1/shop/equipped", {}, format="json").status_code, 400)
        self.assertEqual(buy(self.client, "missing", 1).status_code, 404)
        for price, error in ((1, "PRICE_CHANGED"), (6, "INSUFFICIENT_COINS")):
            response = buy(self.client, "stall", price)
            self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, error))
        self.other.refresh_from_db()
        self.assertEqual(self.other.coin_balance, 3)
        self.assertFalse(CoinTransaction.objects.exists())
        self.assertFalse(ShopPurchase.objects.exists())

    def test_failed_ledger_write_rolls_back_ownership_equipment_and_coins(self):
        buy(self.client)
        with patch("economy.shop.CoinTransaction.objects.create", side_effect=RuntimeError("ledger failed")):
            with self.assertRaisesMessage(RuntimeError, "ledger failed"):
                buy(self.client, "bulb", 3)
        self.member.refresh_from_db()
        self.assertEqual(self.member.coin_balance, 8)
        self.assertTrue(ShopPurchase.objects.get().is_equipped)
        self.assertEqual(CoinTransaction.objects.count(), 1)

    def test_database_guards_duplicate_ownership_and_multiple_equipped_icons(self):
        buy(self.client)
        for code, equipped in (("bubble", False), ("bulb", True)):
            with self.assertRaises(IntegrityError), transaction.atomic():
                ShopPurchase.objects.create(user=self.member, item_code=code, is_equipped=equipped)


@skipUnlessDBFeature("has_select_for_update")
class ConcurrentShopTests(TransactionTestCase):
    def race(self, other_code, other_price):
        member = User.objects.create_user("buyer@example.com", "Buyer", coin_balance=3)
        barrier = Barrier(2, timeout=10)

        def submit(code, price):
            try:
                client = APIClient()
                client.force_authenticate(User.objects.get(pk=member.pk))
                barrier.wait()
                return buy(client, code, price).status_code
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(submit, "bubble", 2)
            second = executor.submit(submit, other_code, other_price)
            result = sorted([first.result(timeout=15), second.result(timeout=15)])
        member.refresh_from_db()
        self.assertEqual(ShopPurchase.objects.count(), 1)
        self.assertEqual(member.coin_balance, 3 + CoinTransaction.objects.get().amount)
        self.assertGreaterEqual(member.coin_balance, 0)
        return result

    def test_same_item_is_charged_once(self):
        self.assertEqual(self.race("bubble", 2), [200, 201])

    def test_different_items_cannot_spend_the_same_coins(self):
        self.assertEqual(self.race("bulb", 3), [201, 409])
