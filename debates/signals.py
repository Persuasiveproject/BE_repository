from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver

from engagement.notifications import notify_debate_canceled

from .models import Debate, DebateImage


@receiver(post_save, sender=Debate)
def notify_after_debate_cancellation(sender, instance, created, raw, update_fields, **kwargs):
    if not raw and not created and instance.status == Debate.Status.CANCELED and (
        update_fields is None or {"status", "canceled_at"} <= update_fields
    ) and instance.canceled_at is not None:
        # The cancellation service holds the debate lock and commits this with the refund.
        notify_debate_canceled(instance)

@receiver(post_delete, sender=DebateImage)
def remove_image_objects(sender, instance, **kwargs):
    from debates.api.assets.storage import delete_objects
    if (instance.storage_key or "").startswith(f"debates/{instance.debate_id}/"):
        transaction.on_commit(lambda: delete_objects(instance.storage_key), robust=True)
