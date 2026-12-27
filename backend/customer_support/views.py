import logging
from typing import Any, cast

from commercial.usage import reject_request
from common.pagination import StandardPagination
from django.db import transaction
from rest_framework import viewsets
from rest_framework.decorators import action
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.throttling import AnonRateThrottle, UserRateThrottle
from rest_framework.views import APIView

from .integrations import require_form_verification
from .models import Reply, Ticket
from .serializers import ReplyInput, TicketSerializer
from .services import queue_ticket_acknowledgement


class EnquiryView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [AnonRateThrottle]
    def post(self, request):
        require_form_verification(request.data.get("turnstile_token"), request, "enquiry")
        serializer = TicketSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            ticket = cast(Ticket, serializer.save())
            queue_ticket_acknowledgement(ticket)
        return Response({"id": ticket.pk, "status": ticket.status, "message": "Your request has been received."}, status=201)


class TicketViewSet(viewsets.ReadOnlyModelViewSet):
    serializer_class = TicketSerializer
    permission_classes = [IsAuthenticated]
    throttle_classes = [UserRateThrottle]
    pagination_class = StandardPagination

    def get_serializer_class(self) -> Any:
        if self.action == 'list':
            from .serializers import TicketListSerializer
            return TicketListSerializer
        return TicketSerializer

    def get_queryset(self) -> Any:
        qs = Ticket.objects.filter(user=self.request.user).order_by('-updated_at', '-pk')
        if self.action == 'list':
            return qs.defer('body')
        if self.action == 'retrieve':
            return qs.prefetch_related('replies')
        return qs
    def create(self, request):
        serializer = self.get_serializer(data={**request.data, "email": request.user.email})
        serializer.is_valid(raise_exception=True)
        with transaction.atomic():
            ticket = serializer.save(user=request.user)
            queue_ticket_acknowledgement(ticket)
        return Response(self.get_serializer(ticket).data, status=201)
    @action(detail=True, methods=["post"])
    @transaction.atomic
    def reply(self, request, pk=None):
        ticket = self.get_object()
        serializer = ReplyInput(data=request.data)
        serializer.is_valid(raise_exception=True)
        Reply.objects.create(ticket=ticket, author=request.user, body=serializer.validated_data["body"])
        ticket.status = "awaiting_support"
        ticket.save(update_fields=["status", "updated_at"])
        return Response(self.get_serializer(ticket).data)


class ClientErrorThrottle(AnonRateThrottle):
    rate = "60/hour"
    scope = "client-errors"


class ClientErrorView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]
    throttle_classes = [ClientErrorThrottle]

    def post(self, request):
        category = request.data.get("category")
        if set(request.data) != {"category"} or not isinstance(category, str) or category not in {"render_failure", "app_failure", "load_failure"}:
            reject_request("invalid_report", "Only content-free application error categories are accepted.")
        logging.getLogger(__name__).error("Client application error category=%s", category)
        return Response({"received": True})
