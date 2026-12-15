from django.db import migrations
from django.utils import timezone


def retire_withdrawn_memberships(apps, schema_editor):
    alias = schema_editor.connection.alias
    members = apps.get_model("spaces", "SpaceMember").objects.using(alias)
    spaces = apps.get_model("spaces", "Space").objects.using(alias)
    withdrawn = members.filter(user__status="DELETED")
    now = timezone.now()

    former_owners = withdrawn.filter(status="ACTIVE", role="OWNER").values("space_id")
    remaining_owners = members.filter(status="ACTIVE", role="OWNER").exclude(user__status="DELETED").values("space_id")
    spaces.filter(status="ACTIVE", pk__in=former_owners).exclude(pk__in=remaining_owners).update(
        status="ARCHIVED", updated_at=now,
    )
    withdrawn.filter(status="ACTIVE").update(status="LEFT", display_name="", updated_at=now)
    withdrawn.exclude(display_name="").update(display_name="", updated_at=now)


class Migration(migrations.Migration):
    dependencies = [
        ("spaces", "0001_initial"),
    ]
    # Privacy cleanup is intentionally not reversed.
    operations = [migrations.RunPython(retire_withdrawn_memberships, migrations.RunPython.noop)]
