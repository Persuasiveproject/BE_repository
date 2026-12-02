"""기존 휴대폰·카카오 가입 회원도 본인 확인 완료로 기록한다(2026-12-02 PM 결정)."""
from django.db import migrations
from django.utils import timezone

PROVIDERS = ("PHONE", "KAKAO")


def forwards(apps, schema_editor):
    User = apps.get_model("accounts", "User")
    Verification = apps.get_model("accounts", "UserIdentityVerification")
    now = timezone.now()
    for user in User.objects.filter(provider__in=PROVIDERS).only("pk", "provider").iterator():
        if Verification.objects.filter(user_id=user.pk, status="VERIFIED").exists():
            continue
        Verification.objects.update_or_create(user_id=user.pk, defaults={
            "provider": f"{user.provider}_SIGNUP", "request_id": f"signup-{user.pk}", "status": "VERIFIED",
            "expires_at": now, "verified_at": now, "identity_key_hash": None, "failure_code": None,
        })


def backwards(apps, schema_editor):
    Verification = apps.get_model("accounts", "UserIdentityVerification")
    Verification.objects.filter(provider__in=[f"{p}_SIGNUP" for p in PROVIDERS]).delete()


class Migration(migrations.Migration):
    dependencies = [("accounts", "0007_verify_merge")]
    operations = [migrations.RunPython(forwards, backwards)]
