from django.urls import path

from .announcements import AnnouncementDetailView, AnnouncementListView
from .bookmarks import BookmarkListView, PostBookmarkView
from .my_posts import MyPostListView
from .views import NotificationListView, NotificationReadAllView, NotificationReadView


urlpatterns = [
    path("announcements", AnnouncementListView.as_view(), name="announcement-list"),
    path("announcements/<int:announcement_id>", AnnouncementDetailView.as_view(), name="announcement-detail"),
    path("posts/<int:post_id>/bookmark", PostBookmarkView.as_view(), name="post-bookmark"),
    path("me/bookmarks", BookmarkListView.as_view(), name="bookmark-list"),
    path("me/posts", MyPostListView.as_view(), name="my-posts"),
    path("me/notifications", NotificationListView.as_view(), name="notification-list"),
    path("me/notifications/read-all", NotificationReadAllView.as_view(), name="notification-read-all"),
    path("me/notifications/<int:notification_id>", NotificationReadView.as_view(), name="notification-read"),
]
