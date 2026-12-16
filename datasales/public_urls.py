from django.urls import path

from .stories import StoryDetailView, StoryListView

urlpatterns = [
    path("stories", StoryListView.as_view(), name="story-list"),
    path("stories/<int:debate_id>", StoryDetailView.as_view(), name="story-detail"),
]
