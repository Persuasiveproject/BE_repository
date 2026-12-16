from rest_framework.generics import ListAPIView
from rest_framework.response import Response

from debates.api.joined.views import DebateCursorPagination
from debates.api_contract import ContractError, ContractResponseMixin, IsActiveMember
from debates.models import Category, Debate
from moderation.checks import require_no_banned_words

from .serializers import DraftSummarySerializer


def validated_draft(payload):
    if not payload.is_valid():
        raise ContractError(400, "DRAFT_INVALID", "Check the draft fields.", details=payload.errors)
    data = payload.validated_data
    draft = payload.instance
    require_no_banned_words(
        data.get("title", draft.title if draft is not None else None),
        data.get("content", draft.content if draft is not None else None),
    )
    return data


def active_category(category_id):
    category = Category.objects.filter(pk=category_id, is_active=True).first()
    if category is None:
        raise ContractError(404, "CATEGORY_NOT_FOUND", "The category was not found.")
    return category



class DraftCursorPagination(DebateCursorPagination):
    invalid_cursor_code = "CURSOR_INVALID"

    def get_paginated_response(self, data):
        page = super().get_paginated_response(data)
        return Response({"data": {"drafts": data}, "meta": page.data["meta"]},
                        headers={"Cache-Control": "private, no-store"})


class SavedDraftListView(ContractResponseMixin, ListAPIView):
    permission_classes = [IsActiveMember]
    serializer_class = DraftSummarySerializer
    pagination_class = DraftCursorPagination

    def get_queryset(self):
        return Debate.objects.filter(
            creator=self.request.user, status=Debate.Status.DRAFT,
        ).select_related("category").only("id", "title", "created_at", "category__name")
