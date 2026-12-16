from collections import Counter

from django.db.models import F
from django.db.models.functions import Greatest

from debates.models import Debate

from .models import Opinion


def hide_counts(opinions):
    """방금 VISIBLE에서 벗어난 글만 넘긴다. opinion_count/reply_count를 그만큼 줄인다."""
    debates = Counter(o.debate_id for o in opinions if o.parent_id is None)
    parents = Counter(o.parent_id for o in opinions if o.parent_id is not None)
    for pk, n in debates.items():
        Debate.objects.filter(pk=pk).update(opinion_count=Greatest(F("opinion_count") - n, 0))
    for pk, n in parents.items():
        Opinion.objects.filter(pk=pk).update(reply_count=Greatest(F("reply_count") - n, 0))
