from django.db import migrations
from django.db.models import Count, F, OuterRef, Subquery
from django.db.models.functions import Coalesce


def recount(apps, schema_editor):
    Debate = apps.get_model("debates", "Debate")
    Opinion = apps.get_model("discussions", "Opinion")
    visible = Opinion.objects.filter(status="VISIBLE").order_by().values("status")
    Debate.objects.update(opinion_count=Coalesce(Subquery(
        visible.filter(parent__isnull=True, debate_id=OuterRef("pk"), participant__debate_id=OuterRef("pk"))
        .annotate(n=Count("id")).values("n")[:1]
    ), 0))
    Opinion.objects.update(reply_count=Coalesce(Subquery(
        visible.filter(parent_id=OuterRef("pk"), participant__debate_id=F("debate_id")).annotate(n=Count("id")).values("n")[:1]
    ), 0))


class Migration(migrations.Migration):
    dependencies = [
        ("discussions", "0005_merge_ai_issue_maps_summary"),
        ("debates", "0006_c_summary_state"),
    ]

    operations = [migrations.RunPython(recount, migrations.RunPython.noop)]
