"""휴대폰·카카오 가입을 본인 확인 완료로 인정한다(2026-12-02 PM 결정)."""
from importlib import import_module

from django.apps import apps
from django.contrib.auth.hashers import make_password
from django.test import TestCase

from accounts.api.phone import register_phone_user
from accounts.identity import require_verified_identity
from accounts.models import User, UserIdentityVerification
from accounts.registration import register_kakao_user
from debates.api_contract import ContractError

backfill = import_module("accounts.migrations.0008_signup_counts_as_identity")


class SignupCountsAsIdentityTests(TestCase):
    def test_kakao_signup_is_verified_without_identity_hash(self):
        user, created = register_kakao_user(provider_id="kakao-1", email=None, nickname="수달")
        self.assertTrue(created)
        row = UserIdentityVerification.objects.get(user=user)
        self.assertEqual((row.provider, row.status, row.identity_key_hash), ("KAKAO_SIGNUP", "VERIFIED", None))
        self.assertIsNotNone(row.verified_at)
        require_verified_identity(user.pk)

    def test_phone_signup_is_verified(self):
        user, created = register_phone_user(number="01011112222", nickname="고래")
        self.assertTrue(created)
        self.assertEqual(UserIdentityVerification.objects.get(user=user).provider, "PHONE_SIGNUP")
        require_verified_identity(user.pk)

    def test_second_login_keeps_single_record(self):
        user, _ = register_kakao_user(provider_id="kakao-2", email=None, nickname="여우")
        again, created = register_kakao_user(provider_id="kakao-2", email=None, nickname="여우")
        self.assertFalse(created)
        self.assertEqual(again.pk, user.pk)
        self.assertEqual(UserIdentityVerification.objects.filter(user=user).count(), 1)

    def test_account_without_phone_or_kakao_still_needs_identity(self):
        demo = User.objects.create(nickname="시연", email="demo@example.com", password=make_password("x"))
        with self.assertRaises(ContractError) as raised:
            require_verified_identity(demo.pk)
        self.assertEqual(raised.exception.error["code"], "IDENTITY_VERIFICATION_REQUIRED")

    def test_backfill_marks_existing_phone_and_kakao_members_only(self):
        kakao = User.objects.create(provider="KAKAO", provider_id="old-k", nickname="부엉", password=make_password(None))
        phone = User.objects.create(provider="PHONE", provider_id="old-p", nickname="판다", password=make_password(None))
        pending = User.objects.create(provider="PHONE", provider_id="old-q", nickname="펭귄", password=make_password(None))
        demo = User.objects.create(nickname="시연", email="d@example.com", password=make_password("x"))
        from django.utils import timezone
        UserIdentityVerification.objects.create(user=pending, provider="MOCK", request_id="r", status="PENDING",
                                                expires_at=timezone.now())
        backfill.forwards(apps, None)
        verified = set(UserIdentityVerification.objects.filter(status="VERIFIED").values_list("user_id", flat=True))
        self.assertEqual(verified, {kakao.pk, phone.pk, pending.pk})
        self.assertNotIn(demo.pk, verified)
        backfill.backwards(apps, None)
        self.assertFalse(UserIdentityVerification.objects.filter(status="VERIFIED").exists())
