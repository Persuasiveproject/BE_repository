"""Account-only profile icons. Earned credit badges and anonymous posts are unaffected."""
from django.db import transaction
from rest_framework.parsers import JSONParser
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.models import User
from debates.api_contract import ContractError, ContractResponseMixin, IsActiveMember, require_active_member

from .models import CoinTransaction, ShopPurchase


# Codes also identify the built-in client artwork. Never recycle a purchased code.
CATALOG = {
    "bubble": ("수다쟁이", 2),
    "bulb": ("반짝이는 생각", 3),
    "stall": ("우리 동네 가게", 6),
}


def shop_state(user_id):
    # One SQL snapshot for both balance and ownership, even during another purchase.
    rows = list(User.objects.filter(pk=user_id, status=User.Status.ACTIVE).values_list(
        "coin_balance", "shop_purchases__item_code", "shop_purchases__is_equipped",
    ))
    if not rows:
        raise ContractError(403, "ACCOUNT_UNAVAILABLE", "사용할 수 없는 계정이에요.")
    owned = {code for _, code, _ in rows if code}
    return {"data": {
        "coinBalance": rows[0][0],
        "equippedCode": next((code for _, code, equipped in rows if equipped), None),
        "items": [
            {"code": code, "name": name, "price": price, "owned": code in owned}
            for code, (name, price) in CATALOG.items()
        ],
    }}


def parse_item(data, *, purchase):
    required = {"itemCode", "expectedPrice"} if purchase else {"itemCode"}
    if not isinstance(data, dict) or set(data) != required:
        raise ContractError(400, "VALIDATION_ERROR", "요청 항목을 확인해 주세요.")
    code = data["itemCode"]
    if not purchase and code is None:
        return None  # Explicit null resets the profile icon.
    if not isinstance(code, str) or not code or len(code) > 32:
        raise ContractError(400, "VALIDATION_ERROR", "상품 코드를 확인해 주세요.")
    if code not in CATALOG:
        raise ContractError(404, "SHOP_ITEM_NOT_FOUND", "상품을 찾을 수 없어요.")
    if purchase and (type(data["expectedPrice"]) is not int or data["expectedPrice"] <= 0):
        raise ContractError(400, "VALIDATION_ERROR", "상품 가격을 확인해 주세요.")
    return code


def lock_member(user_id):
    # Same row as debate publishing, weekly refill, rewards and account withdrawal.
    account = User.objects.select_for_update().filter(pk=user_id).first()
    if account is None:
        raise ContractError(403, "ACCOUNT_UNAVAILABLE", "사용할 수 없는 계정이에요.")
    require_active_member(account)
    return account


@transaction.atomic
def purchase_icon(user_id, code, expected_price):
    account = lock_member(user_id)
    purchases = ShopPurchase.objects.filter(user=account)
    # Idempotent by (user, item). A retry must not undo a later equipment change.
    if purchases.filter(item_code=code).exists():
        return shop_state(user_id), 200
    price = CATALOG[code][1]
    if expected_price != price:
        raise ContractError(409, "PRICE_CHANGED", "가격이 변경됐어요. 상품을 다시 확인해 주세요.")
    if account.coin_balance < price:
        raise ContractError(409, "INSUFFICIENT_COINS", "코인이 부족해요.")
    purchases.filter(is_equipped=True).update(is_equipped=False)
    order = ShopPurchase.objects.create(user=account, item_code=code, is_equipped=True)
    account.coin_balance -= price
    account.save(update_fields=["coin_balance"])
    CoinTransaction.objects.create(
        user=account, type=CoinTransaction.Type.SHOP_PURCHASE, amount=-price,
        balance_after=account.coin_balance, ref_type=CoinTransaction.RefType.SHOP_ORDER, ref_id=order.pk,
    )
    return shop_state(user_id), 201


@transaction.atomic
def equip_icon(user_id, code):
    account = lock_member(user_id)
    purchases = ShopPurchase.objects.filter(user=account)
    if code is not None and not purchases.filter(item_code=code).exists():
        raise ContractError(403, "ITEM_NOT_OWNED", "구매한 아이콘만 적용할 수 있어요.")
    purchases.filter(is_equipped=True).update(is_equipped=False)
    if code is not None:
        purchases.filter(item_code=code).update(is_equipped=True)
    return shop_state(user_id)


class ShopEndpoint(ContractResponseMixin, APIView):
    permission_classes = [IsActiveMember]
    parser_classes = [JSONParser]


class ShopView(ShopEndpoint):
    def get(self, request):
        return Response(shop_state(request.user.pk))


class ShopPurchaseView(ShopEndpoint):
    def post(self, request):
        code = parse_item(request.data, purchase=True)
        body, status = purchase_icon(request.user.pk, code, request.data["expectedPrice"])
        return Response(body, status=status)


class EquippedIconView(ShopEndpoint):
    def put(self, request):
        code = parse_item(request.data, purchase=False)
        return Response(equip_icon(request.user.pk, code))
