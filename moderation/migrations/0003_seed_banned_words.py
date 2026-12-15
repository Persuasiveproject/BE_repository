"""금지 표현 기본 목록을 채운다. 출처와 선별 기준은 moderation/data/banned_words_ko.txt 머리말에 있다."""
from pathlib import Path

from django.db import migrations

WORDS_FILE = Path(__file__).resolve().parent.parent / "data" / "banned_words_ko.txt"


def load_words():
    lines = WORDS_FILE.read_text(encoding="utf-8").splitlines()
    return sorted({line.strip() for line in lines if line.strip() and not line.startswith("#")})


def forwards(apps, schema_editor):
    BannedWord = apps.get_model("moderation", "BannedWord")
    # 운영자가 관리자 화면에서 이미 넣은 단어는 그대로 둔다.
    BannedWord.objects.bulk_create([BannedWord(word=word, level="BLOCK") for word in load_words()], ignore_conflicts=True)


def backwards(apps, schema_editor):
    BannedWord = apps.get_model("moderation", "BannedWord")
    BannedWord.objects.filter(word__in=load_words()).delete()


class Migration(migrations.Migration):
    dependencies = [("moderation", "0002_report_debate_report_reference_report_target_type_and_more")]
    operations = [migrations.RunPython(forwards, backwards)]
