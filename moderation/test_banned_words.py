from django.test import TestCase

from accounts.models import APIIdempotencyRecord
from debates.test_b_api import DebateBFixture
from discussions.models import Opinion
from moderation.checks import require_no_banned_words
from moderation.models import BannedWord


MESSAGE = "금지 표현이 포함되어 있어요. 수정해주세요"


class BannedWordPostTests(DebateBFixture, TestCase):
    def setUp(self):
        super().setUp()
        BannedWord.objects.create(word="Secret Word")
        BannedWord.objects.create(word="maskonly", level=BannedWord.Level.MASK)
        self.assertEqual(self.join().status_code, 201)

    def snapshot(self):
        self.debate.refresh_from_db()
        return (
            Opinion.objects.count(), self.debate.opinion_count,
            list(Opinion.objects.order_by("id").values_list("reply_count", flat=True)),
            APIIdempotencyRecord.objects.count(),
        )

    def assert_blocked(self, response):
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json(), {"error": {"code": "BANNED_WORD", "message": MESSAGE}})
        text = response.content.decode().lower()
        self.assertNotIn("secret", text)

    def test_blocks_banned_word_without_side_effects(self):
        before = self.snapshot()

        for index, content in enumerate((
            "this has a secret word inside",
            "SECRET WORD",
            "sec ret\nwo\trd",
        )):
            self.assert_blocked(self.write(f"bad-{index}", content))

        self.assertEqual(self.snapshot(), before)

    def test_mask_word_and_clean_text_pass(self):
        response = self.write("mask", "maskonly is fine for now")
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.write("clean", "A normal reason").status_code, 201)
        self.debate.refresh_from_db()
        self.assertEqual(self.debate.opinion_count, 2)

    def test_reply_is_checked(self):
        parent = self.write("parent", "Root reason").json()["data"]["postId"]
        before = self.snapshot()

        self.assert_blocked(self.write("reply", "a secretword reply", parentId=parent))

        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.write("reply-ok", "fine reply", parentId=parent).status_code, 201)


class RequireNoBannedWordsTests(TestCase):
    def test_skips_empty_values_and_blank_words(self):
        BannedWord.objects.create(word="   ")

        require_no_banned_words(None, "", "anything")

    def test_checks_every_text(self):
        BannedWord.objects.create(word="바보")

        with self.assertRaises(Exception) as raised:
            require_no_banned_words("제목은 괜찮음", "내용에 바 보 포함")
        self.assertEqual(raised.exception.error["code"], "BANNED_WORD")


class BoundaryAwareMatchTests(TestCase):
    def test_spaced_out_word_is_blocked_but_neighbouring_words_are_not(self):
        BannedWord.objects.get_or_create(word="씨발")
        for text in ("씨발", "아 씨발놈아", "씨 발", "씨  발 진짜"):
            with self.assertRaises(Exception, msg=text):
                require_no_banned_words(text)
        for text in ("김씨 발언이 문제였다", "박씨 발표를 들었다", "A씨 발견"):
            require_no_banned_words(text)


class SeededWordListTests(TestCase):
    def test_seed_list_blocks_common_profanity_and_passes_normal_debate_text(self):
        self.assertGreater(BannedWord.objects.count(), 300)
        for text in ("이런 병신 같은 주장", "개새끼야", "ㅅㅂ 진짜", "존나 웃기네"):
            with self.assertRaises(Exception, msg=text):
                require_no_banned_words(text)
        for text in (
            "시발점부터 다시 살펴보면 좋겠어요.", "자위대 해외 파병은 신중해야 합니다.", "유모차를 끌고 지하철 타기 어렵습니다.",
            "보지 않고 판단하기는 어렵습니다.", "참여하고자 하는 사람에게 기회를 줘야 해요.", "애자일 방식으로 프로젝트를 진행했어요.",
            "몰카 범죄 처벌을 강화해야 한다고 봐요.", "노모를 모시는 가정에 지원이 필요합니다.", "김씨 발언은 사실과 달랐어요.",
        ):
            require_no_banned_words(text)
