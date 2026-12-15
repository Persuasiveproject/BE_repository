from datetime import timedelta
from unittest.mock import patch

from django.test import TestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User, UserIdentityVerification
from debates.models import Category, Debate, DebateParticipant
from discussions.models import Opinion
from spaces.models import Space, SpaceMember


class GroupMembershipRegressionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = User.objects.create_user("owner@example.test", "Owner")
        cls.manager = User.objects.create_user("manager@example.test", "Manager")
        cls.member = User.objects.create_user("member@example.test", "Member")
        cls.outsider = User.objects.create_user("visitor@example.test", "Visitor")
        now = timezone.now()
        for account in (cls.owner, cls.member):
            UserIdentityVerification.objects.create(
                user=account, provider="test", request_id=str(account.pk), status="VERIFIED",
                identity_key_hash=f"{account.pk:064x}", verified_at=now, expires_at=now + timedelta(hours=1),
            )
        cls.space = Space.objects.create(name="검증 그룹", created_by=cls.owner)
        SpaceMember.objects.create(space=cls.space, user=cls.owner, role=SpaceMember.Role.OWNER)
        SpaceMember.objects.create(space=cls.space, user=cls.manager, role=SpaceMember.Role.MANAGER)
        cls.membership = SpaceMember.objects.create(
            space=cls.space, user=cls.member, display_name="검증 표시 이름",
        )
        category = Category.objects.create(name="검증")
        cls.debate = Debate.objects.create(
            creator=cls.owner, category=category, space=cls.space, type=Debate.Type.CUSTOM, duration_minutes=90,
            identity_mode=Debate.IdentityMode.REAL_NAME, title="검증 그룹 토론", content="안건",
            status=Debate.Status.OPEN, started_at=now, ends_at=now + timedelta(minutes=90),
        )
        cls.public = Debate.objects.create(
            creator=cls.owner, category=category, type=Debate.Type.QUICK, duration_minutes=10,
            title="검증 공개 토론", content="안건", status=Debate.Status.OPEN,
            started_at=now, ends_at=now + timedelta(minutes=10),
        )

    def client_for(self, user=None):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user)
        return client

    @property
    def group_debate_path(self):
        return f"/v1/spaces/{self.space.pk}/debates/{self.debate.pk}"

    def join(self, user, debate, stance="PRO"):
        response = self.client_for(user).post(
            f"/v1/debates/{debate.pk}/participants", {"stance": stance}, format="json",
            HTTP_IDEMPOTENCY_KEY=f"group-regression-{user.pk}-{debate.pk}",
        )
        self.assertEqual(response.status_code, 201)
        return DebateParticipant.objects.get(debate=debate, user=user)

    def report(self):
        response = self.client_for(self.owner).get(f"{self.group_debate_path}/report")
        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response["Cache-Control"])
        return response.json()["data"]

    def test_group_trend_is_private_and_public_trend_is_unchanged(self):
        self.join(self.member, self.debate)
        group_trend = f"/v1/debates/{self.debate.pk}/trend"
        self.assertEqual(self.client_for().get(group_trend).status_code, 401)
        self.assertEqual(self.client_for(self.outsider).get(group_trend).status_code, 404)
        self.assertEqual(self.client_for().get(f"/v1/debates/{self.public.pk}/trend").status_code, 200)
        participant = self.client_for(self.member)
        trend = participant.get(group_trend)
        self.assertEqual(trend.status_code, 200)
        self.assertEqual(trend.json()["data"]["points"][0]["total"], 1)
        self.assertIn("no-store", trend["Cache-Control"])
        self.assertEqual(participant.patch(
            f"/v1/spaces/{self.space.pk}/members/me", {"status": "LEFT"}, format="json",
        ).status_code, 200)
        self.assertEqual(participant.get(group_trend).status_code, 404)

    def test_my_joined_debates_preserves_public_shape_and_requires_current_group_membership(self):
        self.join(self.member, self.public)
        self.join(self.member, self.debate)
        participant = self.client_for(self.member)
        rows = participant.get("/v1/me/debates", {"status": "OPEN"}).json()["data"]["debates"]
        public, group = (next(row for row in rows if row["id"] == str(d.pk)) for d in (self.public, self.debate))
        self.assertNotIn("spaceId", public)
        self.assertEqual((group["spaceId"], group["kind"]), (str(self.space.pk), "CUSTOM"))
        self.assertEqual(self.client_for(self.outsider).get("/v1/me/debates").json()["data"]["debates"], [])
        self.assertEqual(participant.patch(
            f"/v1/spaces/{self.space.pk}/members/me", {"status": "LEFT"}, format="json",
        ).status_code, 200)
        self.assertEqual([row["id"] for row in participant.get("/v1/me/debates").json()["data"]["debates"]],
                         [str(self.public.pk)])

    def test_withdrawal_clears_current_membership_and_all_saved_group_display_names(self):
        self.join(self.member, self.debate)
        other = Space.objects.create(name="예전 그룹", created_by=self.owner)
        removed = SpaceMember.objects.create(
            space=other, user=self.member, status=SpaceMember.Status.REMOVED, display_name="예전 표시 이름",
        )
        before = self.report()
        self.assertEqual(before["participation"]["activeMemberCount"], 3)
        self.assertEqual(before["participation"]["activeParticipantCount"], 1)
        self.assertEqual(before["participants"][0]["displayName"], self.membership.display_name)
        self.assertEqual(self.client_for(self.member).delete("/v1/me").status_code, 204)
        self.membership.refresh_from_db()
        removed.refresh_from_db()
        self.assertEqual((self.membership.status, self.membership.display_name), ("LEFT", ""))
        self.assertEqual((removed.status, removed.display_name), ("REMOVED", ""))
        owner_client = self.client_for(self.owner)
        members = owner_client.get(f"/v1/spaces/{self.space.pk}/members").json()["data"]["members"]
        self.assertNotIn(str(self.member.pk), {row["userId"] for row in members})
        self.assertEqual(owner_client.get("/v1/spaces").json()["data"]["spaces"][0]["activeMemberCount"], 2)
        self.assertEqual(self.report()["participation"], {
            "activeMemberCount": 2, "activeParticipantCount": 0, "nonParticipantCount": 2,
            "totalParticipants": 0, "participationRate": 0,
        })
        self.assertEqual(self.report()["participants"], [])
        self.assertEqual(owner_client.post(f"{self.group_debate_path}/close").status_code, 200)
        self.assertEqual(self.report()["counts"]["totalParticipants"], 0)

    def test_post_close_withdrawal_keeps_anonymous_aggregate_not_personal_identity(self):
        self.join(self.member, self.debate)
        self.assertEqual(self.client_for(self.owner).post(f"{self.group_debate_path}/close").status_code, 200)
        self.assertEqual(self.report()["counts"]["totalParticipants"], 1)
        self.assertEqual(self.client_for(self.member).delete("/v1/me").status_code, 204)
        report = self.report()
        self.assertEqual(report["participation"]["activeParticipantCount"], 0)
        self.assertEqual(report["counts"]["totalParticipants"], 1)
        self.assertEqual(report["participants"], [])

    def test_suspension_temporarily_excludes_current_member_but_keeps_history(self):
        self.join(self.member, self.debate)
        User.objects.filter(pk=self.member.pk).update(status=User.Status.SUSPENDED)
        report = self.report()
        self.assertEqual((report["participation"]["activeMemberCount"], report["participation"]["activeParticipantCount"]), (2, 0))
        self.assertEqual(report["participation"]["totalParticipants"], 1)
        self.membership.refresh_from_db()
        self.assertEqual(self.membership.status, "ACTIVE")

    def test_sole_owner_can_withdraw_and_group_archives_without_showing_old_name(self):
        self.assertEqual(self.client_for(self.owner).delete("/v1/me").status_code, 204)
        self.space.refresh_from_db()
        self.assertEqual(self.space.status, Space.Status.ARCHIVED)
        manager = self.client_for(self.manager)
        detail = manager.get(f"/v1/spaces/{self.space.pk}").json()["data"]
        self.assertEqual(detail["activeMemberCount"], 2)
        response = manager.patch(f"/v1/spaces/{self.space.pk}", {"status": "ACTIVE"}, format="json")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "SPACE_OWNER_UNAVAILABLE"))
        self.assertEqual(manager.get(f"{self.group_debate_path}/report").status_code, 200)

    def test_stale_active_request_cannot_recreate_membership_after_withdrawal(self):
        member = self.client_for(self.member)
        owner = self.client_for(self.owner)
        invite = owner.post(f"/v1/spaces/{self.space.pk}/invites", {}, format="json").json()["data"]["code"]
        self.assertEqual(member.delete("/v1/me").status_code, 204)
        response = member.post("/v1/spaces/join", {"code": invite, "displayName": "검증 이름"}, format="json")
        self.assertEqual(response.status_code, 403)
        self.membership.refresh_from_db()
        self.assertEqual((self.membership.status, self.membership.display_name), ("LEFT", ""))

    def test_real_name_feed_and_thread_report_viewer_ownership_without_author_id(self):
        member = self.join(self.member, self.debate)
        owner = self.join(self.owner, self.debate, "CON")
        post = Opinion.objects.create(
            debate=self.debate, participant=member, content="검증 의견", content_plain="검증 의견", stance_at_write="PRO",
        )
        Opinion.objects.create(
            debate=self.debate, participant=owner, content="검증 답글", content_plain="검증 답글", stance_at_write="CON",
            parent=post, root=post,
        )
        for viewer, owns_post in ((self.member, True), (self.owner, False)):
            client = self.client_for(viewer)
            resp = client.get(f"/v1/debates/{self.debate.pk}/posts")
            self.assertIn("no-store", resp["Cache-Control"])
            data = resp.json()["data"]["posts"][0]
            self.assertIs(data["isAuthor"], owns_post)
            self.assertIsNone(data["anonymousNo"])
            self.assertEqual(data["authorDisplayName"], self.membership.display_name)
            self.assertFalse({"userId", "authorId"} & set(data))
            self.assertIs(client.get(f"/v1/posts/{post.pk}/thread").json()["data"]["replies"][0]["isAuthor"], not owns_post)
        self.assertNotIn("isAuthor", self.report()["topOpinions"][0])

    def test_group_write_checks_membership_before_coach_context(self):
        with patch("debates.api.posts.views.require_civil") as coach:
            response = self.client_for(self.outsider).post(
                f"/v1/debates/{self.debate.pk}/posts", {"content": "검증 의견"},
                format="json", HTTP_IDEMPOTENCY_KEY="group-write-role-check",
            )
        self.assertEqual(response.status_code, 404)
        coach.assert_not_called()

    def test_report_handles_a_debate_canceled_while_waiting_to_close(self):
        Debate.objects.filter(pk=self.debate.pk).update(ends_at=timezone.now() - timedelta(seconds=1))
        with patch("spaces.api.debates._ensure_closed_statistics", return_value=None):
            response = self.client_for(self.owner).get(f"{self.group_debate_path}/report")
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "REPORT_UNAVAILABLE"))
