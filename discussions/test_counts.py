from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from rest_framework.test import APIClient

from accounts.models import User, UserIdentityVerification
from accounts.withdrawal import withdraw_account
from debates.models import Debate, Stance
from debates.results import save_debate_statistics
from debates.test_b_api import DebateBFixture
from moderation.credit import moderate_opinion

from .counts import hide_counts
from .models import Opinion


class HideCountsTests(DebateBFixture, TestCase):
    def setUp(self):
        super().setUp()
        self.assertEqual(self.join().status_code, 201)
        self.other = APIClient()
        other = User.objects.create_user("other@example.com", "Other")
        UserIdentityVerification.objects.create(
            user=other, provider="test", request_id="other", status="VERIFIED",
            identity_key_hash=f"{other.pk:064x}", verified_at=self.now, expires_at=self.now + timedelta(minutes=5),
        )
        self.other.force_authenticate(other)
        self.assertEqual(self.other.post(
            self.join_url, {"stance": Stance.CON}, format="json", headers={"Idempotency-Key": "j2"},
        ).status_code, 201)

    def post(self, content, parent=None, client=None):
        data = {"content": content, **({"parentId": str(parent.pk)} if parent else {})}
        response = (client or self.client).post(
            self.posts_url, data, format="json", headers={"Idempotency-Key": content},
        )
        self.assertEqual(response.status_code, 201, response.content)
        return Opinion.objects.get(pk=response.json()["data"]["postId"])

    def delete(self, post):
        self.assertEqual(self.client.delete(reverse("post-detail", args=[post.pk])).status_code, 204)

    def counts(self, parent):
        self.debate.refresh_from_db()
        parent.refresh_from_db()
        return self.debate.opinion_count, parent.reply_count

    def test_delete_top_level_and_reply_once(self):
        top = self.post("Top")
        reply = self.post("Reply", parent=top)
        self.assertEqual(self.counts(top), (1, 1))
        self.delete(reply)
        self.delete(reply)
        self.assertEqual(self.counts(top), (1, 0))
        self.delete(top)
        self.delete(top)
        self.assertEqual(self.counts(top), (0, 0))

    def test_moderated_then_deleted_counts_once(self):
        top = self.post("Top")
        moderate_opinion(top.pk)
        moderate_opinion(top.pk)
        self.assertEqual(self.counts(top), (0, 0))
        Debate.objects.filter(pk=self.debate.pk).update(opinion_count=5)
        self.delete(top)
        self.assertEqual(self.counts(top), (5, 0))

    def test_withdrawal_hides_only_visible_posts(self):
        parent = self.post("Other", client=self.other)
        self.post("Mine A")
        moderate_opinion(self.post("Mine B").pk)
        self.post("Mine reply", parent=parent)
        self.assertEqual(self.counts(parent), (2, 1))
        withdraw_account(self.member.pk)
        self.assertEqual(self.counts(parent), (1, 0))

    def test_never_below_zero(self):
        top = self.post("Top")
        Debate.objects.filter(pk=self.debate.pk).update(opinion_count=0)
        hide_counts([top])
        self.assertEqual(self.counts(top), (0, 0))

    def test_list_card_matches_result_stats(self):
        self.post("Keep", client=self.other)
        self.delete(self.post("Gone"))
        card = next(d for d in APIClient().get(reverse("debate-list")).json()["data"]["debates"]
                    if d["id"] == str(self.debate.pk))
        self.assertEqual(card["opinionCount"], save_debate_statistics(self.debate).opinion_count)
        self.assertEqual(card["opinionCount"], 1)
