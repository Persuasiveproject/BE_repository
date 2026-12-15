from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier

from django.db import connections
from django.test import TestCase, TransactionTestCase
from django.utils import timezone
from rest_framework.test import APIClient

from accounts.models import User, UserIdentityVerification
from debates.models import Category, Debate, Stance
from discussions.models import AISummary, OpinionReference
from economy.models import CoinTransaction, CreditHistory
from spaces.models import Space, SpaceInvite, SpaceMember


class SpaceWorkflowTests(TestCase):
    def setUp(self):
        self.owner = User.objects.create_user("owner@school.edu", "OwnerNick", coin_balance=0)
        self.manager = User.objects.create_user("manager@school.edu", "ManagerNick", coin_balance=0)
        self.member = User.objects.create_user("member@school.edu", "MemberNick", coin_balance=0)
        self.outsider = User.objects.create_user("outsider@other.com", "OutsiderNick", coin_balance=5)
        now = timezone.now()
        for user in (self.owner, self.manager, self.member, self.outsider):
            UserIdentityVerification.objects.create(
                user=user, provider="test", request_id=str(user.pk), status="VERIFIED",
                identity_key_hash=f"{user.pk:064x}", verified_at=now, expires_at=now + timedelta(minutes=5),
            )
        self.category = Category.objects.create(name="학교/동아리")

    def client_for(self, user=None):
        client = APIClient()
        if user is not None:
            client.force_authenticate(user)
        return client

    def create_space(self, *, default_identity_mode=Space.IdentityMode.ANONYMOUS, owner_display_name="김회장"):
        client = self.client_for(self.owner)
        res = client.post(
            "/v1/spaces",
            {
                "name": "컴공 토론 동아리",
                "description": "주간 안건 토론 공간",
                "kind": Space.Kind.CLUB,
                "defaultIdentityMode": default_identity_mode,
                "ownerDisplayName": owner_display_name,
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        return int(res.json()["data"]["spaceId"])

    def invite_and_join(self, space_id, user, *, display_name="", max_uses=None, expires_at=None):
        owner_client = self.client_for(self.owner)
        payload = {}
        if max_uses is not None:
            payload["maxUses"] = max_uses
        if expires_at is not None:
            payload["expiresAt"] = expires_at.isoformat()
        inv_res = owner_client.post(f"/v1/spaces/{space_id}/invites", payload, format="json")
        self.assertEqual(inv_res.status_code, 201)
        code = inv_res.json()["data"]["code"]

        join_res = self.client_for(user).post(
            "/v1/spaces/join",
            {"code": code, "displayName": display_name},
            format="json",
        )
        self.assertEqual(join_res.status_code, 201)
        return code, int(join_res.json()["data"]["membership"]["memberId"])

    def test_space_lifecycle_invites_and_member_roles(self):
        space_id = self.create_space()

        # Owner sees the space in list and detail.
        owner_client = self.client_for(self.owner)
        listed = owner_client.get("/v1/spaces")
        self.assertEqual(listed.status_code, 200)
        self.assertEqual(len(listed.json()["data"]["spaces"]), 1)
        self.assertEqual(listed.json()["data"]["spaces"][0]["myRole"], "OWNER")

        # Outsider cannot view space or members.
        outsider_client = self.client_for(self.outsider)
        self.assertEqual(outsider_client.get(f"/v1/spaces/{space_id}").status_code, 404)
        self.assertEqual(outsider_client.get(f"/v1/spaces/{space_id}/members").status_code, 404)

        # Create single-use invite; manager joins, outsider hits exhausted invite.
        code, manager_member_id = self.invite_and_join(
            space_id, self.manager, display_name="이부회장", max_uses=1,
        )
        exhausted = outsider_client.post("/v1/spaces/join", {"code": code}, format="json")
        self.assertEqual((exhausted.status_code, exhausted.json()["error"]["code"]), (409, "INVITE_INACTIVE"))

        # Regular member cannot create invites or modify space.
        manager_client = self.client_for(self.manager)
        self.assertEqual(
            manager_client.post(f"/v1/spaces/{space_id}/invites", {}, format="json").json()["error"]["code"],
            "SPACE_MANAGER_REQUIRED",
        )
        self.assertEqual(
            manager_client.patch(f"/v1/spaces/{space_id}", {"name": "변경"}, format="json").json()["error"]["code"],
            "SPACE_MANAGER_REQUIRED",
        )

        # Owner promotes manager to MANAGER; now manager can create & revoke invites.
        promote = owner_client.patch(
            f"/v1/spaces/{space_id}/members/{manager_member_id}",
            {"role": SpaceMember.Role.MANAGER},
            format="json",
        )
        self.assertEqual(promote.status_code, 200)
        self.assertEqual(promote.json()["data"]["role"], "MANAGER")

        inv_create = manager_client.post(f"/v1/spaces/{space_id}/invites", {}, format="json")
        self.assertEqual(inv_create.status_code, 201)
        invite_id = inv_create.json()["data"]["inviteId"]
        revoked_code = inv_create.json()["data"]["code"]
        revoke = manager_client.delete(f"/v1/spaces/{space_id}/invites/{invite_id}")
        self.assertEqual(revoke.status_code, 200)
        self.assertFalse(revoke.json()["data"]["isActive"])

        revoked_join = self.client_for(self.member).post("/v1/spaces/join", {"code": revoked_code}, format="json")
        self.assertEqual((revoked_join.status_code, revoked_join.json()["error"]["code"]), (409, "INVITE_INACTIVE"))

        # Member joins with valid invite, updates own displayName, then gets removed by manager.
        valid_code, member_id = self.invite_and_join(space_id, self.member, display_name="박신입")
        member_client = self.client_for(self.member)
        renamed = member_client.patch(
            f"/v1/spaces/{space_id}/members/me", {"displayName": "박24학번"}, format="json",
        )
        self.assertEqual(renamed.status_code, 200)
        self.assertEqual(renamed.json()["data"]["displayName"], "박24학번")

        # Sole owner cannot leave.
        sole_leave = owner_client.patch(
            f"/v1/spaces/{space_id}/members/me", {"status": SpaceMember.Status.LEFT}, format="json",
        )
        self.assertEqual((sole_leave.status_code, sole_leave.json()["error"]["code"]), (409, "OWNER_CANNOT_LEAVE"))

        # Manager removes member; removed member loses access and cannot rejoin.
        remove = manager_client.patch(
            f"/v1/spaces/{space_id}/members/{member_id}",
            {"status": SpaceMember.Status.REMOVED},
            format="json",
        )
        self.assertEqual(remove.status_code, 200)
        self.assertEqual(member_client.get(f"/v1/spaces/{space_id}").status_code, 404)
        rejoin = member_client.post("/v1/spaces/join", {"code": valid_code}, format="json")
        self.assertEqual((rejoin.status_code, rejoin.json()["error"]["code"]), (403, "SPACE_MEMBER_REMOVED"))

    def test_manager_only_debate_creation_publish_and_coin_exemption(self):
        space_id = self.create_space(default_identity_mode=Space.IdentityMode.REAL_NAME)
        _, manager_member_id = self.invite_and_join(space_id, self.manager, display_name="운영진")
        self.invite_and_join(space_id, self.member, display_name="일반회원")
        self.client_for(self.owner).patch(
            f"/v1/spaces/{space_id}/members/{manager_member_id}",
            {"role": SpaceMember.Role.MANAGER},
            format="json",
        )

        # Regular member cannot create a debate in the space.
        member_client = self.client_for(self.member)
        member_create = member_client.post(
            f"/v1/spaces/{space_id}/debates",
            {
                "categoryId": str(self.category.pk),
                "kind": Debate.Type.CUSTOM,
                "durationMinutes": 90,
                "title": "정기총회 안건",
                "content": "회비 인상 여부",
            },
            format="json",
        )
        self.assertEqual(
            (member_create.status_code, member_create.json()["error"]["code"]),
            (403, "SPACE_MANAGER_REQUIRED"),
        )

        # Manager with 0 coins creates a CUSTOM space debate (inherits REAL_NAME default).
        manager_client = self.client_for(self.manager)
        created = manager_client.post(
            f"/v1/spaces/{space_id}/debates",
            {
                "categoryId": str(self.category.pk),
                "kind": Debate.Type.CUSTOM,
                "durationMinutes": 90,
                "title": "동아리 MT 장소 투표",
                "content": "강릉 vs 가평",
            },
            format="json",
        )
        self.assertEqual(created.status_code, 201)
        draft = created.json()["data"]
        debate_id = int(draft["debateId"])
        self.assertEqual(draft["identityMode"], "REAL_NAME")
        self.assertEqual(draft["resultVisibility"], "ALL_MEMBERS")

        # Regular member cannot read, patch, or publish the draft.
        self.assertEqual(
            member_client.get(f"/v1/debates/{debate_id}").json()["error"]["code"],
            "DRAFT_NOT_ACCESSIBLE",
        )
        self.assertEqual(
            member_client.patch(f"/v1/debates/{debate_id}", {"title": "수정"}, format="json").json()["error"]["code"],
            "SPACE_MANAGER_REQUIRED",
        )
        self.assertEqual(
            member_client.post(
                f"/v1/debates/{debate_id}/publish",
                HTTP_IDEMPOTENCY_KEY="member-pub-1",
            ).json()["error"]["code"],
            "SPACE_MANAGER_REQUIRED",
        )

        # Owner can patch draft identityMode/resultVisibility and publish with 0 coins.
        owner_client = self.client_for(self.owner)
        patched = owner_client.patch(
            f"/v1/debates/{debate_id}",
            {"identityMode": Debate.IdentityMode.ANONYMOUS, "durationMinutes": 120},
            format="json",
        )
        self.assertEqual(patched.status_code, 200)
        self.assertEqual(patched.json()["data"]["draft"]["identityMode"], "ANONYMOUS")
        self.assertEqual(patched.json()["data"]["draft"]["durationMinutes"], 120)

        published = owner_client.post(
            f"/v1/debates/{debate_id}/publish",
            HTTP_IDEMPOTENCY_KEY="space-pub-1",
        )
        self.assertEqual(published.status_code, 200)
        self.assertEqual(published.json()["data"]["status"], "OPEN")
        self.assertEqual(published.json()["data"]["coinBalance"], 0)

        debate = Debate.objects.get(pk=debate_id)
        self.owner.refresh_from_db()
        self.assertEqual(debate.coin_cost, 0)
        self.assertEqual(self.owner.coin_balance, 0)
        self.assertFalse(CoinTransaction.objects.exists())

        # Public debate publish still requires coins (no regression).
        pub_draft = owner_client.post(
            "/v1/debates",
            {
                "categoryId": str(self.category.pk),
                "kind": Debate.Type.QUICK,
                "durationMinutes": 10,
                "title": "공개 토론",
                "content": "공개 안건",
            },
            format="json",
        )
        self.assertEqual(pub_draft.status_code, 201)
        pub_id = pub_draft.json()["data"]["debateId"]
        insufficient = owner_client.post(
            f"/v1/debates/{pub_id}/publish",
            HTTP_IDEMPOTENCY_KEY="public-pub-1",
        )
        self.assertEqual(
            (insufficient.status_code, insufficient.json()["error"]["code"]),
            (409, "INSUFFICIENT_COINS"),
        )

    def test_private_space_isolation_across_public_and_debate_endpoints(self):
        space_id = self.create_space()
        self.invite_and_join(space_id, self.member, display_name="멤버1")
        owner_client = self.client_for(self.owner)
        res = owner_client.post(
            f"/v1/spaces/{space_id}/debates",
            {
                "categoryId": str(self.category.pk),
                "kind": Debate.Type.QUICK,
                "durationMinutes": 15,
                "title": "비공개 동아리 안건",
                "content": "외부 비노출 테스트",
            },
            format="json",
        )
        debate_id = int(res.json()["data"]["debateId"])
        self.assertEqual(
            owner_client.post(f"/v1/debates/{debate_id}/publish", HTTP_IDEMPOTENCY_KEY="iso-pub-1").status_code,
            200,
        )

        # Member joins and writes an opinion.
        member_client = self.client_for(self.member)
        self.assertEqual(
            member_client.post(
                f"/v1/debates/{debate_id}/participants",
                {"stance": Stance.PRO},
                format="json",
                HTTP_IDEMPOTENCY_KEY="iso-join-1",
            ).status_code,
            201,
        )
        post_res = member_client.post(
            f"/v1/debates/{debate_id}/posts",
            {"content": "비공개 의견입니다."},
            format="json",
            HTTP_IDEMPOTENCY_KEY="iso-post-1",
        )
        self.assertEqual(post_res.status_code, 201)
        post_id = post_res.json()["data"]["postId"]

        # Hidden publicly; the active participant can find it in their own history.
        guest = self.client_for(None)
        self.assertEqual(guest.get("/v1/home").json()["data"]["popularDebates"], [])
        self.assertEqual(guest.get("/v1/debates").json()["data"]["debates"], [])
        joined = member_client.get("/v1/me/debates").json()["data"]["debates"]
        self.assertEqual([(row["id"], row["spaceId"]) for row in joined], [(str(debate_id), str(space_id))])

        # Guest receives 401 on space debate endpoints.
        for url in (
            f"/v1/debates/{debate_id}",
            f"/v1/debates/{debate_id}/posts",
            f"/v1/posts/{post_id}/thread",
            f"/v1/debates/{debate_id}/timing",
            f"/v1/debates/{debate_id}/trend",
            f"/v1/debates/{debate_id}/result",
            f"/v1/debates/{debate_id}/summary",
            f"/v1/debates/{debate_id}/issues",
        ):
            self.assertEqual(guest.get(url).status_code, 401, url)

        # Outsider receives 404 (existence hidden) on all space debate endpoints.
        outsider = self.client_for(self.outsider)
        for url in (
            f"/v1/debates/{debate_id}",
            f"/v1/debates/{debate_id}/posts",
            f"/v1/posts/{post_id}/thread",
            f"/v1/debates/{debate_id}/timing",
            f"/v1/debates/{debate_id}/trend",
            f"/v1/debates/{debate_id}/result",
            f"/v1/debates/{debate_id}/summary",
            f"/v1/debates/{debate_id}/issues",
            f"/v1/debates/{debate_id}/me/events",
        ):
            self.assertEqual(outsider.get(url).status_code, 404, url)

        self.assertEqual(
            outsider.post(
                f"/v1/debates/{debate_id}/participants",
                {"stance": Stance.CON},
                format="json",
                HTTP_IDEMPOTENCY_KEY="out-join-1",
            ).status_code,
            404,
        )
        self.assertEqual(
            outsider.post(
                f"/v1/debates/{debate_id}/posts",
                {"content": "침입"},
                format="json",
                HTTP_IDEMPOTENCY_KEY="out-post-1",
            ).status_code,
            404,
        )
        self.assertEqual(
            outsider.patch(
                f"/v1/debates/{debate_id}/me/stance",
                {"stance": Stance.CON},
                format="json",
                HTTP_IDEMPOTENCY_KEY="out-stance-1",
            ).status_code,
            404,
        )

        reference = OpinionReference.objects.create(
            opinion_id=post_id, url="https://example.org/source", safe_browsing_status="SAFE",
            checked_at=timezone.now(),
        )
        reference_url = f"/v1/references/{reference.pk}"
        self.assertEqual(member_client.get(reference_url).json()["data"]["url"], reference.url)
        self.assertEqual(guest.get(reference_url).status_code, 401)
        self.assertEqual(outsider.get(reference_url).status_code, 404)
        bookmark = f"/v1/posts/{post_id}/bookmark"
        reaction = f"/v1/posts/{post_id}/reaction"
        self.assertEqual(member_client.put(bookmark).status_code, 200)
        self.assertEqual(outsider.put(bookmark).status_code, 404)
        self.assertEqual(member_client.get("/v1/me/bookmarks").json()["data"]["posts"][0]["postId"], post_id)
        membership = SpaceMember.objects.get(user=self.member, space_id=space_id)
        response = owner_client.patch(
            f"/v1/spaces/{space_id}/members/{membership.pk}", {"status": "REMOVED"}, format="json",
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(member_client.get("/v1/me/bookmarks").json()["data"]["posts"], [])
        self.assertEqual(member_client.get("/v1/me/debates").json()["data"]["debates"], [])
        self.assertEqual(member_client.get(f"/v1/debates/{debate_id}/trend").status_code, 404)
        self.assertEqual(member_client.put(bookmark).status_code, 404)
        self.assertEqual(member_client.put(reaction, {"reaction": "UP"}, format="json").status_code, 404)
        self.assertEqual(member_client.delete(reaction).status_code, 404)
        report = owner_client.get(f"/v1/spaces/{space_id}/debates/{debate_id}/report")
        self.assertEqual(report.json()["data"]["participation"], {
            "activeMemberCount": 1, "activeParticipantCount": 0, "nonParticipantCount": 1, "totalParticipants": 1, "participationRate": 0,
        })
        Debate.objects.filter(pk=debate_id).update(status=Debate.Status.CANCELED, ends_at=timezone.now())
        listing = owner_client.get(f"/v1/spaces/{space_id}/debates", {"status": "CLOSED"})
        self.assertEqual(listing.json()["data"]["debates"], [])

    def test_real_name_vs_anonymous_modes_close_and_organizer_report(self):
        space_id = self.create_space(owner_display_name="김교수")
        self.invite_and_join(space_id, self.manager, display_name="이학생(23)")
        self.invite_and_join(space_id, self.member, display_name="박학생(24)")

        owner_client = self.client_for(self.owner)
        manager_client = self.client_for(self.manager)
        member_client = self.client_for(self.member)

        # 1) REAL_NAME debate with MANAGERS_ONLY result visibility.
        real_draft = owner_client.post(
            f"/v1/spaces/{space_id}/debates",
            {
                "categoryId": str(self.category.pk),
                "kind": Debate.Type.CUSTOM,
                "durationMinutes": 60,
                "title": "팀 프로젝트 주제 선정 (실명)",
                "content": "실명 토론입니다.",
                "identityMode": Debate.IdentityMode.REAL_NAME,
                "resultVisibility": Debate.ResultVisibility.MANAGERS_ONLY,
            },
            format="json",
        )
        self.assertEqual(real_draft.status_code, 201)
        real_id = int(real_draft.json()["data"]["debateId"])
        self.assertEqual(
            owner_client.post(f"/v1/debates/{real_id}/publish", HTTP_IDEMPOTENCY_KEY="rn-pub").status_code,
            200,
        )

        # Two members join; one writes an opinion + reply and switches stance.
        self.assertEqual(
            manager_client.post(
                f"/v1/debates/{real_id}/participants",
                {"stance": Stance.PRO},
                format="json",
                HTTP_IDEMPOTENCY_KEY="rn-join-1",
            ).status_code,
            201,
        )
        self.assertEqual(
            member_client.post(
                f"/v1/debates/{real_id}/participants",
                {"stance": Stance.CON},
                format="json",
                HTTP_IDEMPOTENCY_KEY="rn-join-2",
            ).status_code,
            201,
        )
        root_post = manager_client.post(
            f"/v1/debates/{real_id}/posts",
            {"content": "AI 챗봇 주제가 좋습니다."},
            format="json",
            HTTP_IDEMPOTENCY_KEY="rn-post-1",
        )
        self.assertEqual(root_post.status_code, 201)
        root_post_id = root_post.json()["data"]["postId"]

        reply_post = member_client.post(
            f"/v1/debates/{real_id}/posts",
            {"content": "설득되었습니다.", "parentId": root_post_id},
            format="json",
            HTTP_IDEMPOTENCY_KEY="rn-reply-1",
        )
        self.assertEqual(reply_post.status_code, 201)

        stance_change = member_client.patch(
            f"/v1/debates/{real_id}/me/stance",
            {"stance": Stance.PRO, "opinionId": root_post_id, "version": 0},
            format="json",
            HTTP_IDEMPOTENCY_KEY="rn-stance-1",
        )
        self.assertEqual(stance_change.status_code, 200)

        # Check REAL_NAME opinion & reply serialization.
        posts_res = member_client.get(f"/v1/debates/{real_id}/posts")
        self.assertEqual(posts_res.status_code, 200)
        card = posts_res.json()["data"]["posts"][0]
        self.assertEqual(card["identityMode"], "REAL_NAME")
        self.assertEqual(card["authorDisplayName"], "이학생(23)")
        self.assertIsNone(card["anonymousNo"])

        replies_res = member_client.get(f"/v1/posts/{root_post_id}/thread")
        self.assertEqual(replies_res.status_code, 200)
        reply_card = replies_res.json()["data"]["replies"][0]
        self.assertEqual(reply_card["authorDisplayName"], "박학생(24)")
        self.assertIsNone(reply_card["anonymousNo"])

        # Interim report while OPEN (organizer only).
        self.assertEqual(
            member_client.get(f"/v1/spaces/{space_id}/debates/{real_id}/report").json()["error"]["code"],
            "SPACE_MANAGER_REQUIRED",
        )
        interim = owner_client.get(f"/v1/spaces/{space_id}/debates/{real_id}/report")
        self.assertEqual(interim.status_code, 200)
        self.assertFalse(interim.json()["data"]["debate"]["isFinal"])
        self.assertEqual(interim.json()["data"]["participation"]["activeMemberCount"], 3)
        self.assertEqual(interim.json()["data"]["participation"]["activeParticipantCount"], 2)
        self.assertEqual(interim.json()["data"]["participation"]["nonParticipantCount"], 1)
        self.assertEqual(interim.json()["data"]["participation"]["totalParticipants"], 2)

        # Seed an AI summary to verify inclusion in report.
        AISummary.objects.create(
            debate_id=real_id,
            stance=Stance.PRO,
            summary_text="실용성이 높다는 찬성 의견이 우세했습니다.",
            source_opinion_ids=[int(root_post_id)],
            model="test-model",
        )

        # Regular member cannot close; owner closes early.
        self.assertEqual(
            member_client.post(f"/v1/spaces/{space_id}/debates/{real_id}/close").json()["error"]["code"],
            "SPACE_MANAGER_REQUIRED",
        )
        closed = owner_client.post(f"/v1/spaces/{space_id}/debates/{real_id}/close")
        self.assertEqual(closed.status_code, 200)
        self.assertTrue(closed.json()["data"]["resultReady"])

        # MANAGERS_ONLY blocks regular member on /result, allows owner with small-group transitions!
        self.assertEqual(
            member_client.get(f"/v1/debates/{real_id}/result").json()["error"]["code"],
            "SPACE_MANAGER_REQUIRED",
        )
        owner_result = owner_client.get(f"/v1/debates/{real_id}/result")
        self.assertEqual(owner_result.status_code, 200)
        self.assertEqual(owner_result.json()["data"]["counts"]["totalParticipants"], 2)
        self.assertEqual(owner_result.json()["data"]["counts"]["stanceChangedCount"], 1)
        self.assertTrue(len(owner_result.json()["data"]["sankeyData"]) > 0)

        # Final organizer report in REAL_NAME mode includes participant list & AI summaries.
        report = owner_client.get(f"/v1/spaces/{space_id}/debates/{real_id}/report")
        self.assertEqual(report.status_code, 200)
        rdata = report.json()["data"]
        self.assertTrue(rdata["debate"]["isFinal"])
        self.assertEqual(rdata["counts"]["finalPro"], 2)
        self.assertEqual(rdata["counts"]["stanceChangedCount"], 1)
        self.assertEqual(len(rdata["summaries"]), 1)
        self.assertEqual(rdata["topOpinions"][0]["authorDisplayName"], "이학생(23)")
        self.assertEqual(len(rdata["participants"]), 2)
        names = {p["displayName"]: p for p in rdata["participants"]}
        self.assertIn("이학생(23)", names)
        self.assertTrue(names["박학생(24)"]["stanceChanged"])

        rewards = CreditHistory.objects.filter(user=self.manager, ref_id=real_id)
        self.assertEqual(rewards.count(), 1)
        self.assertEqual(owner_client.post(f"/v1/spaces/{space_id}/debates/{real_id}/close").status_code, 200)
        self.assertEqual(rewards.count(), 1)

        # 2) ANONYMOUS debate: no names leaked in posts or organizer report.
        anon_draft = owner_client.post(
            f"/v1/spaces/{space_id}/debates",
            {
                "categoryId": str(self.category.pk),
                "kind": Debate.Type.QUICK,
                "durationMinutes": 10,
                "title": "동아리 운영 피드백 (익명)",
                "content": "익명으로 자유롭게 의견 주세요.",
                "identityMode": Debate.IdentityMode.ANONYMOUS,
                "resultVisibility": Debate.ResultVisibility.ALL_MEMBERS,
            },
            format="json",
        )
        anon_id = int(anon_draft.json()["data"]["debateId"])
        self.assertEqual(
            owner_client.post(f"/v1/debates/{anon_id}/publish", HTTP_IDEMPOTENCY_KEY="an-pub").status_code,
            200,
        )
        self.assertEqual(
            member_client.post(
                f"/v1/debates/{anon_id}/participants",
                {"stance": Stance.CON},
                format="json",
                HTTP_IDEMPOTENCY_KEY="an-join-1",
            ).status_code,
            201,
        )
        self.assertEqual(
            member_client.post(
                f"/v1/debates/{anon_id}/posts",
                {"content": "익명 건의사항입니다."},
                format="json",
                HTTP_IDEMPOTENCY_KEY="an-post-1",
            ).status_code,
            201,
        )

        anon_posts = owner_client.get(f"/v1/debates/{anon_id}/posts").json()["data"]["posts"]
        self.assertEqual(anon_posts[0]["identityMode"], "ANONYMOUS")
        self.assertEqual(anon_posts[0]["anonymousNo"], 1)
        self.assertIsNone(anon_posts[0]["authorDisplayName"])

        owner_client.post(f"/v1/spaces/{space_id}/debates/{anon_id}/close")

        # ALL_MEMBERS allows regular member to see /result (including small-group transitions).
        member_result = member_client.get(f"/v1/debates/{anon_id}/result")
        self.assertEqual(member_result.status_code, 200)
        self.assertEqual(member_result.json()["data"]["counts"]["finalCon"], 1)
        self.assertEqual(member_result.json()["data"]["counts"]["stanceKeptCount"], 1)

        # Organizer report in ANONYMOUS mode strictly hides participant identity.
        anon_report = owner_client.get(f"/v1/spaces/{space_id}/debates/{anon_id}/report").json()["data"]
        self.assertIsNone(anon_report["participants"])
        self.assertIsNone(anon_report["topOpinions"][0]["authorDisplayName"])
        self.assertEqual(anon_report["topOpinions"][0]["anonymousNo"], 1)
        self.assertNotIn("박학생(24)", str(anon_report))
        self.assertNotIn("MemberNick", str(anon_report))

    def test_expired_invite_and_archived_space_blocks_mutations(self):
        space_id = self.create_space()
        expired = SpaceInvite.objects.create(
            space_id=space_id,
            code="EXPIRED-CODE",
            created_by=self.owner,
            expires_at=timezone.now() - timedelta(minutes=1),
        )
        res = self.client_for(self.member).post(
            "/v1/spaces/join", {"code": expired.code}, format="json",
        )
        self.assertEqual((res.status_code, res.json()["error"]["code"]), (409, "INVITE_INACTIVE"))

        # Archive space -> blocks new invites and new debates.
        owner_client = self.client_for(self.owner)
        archived = owner_client.patch(
            f"/v1/spaces/{space_id}", {"status": Space.Status.ARCHIVED}, format="json",
        )
        self.assertEqual(archived.status_code, 200)
        self.assertEqual(
            owner_client.post(f"/v1/spaces/{space_id}/invites", {}, format="json").json()["error"]["code"],
            "SPACE_ARCHIVED",
        )
        self.assertEqual(
            owner_client.post(
                f"/v1/spaces/{space_id}/debates",
                {
                    "categoryId": str(self.category.pk),
                    "kind": Debate.Type.ENDLESS,
                    "title": "보관된 공간 안건",
                    "content": "생성 불가",
                },
                format="json",
            ).json()["error"]["code"],
            "SPACE_ARCHIVED",
        )

class ConcurrentSpaceJoinTests(TransactionTestCase):
    def test_two_codes_create_one_membership_and_consume_one_use(self):
        owner = User.objects.create_user("owner@group.test", "owner")
        user = User.objects.create_user("member@group.test", "member")
        space = Space.objects.create(name="Club", created_by=owner)
        codes = ["invite-a", "invite-b"]
        for code in codes:
            SpaceInvite.objects.create(space=space, code=code, created_by=owner)
        barrier = Barrier(2)

        def join(code):
            try:
                client = APIClient()
                client.force_authenticate(user)
                barrier.wait(timeout=10)
                response = client.post("/v1/spaces/join", {"code": code}, format="json")
                return response.status_code, response.json().get("error", {}).get("code")
            finally:
                connections.close_all()

        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertCountEqual(list(pool.map(join, codes)), [(201, None), (409, "ALREADY_SPACE_MEMBER")])
        self.assertEqual(SpaceMember.objects.filter(space=space, user=user).count(), 1)
        self.assertCountEqual(space.invites.values_list("use_count", flat=True), [0, 1])
