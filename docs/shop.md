# 프로필 아이콘 상점

영업중의 **기존 코인**으로 본인 마이 화면의 아이콘을 구매한다. 익명 토론의 프로필이나 크레딧·배지·랭킹은 바뀌지 않는다. 현금 결제, 광고 보상, 정기 구독은 사용하지 않는다.

## 계약

모든 요청은 기존 Basic/Bearer 또는 세션 인증과 활성 계정이 필요하다. 쓰기는 JSON만 받는다.

| 요청 | 본문 | 응답 |
| --- | --- | --- |
| GET /v1/shop | 없음 | 200 본인 잔액·보유 현황·상품 목록 |
| POST /v1/shop/purchases | `{"itemCode":"bubble","expectedPrice":2}` | 201 구매·적용, 이미 보유한 경우 200(현재 선택 유지) |
| PUT /v1/shop/equipped | `{"itemCode":"bubble"}` 또는 `{"itemCode":null}` | 200 보유 아이콘 선택 또는 기본 아이콘으로 복원, 무료 |

모든 성공 응답은 최신 상태다. 예: 첫 상품 구매 직후

```json
{"data":{"coinBalance":8,"equippedCode":"bubble","items":[
  {"code":"bubble","name":"수다쟁이","price":2,"owned":true},
  {"code":"bulb","name":"반짝이는 생각","price":3,"owned":false},
  {"code":"stall","name":"우리 동네 가게","price":6,"owned":false}
]}}
```

* 서버 `economy/shop.py`의 CATALOG가 가격을 결정한다. expectedPrice는 화면에서 확인한 금액과 **같은지**만 대조한다. 변경 시 409 PRICE_CHANGED, 잔액 부족은 409 INSUFFICIENT_COINS, 미보유 적용은 403 ITEM_NOT_OWNED, 미등록 코드는 404 SHOP_ITEM_NOT_FOUND. 공통 오류 형식을 따른다.
* 구매와 변경은 다른 코인 사용과 동일한 회원 행을 잠그고 처리한다. 회원과 상품의 조합이 영구적으로 유일해 응답 유실 후 같은 구매를 반복해도 재차감이나 재적용이 없다. 잔액, 보유·적용, 기존 코인 장부의 SHOP_PURCHASE 차감 기록(refType=SHOP_ORDER, refId=본인 구매 ID)이 함께 커밋된다.
* `python manage.py migrate`로 economy.0005를 적용하고 API를 먼저 배포한다. 별도 시드 불필요. 아이콘 코드는 클라이언트의 내장 그림과 연결되므로 새 코드 추가 시 앱을 먼저 지원하고 구매 이력이 있는 코드는 삭제·재사용하지 않는다.
* 로컬 PostgreSQL 검증: `python manage.py test economy` (동시 구매, 장부 실패 롤백, 접근 권한, 지갑과 거래 내역 포함).
