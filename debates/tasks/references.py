import logging

from celery import shared_task
from django.conf import settings
from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from debates.api.references import safety
from debates.models import Debate
from discussions.models import OpinionReference

logger = logging.getLogger(__name__)


def _enabled():
    return settings.SAFE_BROWSING_ENABLED and settings.SAFE_BROWSING_API_KEY


def _check(targets):
    """targets: [(id, url)]. Records SAFE/UNSAFE; on lookup failure leaves rows for a retry."""
    if not targets:
        return 0
    try:
        unsafe = safety.lookup_unsafe(sorted({url for _, url in targets}))
    except Exception:
        # Leave every row as it was; the next run retries the same links.
        logger.warning("Safe Browsing lookup failed for %d links", len(targets), exc_info=True)
        return 0

    now = timezone.now()
    updated = 0
    for reference_id, url in targets:
        status = OpinionReference.SafetyStatus.UNSAFE if url in unsafe else OpinionReference.SafetyStatus.SAFE
        # Matching the url skips links replaced through #39 while the lookup ran.
        updated += OpinionReference.objects.filter(pk=reference_id, url=url).update(
            safe_browsing_status=status, checked_at=now,
        )
    return updated


@shared_task(name="debates.tasks.check_references")
def check_references():
    if not _enabled():
        return 0
    # Expired links are rechecked only while the debate is open; closed debates recheck on #41 GET.
    stale = Q(checked_at__isnull=True) | Q(
        checked_at__lt=timezone.now() - safety.REFERENCE_CHECK_TTL, opinion__debate__status=Debate.Status.OPEN,
    )
    return _check(list(
        OpinionReference.objects.filter(stale).order_by("id").values_list("id", "url")[:safety.LOOKUP_LIMIT]
    ))


@shared_task(name="debates.tasks.check_reference_ids")
def check_reference_ids(ids):
    if not _enabled():
        return 0
    return _check(list(
        OpinionReference.objects.filter(pk__in=ids, checked_at__isnull=True)
        .order_by("id").values_list("id", "url")[:safety.LOOKUP_LIMIT]
    ))


def schedule_check(ids):
    """Check new links right after commit; a failed enqueue is retried by the beat within a minute."""
    if ids and _enabled():
        transaction.on_commit(lambda: check_reference_ids.delay(ids), robust=True)
