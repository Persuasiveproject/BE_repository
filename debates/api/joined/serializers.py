from rest_framework import serializers

from debates.listing import debate_list_item


class JoinedDebateSerializer(serializers.BaseSerializer):
    def to_representation(self, participant):
        debate = participant.debate
        data = debate_list_item(debate, self.context["as_of"])
        if debate.space_id is not None:
            data["spaceId"] = str(debate.space_id)
        return data
