from rest_framework import serializers
from django.core.exceptions import ValidationError as DjangoValidationError
from django.utils import timezone
from .charge_rates import validate_market_rates

from .models import BrokerAPILog, BrokerChargeProfile, BrokerCredential, BrokerFundsSnapshot, BrokerSession


class BrokerCredentialSerializer(serializers.ModelSerializer):
    session_valid = serializers.SerializerMethodField()
    session_expires_at = serializers.SerializerMethodField()

    class Meta:
        model = BrokerCredential
        fields = [
            "id", "broker_name", "label", "client_id", "permissions",
            "is_active", "is_verified", "last_verified_at",
            "session_valid", "session_expires_at",
            "created_at", "updated_at",
        ]
        read_only_fields = fields

    @staticmethod
    def _latest_valid_session(obj: BrokerCredential) -> BrokerSession | None:
        sessions = [s for s in obj.sessions.all() if s.is_valid]
        if not sessions:
            return None
        return max(sessions, key=lambda s: s.token_expiry)

    def get_session_expires_at(self, obj: BrokerCredential):
        session = self._latest_valid_session(obj)
        return session.token_expiry if session is not None else None

    def get_session_valid(self, obj: BrokerCredential) -> bool:
        session = self._latest_valid_session(obj)
        return bool(session is not None and session.token_expiry > timezone.now())


class BrokerConfigurationSerializer(serializers.Serializer):
    broker_name = serializers.CharField(max_length=20)

    def validate(self, attrs):
        from .registry import get_broker_adapter_class
        attrs["broker_name"] = attrs["broker_name"].upper()
        try:
            adapter_class = get_broker_adapter_class(attrs["broker_name"])
        except ValueError as exc:
            raise serializers.ValidationError({"broker_name": "This broker is not supported yet."}) from exc
        configuration = adapter_class.configuration_serializer(data=self.initial_data)
        configuration.is_valid(raise_exception=True)
        return {**attrs, **configuration.validated_data}


class BrokerSessionSerializer(serializers.ModelSerializer):
    broker_name = serializers.CharField(source="credential.broker_name", read_only=True)

    class Meta:
        model = BrokerSession
        fields = [
            "id",
            "credential",
            "broker_name",
            "token_expiry",
            "is_valid",
            "last_used_at",
            "created_at",
        ]
        read_only_fields = fields




class BrokerAPILogSerializer(serializers.ModelSerializer):
    broker_name = serializers.CharField(source="credential.broker_name", read_only=True)

    class Meta:
        model = BrokerAPILog
        fields = [
            "id",
            "broker_name",
            "endpoint",
            "request_data",
            "response_data",
            "status_code",
            "latency_ms",
            "error_message",
            "created_at",
        ]
        read_only_fields = fields


class BrokerAPILogListSerializer(BrokerAPILogSerializer):
    class Meta(BrokerAPILogSerializer.Meta):
        fields = ('id', 'broker_name', 'endpoint', 'status_code', 'latency_ms', 'error_message', 'created_at')


class BrokerFundsSnapshotSerializer(serializers.ModelSerializer):
    broker_name = serializers.CharField(source="credential.broker_name", read_only=True)
    broker_label = serializers.CharField(source="credential.label", read_only=True)

    class Meta:
        model = BrokerFundsSnapshot
        fields = [
            "id",
            "credential",
            "broker_name",
            "broker_label",
            "cash_balance",
            "available_margin",
            "used_margin",
            "collateral",
            "withdrawable_balance",
            "net_equity",
            "realized_pnl",
            "unrealized_pnl",
            "raw_payload",
            "snapshot_time",
            "created_at",
        ]
        read_only_fields = fields


class BrokerChargeProfileSerializer(serializers.ModelSerializer):
    """Serializer for BrokerChargeProfile CRUD operations."""

    class Meta:
        model = BrokerChargeProfile
        fields = [
            'id', 'name',
            'brokerage_per_order', 'brokerage_pct', 'brokerage_cap',
            'stt_eq_delivery_pct', 'stt_eq_intraday_pct',
            'stt_futures_pct', 'stt_options_sell_pct',
            'ctt_futures_sell_pct', 'ctt_options_sell_pct',
            'exchange_txn_pct', 'exchange_txn_fo_pct',
            'sebi_turnover_pct', 'stamp_duty_pct', 'gst_pct', 'market_rates',
            'is_default', 'created_at', 'updated_at',
        ]
        read_only_fields = ['id', 'is_default', 'created_at', 'updated_at']

    def validate_name(self, value):
        """Ensure unique name per user."""
        user = self.context['request'].user
        qs = BrokerChargeProfile.objects.filter(user=user, name=value)
        if self.instance:
            qs = qs.exclude(pk=self.instance.pk)
        if qs.exists():
            raise serializers.ValidationError('A charge profile with this name already exists.')
        return value

    def validate_market_rates(self, value):
        try:
            validate_market_rates(value)
        except DjangoValidationError as exc:
            raise serializers.ValidationError(exc.messages) from exc
        return value

    def validate(self, attrs):
        for field, value in attrs.items():
            if field.endswith('_pct') or field in ('brokerage_per_order', 'brokerage_cap'):
                if value < 0:
                    raise serializers.ValidationError({field: 'Charges cannot be negative.'})
                if field.endswith('_pct') and value > 100:
                    raise serializers.ValidationError({field: 'A percentage cannot exceed 100.'})
        return attrs

    def create(self, validated_data):
        validated_data['user'] = self.context['request'].user
        return super().create(validated_data)
