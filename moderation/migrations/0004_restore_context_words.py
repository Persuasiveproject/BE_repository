"""말뭉치 오탐 때문에 빠졌던 단어(시발, 보지, 고자 등)를 다시 막는다.

정상 낱말(시발점, 후보지, 강조하고자 …)은 moderation/safe_contexts.py의 예외 문맥으로 걸러낸다.
"""
from django.db import migrations

WORDS = ["고자", "미친", "보지", "시발", "염병", "자지", "졸라"]


def forwards(apps, schema_editor):
    BannedWord = apps.get_model("moderation", "BannedWord")
    BannedWord.objects.bulk_create([BannedWord(word=word, level="BLOCK") for word in WORDS], ignore_conflicts=True)


def backwards(apps, schema_editor):
    apps.get_model("moderation", "BannedWord").objects.filter(word__in=WORDS).delete()


class Migration(migrations.Migration):
    dependencies = [("moderation", "0003_seed_banned_words")]
    operations = [migrations.RunPython(forwards, backwards)]
