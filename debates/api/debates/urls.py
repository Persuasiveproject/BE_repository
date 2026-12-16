from django.urls import path

from debates.api.draft.views import SavedDraftListView

from .similar import SimilarDebateListView
from .views import DebateListView


urlpatterns = [
    path("me/drafts", SavedDraftListView.as_view(), name="saved-draft-list"),
    path("debates", DebateListView.as_view(), name="debate-list"),
    path("debates/similar", SimilarDebateListView.as_view(), name="debate-similar"),
]
