from django.urls import path

from spaces.api.debates import (
    SpaceDebateCloseView,
    SpaceDebateListCreateView,
    SpaceDebateReportView,
)
from spaces.api.views import (
    SpaceDetailView,
    SpaceInviteDeleteView,
    SpaceInviteListCreateView,
    SpaceJoinView,
    SpaceListCreateView,
    SpaceMemberDetailView,
    SpaceMemberListView,
    SpaceMyMembershipView,
)


urlpatterns = [
    path("spaces", SpaceListCreateView.as_view(), name="space-list-create"),
    path("spaces/join", SpaceJoinView.as_view(), name="space-join"),
    path("spaces/<int:space_id>", SpaceDetailView.as_view(), name="space-detail"),
    path("spaces/<int:space_id>/members", SpaceMemberListView.as_view(), name="space-member-list"),
    path("spaces/<int:space_id>/members/me", SpaceMyMembershipView.as_view(), name="space-my-membership"),
    path("spaces/<int:space_id>/members/<int:member_id>", SpaceMemberDetailView.as_view(), name="space-member-detail"),
    path("spaces/<int:space_id>/invites", SpaceInviteListCreateView.as_view(), name="space-invite-list-create"),
    path("spaces/<int:space_id>/invites/<int:invite_id>", SpaceInviteDeleteView.as_view(), name="space-invite-delete"),
    path("spaces/<int:space_id>/debates", SpaceDebateListCreateView.as_view(), name="space-debate-list-create"),
    path("spaces/<int:space_id>/debates/<int:debate_id>/close", SpaceDebateCloseView.as_view(), name="space-debate-close"),
    path("spaces/<int:space_id>/debates/<int:debate_id>/report", SpaceDebateReportView.as_view(), name="space-debate-report"),
]
