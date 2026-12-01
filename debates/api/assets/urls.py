from django.urls import path

from .views import AssetCompleteView, AssetDeleteView, DebateAssetView


urlpatterns = [
    path("debates/<int:debate_id>/assets", DebateAssetView.as_view(), name="debate-assets"),
    path("assets/<int:asset_id>", AssetDeleteView.as_view(), name="asset-delete"),
    path("assets/<int:asset_id>/complete", AssetCompleteView.as_view(), name="asset-complete"),
]
