from datetime import timedelta

from common.validation import validate_data
from django.utils import timezone
from rest_framework import serializers

from .models import JournalEntry
from .services import SOURCES


class TradeFiltersSerializer(serializers.Serializer):
    source = serializers.ChoiceField(choices=tuple(SOURCES), default="TERMINAL")
    date_from = serializers.DateField(required=False)
    date_to = serializers.DateField(required=False)
    account_id = serializers.IntegerField(required=False, min_value=1)
    strategy_id = serializers.IntegerField(required=False, min_value=1)
    instrument_id = serializers.IntegerField(required=False, min_value=1)
    search = serializers.CharField(required=False, allow_blank=True, max_length=100)
    reviewed = serializers.ChoiceField(choices=["all", "reviewed", "unreviewed"], default="all")

    def validate(self, attrs):
        today = timezone.localdate()
        attrs.setdefault("date_to", today)
        if "date_from" not in attrs:
            attrs["date_from"] = attrs["date_to"] - timedelta(days=min(29, attrs["date_to"].toordinal() - 1))
        if attrs["date_from"] > attrs["date_to"]:
            raise serializers.ValidationError("The start date must be before the end date.")
        if (attrs["date_to"] - attrs["date_from"]).days > 3660:
            raise serializers.ValidationError("Select a date range of at most ten years.")
        if attrs["source"] == "TERMINAL" and "strategy_id" in attrs:
            raise serializers.ValidationError("Terminal trades do not have a strategy.")
        return attrs


def request_filters(request):
    serializer = TradeFiltersSerializer(data=request.query_params.dict())
    return validate_data(serializer)


class JournalEntrySerializer(serializers.ModelSerializer):
    notes = serializers.CharField(required=False, allow_blank=True, max_length=12000)
    lessons_learned = serializers.CharField(required=False, allow_blank=True, max_length=6000)
    mistake_tags = serializers.ListField(child=serializers.CharField(max_length=60), max_length=12, required=False)
    execution_quality = serializers.IntegerField(min_value=1, max_value=5, allow_null=True, required=False)

    class Meta:
        model = JournalEntry
        fields = ["id", "source", "terminal_trade", "paper_trade", "live_trade", "title", "notes",
                  "mistake_tags", "lessons_learned", "execution_quality", "created_at", "updated_at"]
        read_only_fields = ["id", "created_at", "updated_at"]

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        request = self.context.get("request")
        if request:
            for source in SOURCES.values():
                self.fields[source["review"]].queryset = source["model"].objects.filter(**{source["owner"]: request.user})

    def validate(self, attrs):
        if self.instance:
            for field in ("source", "terminal_trade", "paper_trade", "live_trade"):
                if field in attrs and attrs[field] != getattr(self.instance, field):
                    raise serializers.ValidationError("A saved review cannot be moved to another execution source or trade.")
        source = attrs.get("source", getattr(self.instance, "source", None))
        relation = SOURCES[source]["review"]
        attached = [field for field in ("terminal_trade", "paper_trade", "live_trade")
                    if attrs.get(field, getattr(self.instance, field, None))]
        if attached != [relation]:
            raise serializers.ValidationError("Attach exactly one completed trade from the selected source.")
        if "mistake_tags" in attrs:
            attrs["mistake_tags"] = list(dict.fromkeys(tag.strip() for tag in attrs["mistake_tags"] if tag.strip()))
        return attrs
