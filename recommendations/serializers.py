from rest_framework import serializers


class RecommendationSerializer(serializers.Serializer):
    id = serializers.UUIDField()
    deckId = serializers.UUIDField(source="deck_id")
    action = serializers.CharField()
    cardName = serializers.CharField(source="card_name")
    inclusionRate = serializers.DecimalField(
        source="inclusion_rate", max_digits=5, decimal_places=1, coerce_to_string=False, allow_null=True
    )
    synergy = serializers.FloatField(allow_null=True)
    score = serializers.FloatField(allow_null=True)
    role = serializers.CharField(allow_null=True)
    sourceType = serializers.CharField(source="source_type", allow_null=True)
    sourceDeckId = serializers.UUIDField(source="source_deck_id", allow_null=True)
    sourceDeckName = serializers.CharField(source="source_deck_name", allow_null=True)
    pairId = serializers.UUIDField(source="pair_id", allow_null=True)
    status = serializers.CharField()
    appliedAt = serializers.DateTimeField(source="applied_at", allow_null=True)
    createdAt = serializers.DateTimeField(source="created_at")


class CardFitSerializer(serializers.Serializer):
    deckId = serializers.UUIDField(source="deck_id")
    deckName = serializers.CharField(source="deck_name")
    commanderName = serializers.CharField(source="commander_name")
    inclusionRate = serializers.DecimalField(
        source="inclusion_rate", max_digits=5, decimal_places=1, coerce_to_string=False
    )
    synergy = serializers.FloatField(allow_null=True)
    score = serializers.FloatField()
    edhrecUrl = serializers.CharField(source="edhrec_url")


class BinderCardFitSerializer(serializers.Serializer):
    cardName = serializers.CharField(source="card_name")
    deckId = serializers.UUIDField(source="deck_id")
    deckName = serializers.CharField(source="deck_name")
    commanderName = serializers.CharField(source="commander_name")
    inclusionRate = serializers.DecimalField(
        source="inclusion_rate", max_digits=5, decimal_places=1, coerce_to_string=False
    )
    synergy = serializers.FloatField(allow_null=True)
    score = serializers.FloatField()
    edhrecUrl = serializers.CharField(source="edhrec_url")
