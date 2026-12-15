from rest_framework import serializers

from debates.api_contract import MAX_ID
from debates.models import Debate
from debates.serializers import utc

# 2026-12-02 PM 결정: 설명은 간단토론 250자, 끝장토론 1,000자까지.
CONTENT_LIMITS = {Debate.Type.QUICK: 250, Debate.Type.ENDLESS: 1000}


PUBLIC_DEBATE_TYPES = (
    (Debate.Type.ENDLESS, Debate.Type.ENDLESS.label),
    (Debate.Type.QUICK, Debate.Type.QUICK.label),
)


class DraftInput(serializers.Serializer):
    categoryId = serializers.RegexField(r"\A[1-9][0-9]{0,18}\Z", trim_whitespace=False)
    kind = serializers.ChoiceField(choices=PUBLIC_DEBATE_TYPES)
    title = serializers.CharField(max_length=100, trim_whitespace=False)
    content = serializers.CharField(trim_whitespace=False)
    durationMinutes = serializers.IntegerField(
        min_value=5, max_value=15, required=False, allow_null=True,
    )

    def validate_categoryId(self, value):
        if not isinstance(self.initial_data["categoryId"], str) or int(value) > MAX_ID:
            raise serializers.ValidationError("Use a positive 64-bit ID as a decimal string.")
        return int(value)

    def validate_title(self, value):
        if not isinstance(self.initial_data["title"], str):
            raise serializers.ValidationError("Use a string.")
        return self._not_whitespace(value)

    def validate_content(self, value):
        if not isinstance(self.initial_data["content"], str):
            raise serializers.ValidationError("Use a string.")
        return self._not_whitespace(value)

    def validate_durationMinutes(self, value):
        raw = self.initial_data["durationMinutes"]
        if raw is not None and type(raw) is not int:
            raise serializers.ValidationError("Use an integer.")
        return value

    def validate(self, attrs):
        # On PATCH, omitted kind/durationMinutes keep the draft's current values.
        draft = self.instance
        kind = attrs.get("kind", draft.type if draft else None)
        duration = attrs.get("durationMinutes", draft.duration_minutes if draft else None)
        if kind == Debate.Type.QUICK and duration is None:
            raise serializers.ValidationError({"durationMinutes": ["Required for QUICK debates."]})
        if kind == Debate.Type.ENDLESS and duration is not None:
            raise serializers.ValidationError({"durationMinutes": ["Must be null for ENDLESS debates."]})
        # 방식을 바꾸는 PATCH도 기존 설명 길이를 새 방식 기준으로 다시 본다.
        content = attrs.get("content", draft.content if draft else "")
        limit = CONTENT_LIMITS.get(kind)
        if limit is not None and len(content) > limit:
            raise serializers.ValidationError({"content": [f"Use at most {limit} characters for {kind} debates."]})
        return attrs

    @staticmethod
    def _not_whitespace(value):
        if not value.strip():
            raise serializers.ValidationError("This field may not be blank.")
        return value


class SpaceDraftInput(DraftInput):
    kind = serializers.ChoiceField(choices=Debate.Type.choices)
    durationMinutes = serializers.IntegerField(
        min_value=5, max_value=10080, required=False, allow_null=True,
    )
    identityMode = serializers.ChoiceField(
        choices=Debate.IdentityMode.choices, required=False,
    )
    resultVisibility = serializers.ChoiceField(
        choices=Debate.ResultVisibility.choices, required=False,
    )

    def validate(self, attrs):
        draft = self.instance
        kind = attrs.get("kind", draft.type if draft else None)
        duration = attrs.get("durationMinutes", draft.duration_minutes if draft else None)
        if kind == Debate.Type.QUICK:
            if duration is None:
                raise serializers.ValidationError({"durationMinutes": ["Required for QUICK debates."]})
            if not 5 <= duration <= 15:
                raise serializers.ValidationError({"durationMinutes": ["Must be between 5 and 15 for QUICK debates."]})
        elif kind == Debate.Type.CUSTOM:
            if duration is None:
                raise serializers.ValidationError({"durationMinutes": ["Required for CUSTOM debates."]})
            if not 5 <= duration <= 10080:
                raise serializers.ValidationError({"durationMinutes": ["Must be between 5 and 10080 for CUSTOM debates."]})
        elif kind == Debate.Type.ENDLESS and duration is not None:
            raise serializers.ValidationError({"durationMinutes": ["Must be null for ENDLESS debates."]})
        return attrs


def draft_data(debate):
    data = {
        "debateId": str(debate.pk),
        "kind": debate.type,
        "title": debate.title,
        "status": debate.status,
        "createdAt": utc(debate.created_at),
        "categoryId": str(debate.category_id),
        "content": debate.content,
        "durationMinutes": debate.duration_minutes,
    }
    if debate.space_id is not None:
        data["spaceId"] = str(debate.space_id)
        data["identityMode"] = debate.identity_mode
        data["resultVisibility"] = debate.result_visibility
    return data
