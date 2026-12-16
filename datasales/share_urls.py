from django.urls import path

from . import share

urlpatterns = [
    path("sitemap.xml", share.sitemap, name="story-sitemap"),
    path("feed.xml", share.feed, name="story-feed"),
    path("<int:debate_id>", share.story_page, name="story-share"),
]
