from debates.api_contract import MAX_ID, ContractError, ContractResponseMixin


class SpaceContractMixin(ContractResponseMixin):
    def initial(self, request, *args, **kwargs):
        super().initial(request, *args, **kwargs)
        for key in ("space_id", "member_id", "invite_id"):
            if key in kwargs and not 1 <= kwargs[key] <= MAX_ID:
                raise ContractError(400, "VALIDATION_ERROR", "Use a valid resource ID.")


def validated_input(serializer, code="VALIDATION_ERROR", message="Check the request fields."):
    if not serializer.is_valid():
        raise ContractError(400, code, message, details=serializer.errors)
    return serializer.validated_data
