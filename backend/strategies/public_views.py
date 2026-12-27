from copy import deepcopy

from django.db import transaction
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from .models import Strategy
from .serializers import StrategyDetailSerializer
from .services import StrategySnapshotService
from .snapshots import public_configuration


class SharedStrategyView(APIView):
    authentication_classes = []
    permission_classes = [AllowAny]

    def get(self, request, pk):
        strategy = get_object_or_404(Strategy.objects.filter(visibility="PUBLIC"), pk=pk)
        snapshot = public_configuration(StrategySnapshotService._serialize_strategy(strategy))
        response = Response({"configuration": snapshot, "updated_at": strategy.updated_at})
        response["Cache-Control"] = "no-store"
        response["X-Robots-Tag"] = "noindex, nofollow"
        return response


class SharedStrategyCloneView(APIView):
    permission_classes = [IsAuthenticated]

    @transaction.atomic
    def post(self, request, pk):
        from commercial.usage import require_inventory_capacity

        source = get_object_or_404(Strategy.objects.filter(visibility="PUBLIC"), pk=pk)
        require_inventory_capacity(request.user, strategies=1)
        cloned = Strategy.objects.create(
            user=request.user,
            name=f"{source.name[:235]} (Cloned)",
            description=source.description,
            strategy_type=source.strategy_type,
            market_type=source.market_type,
            exchange=source.exchange,
            instrument_type=source.instrument_type,
            visibility="PRIVATE",
            status="DRAFT",
            paper_trading_enabled=True,
            live_trading_enabled=False,
            definition=deepcopy(source.definition),
        )
        return Response(StrategyDetailSerializer(cloned, context={"request": request}).data, status=status.HTTP_201_CREATED)
