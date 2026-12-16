from django.urls import path

from .shop import EquippedIconView, ShopPurchaseView, ShopView
from .views import CoinTransactionListView, WalletViews

urlpatterns = [
    path("shop", ShopView.as_view(), name="shop"),
    path("shop/purchases", ShopPurchaseView.as_view(), name="shop-purchases"),
    path("shop/equipped", EquippedIconView.as_view(), name="shop-equipped"),
    path("me/wallet", WalletViews.as_view(), name="wallet"),
    path("me/coin-transactions", CoinTransactionListView.as_view(), name="coin-transactions"),
]
