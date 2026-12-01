from django.db import transaction
from django.db.models import F
from rest_framework.response import Response
from rest_framework.views import APIView

from debates.api.writes import IdempotentWrite, lock_debate_for_write
from debates.api_contract import ContractError, ContractResponseMixin, IsActiveMember
from debates.models import Debate, DebateParticipant
from debates.stance_checks import require_before_deadline, require_open_debate
from spaces.access import require_debate_access

from .serializers import JoinDebateInput, participation_data


class JoinDebateView(ContractResponseMixin, APIView):
    permission_classes = [IsActiveMember]

    @transaction.atomic
    def post(self, request, debate_id):
        payload = JoinDebateInput(data=request.data)
        payload.is_valid(raise_exception=True)
        write = IdempotentWrite(request, payload.validated_data)
        debate = lock_debate_for_write(debate_id, request.user.pk)
        require_debate_access(request.user, debate)
        if (saved := write.replay()) is not None:
            return Response(saved[0], status=saved[1])

        # Demo policy: ACTIVE members may join without identity verification.
        # See docs/api25-demo-participation.md for scope and the spec override.
        require_open_debate(debate)
        participants = DebateParticipant.objects.filter(debate=debate)
        if participants.filter(user=request.user).exists():
            raise ContractError(409, "ALREADY_PARTICIPATING", "You already joined this debate.")

        last_number = participants.order_by("-anonymous_no").values_list("anonymous_no", flat=True).first()
        require_before_deadline(debate)
        stance = payload.validated_data["stance"]
        participant = participants.create(
            debate=debate, user=request.user, anonymous_no=(last_number or 0) + 1,
            initial_stance=stance, current_stance=stance,
        )
        Debate.objects.filter(pk=debate.pk).update(participant_count=F("participant_count") + 1)
        response = {"data": participation_data(participant)}
        write.save(response, 201)
        return Response(response, status=201)
