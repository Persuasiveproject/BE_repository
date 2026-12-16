from django.urls import path

from . import views

urlpatterns = [
    path("me", views.MeView.as_view(), name="data-me"),
    path("catalog", views.CatalogView.as_view(), name="data-catalog"),
    path("orders", views.OrdersView.as_view(), name="data-orders"),
    path("orders/<int:order_id>", views.OrderDetailView.as_view(), name="data-order"),
    path("orders/<int:order_id>/report", views.OrderReportView.as_view(), name="data-order-report"),
    path("reports/<int:debate_id>", views.SubscriptionReportView.as_view(), name="data-subscription-report"),
    path("dataset", views.DatasetView.as_view(), name="data-dataset"),
    path("digests", views.DigestListView.as_view(), name="data-digests"),
    path("digests/<int:digest_id>", views.DigestDetailView.as_view(), name="data-digest"),
]
