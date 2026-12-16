from django.contrib.auth.models import AnonymousUser
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission

from debates.api_contract import ContractError

from .models import DataClient
from .services import client_for_key

HEADER = "HTTP_X_API_KEY"


class DataApiKeyAuthentication(BaseAuthentication):
    """기업 고객용 API 키(X-Api-Key). 회원 로그인과 섞이지 않게 request.auth에 고객을 둔다."""

    def authenticate(self, request):
        raw = request.META.get(HEADER)
        if not raw:
            return None
        client = client_for_key(raw.strip())
        if client is None:
            raise ContractError(401, "UNAUTHORIZED", "API 키가 올바르지 않아요.")
        return AnonymousUser(), client

    def authenticate_header(self, request):
        return "X-Api-Key"


class IsDataClient(BasePermission):
    def has_permission(self, request, view):
        client = request.auth
        if not isinstance(client, DataClient):
            raise ContractError(401, "UNAUTHORIZED", "X-Api-Key 헤더에 API 키를 넣어 주세요.")
        if client.status != DataClient.Status.ACTIVE:
            raise ContractError(403, "CLIENT_SUSPENDED", "이용이 중지된 고객이에요.")
        return True
