from django.conf import settings
from django.db import transaction
from django.db.models import Case, F, FloatField, When
from django.utils import timezone

from binder.models import BinderCard
from cards.models import Card
from cards.services import get_deck_role_counts
from commanders.models import CommanderCardStat
from commanders.services import get_edhrec_url, is_stale, sync_commander_card_stats
from decks.models import Deck, DeckCard

from .models import Recommendation

# No card-type field exists on DeckCard yet, so basics are excluded from
# removal candidates by name — a pragmatic v1 shortcut rather than a real
# type check.
BASIC_LAND_NAMES = {
    "Plains",
    "Island",
    "Swamp",
    "Mountain",
    "Forest",
    "Wastes",
    "Snow-Covered Plains",
    "Snow-Covered Island",
    "Snow-Covered Swamp",
    "Snow-Covered Mountain",
    "Snow-Covered Forest",
    "Snow-Covered Wastes",
}


def get_player_collection_card_names(player_id, exclude_deck_id=None) -> set[str]:
    """A player's collection = their binder + every card across their OTHER
    decks (per the product definition: binder + decks, excluding the deck
    being evaluated against itself)."""
    binder_names = set(BinderCard.objects.filter(player_id=player_id).values_list("card_name", flat=True))
    deck_cards = DeckCard.objects.filter(deck__owner_id=player_id)
    if exclude_deck_id:
        deck_cards = deck_cards.exclude(deck_id=exclude_deck_id)
    deck_names = set(deck_cards.values_list("card_name", flat=True))
    return binder_names | deck_names


def get_card_sources(player_id, card_names, exclude_deck_id=None) -> dict[str, dict]:
    """For each of the given card names, where in the player's collection it
    already exists — binder or another owned deck. Binder always wins over a
    deck: a binder card can be added for free, a card in another deck would
    have to be pulled from there first. Card names with no source in the
    collection (e.g. a role-gap add is only reachable via EDHREC data, not
    something actually owned) are simply absent from the result."""
    if not card_names:
        return {}

    deck_cards = DeckCard.objects.filter(deck__owner_id=player_id, card_name__in=card_names).select_related(
        "deck", "deck__commander"
    )
    if exclude_deck_id:
        deck_cards = deck_cards.exclude(deck_id=exclude_deck_id)

    sources: dict[str, dict] = {}
    for dc in deck_cards:
        sources.setdefault(
            dc.card_name,
            {
                "source_type": Recommendation.SourceType.DECK,
                "source_deck_id": dc.deck_id,
                "source_deck_name": dc.deck.name or dc.deck.commander.name,
            },
        )

    binder_names = set(
        BinderCard.objects.filter(player_id=player_id, card_name__in=card_names).values_list("card_name", flat=True)
    )
    for name in binder_names:
        sources[name] = {"source_type": Recommendation.SourceType.BINDER, "source_deck_id": None, "source_deck_name": None}

    return sources


def fit_score(inclusion_rate, synergy) -> float | None:
    """How much a commander wants a card: EDHREC inclusion rate (%) plus a
    weighted share of its synergy (%). Synergy is how much more often decks
    for THIS commander run the card than decks of the same colours in
    general, so it lifts commander-specific cards (Deflecting Palm for
    Queen Marchesa: 63.7% inclusion, +56.5% synergy) above generic staples
    (Sol Ring: 87.4%, -0.6%) and protects them from being cut. None when
    EDHREC doesn't list the card (no inclusion rate)."""
    if inclusion_rate is None:
        return None
    return round(float(inclusion_rate) + settings.RECOMMENDATION_SYNERGY_WEIGHT * (synergy or 0) * 100, 1)


def _scored(card_name, inclusion_rate, synergy) -> dict:
    """A candidate dict carrying EDHREC's synergy as a percentage (same unit
    as inclusion_rate) and the fit score used for thresholds and ranking."""
    return {
        "card_name": card_name,
        "inclusion_rate": inclusion_rate,
        "synergy": None if synergy is None else round(synergy * 100, 1),
        "score": fit_score(inclusion_rate, synergy),
    }


def _commander_stats(commander_id, card_names) -> list[dict]:
    return [
        _scored(name, rate, synergy)
        for name, rate, synergy in CommanderCardStat.objects.filter(
            commander_id=commander_id, card_name__in=card_names
        ).values_list("card_name", "inclusion_rate", "synergy")
    ]


def get_candidate_adds(deck_id, threshold: float | None = None) -> list[dict]:
    """Collection cards whose fit score for this deck's commander is at or
    above the threshold, best first."""
    threshold = settings.RECOMMENDATION_ADD_THRESHOLD if threshold is None else threshold
    deck = Deck.objects.get(pk=deck_id)
    collection_names = get_player_collection_card_names(deck.owner_id, exclude_deck_id=deck.id)
    deck_card_names = set(deck.cards.values_list("card_name", flat=True))
    candidate_names = collection_names - deck_card_names
    if not candidate_names:
        return []
    adds = [c for c in _commander_stats(deck.commander_id, candidate_names) if c["score"] >= threshold]
    return sorted(adds, key=lambda c: (-c["score"], c["card_name"]))


def get_candidate_removes(deck_id, threshold: float | None = None, exclude_basics: bool = True) -> list[dict]:
    """Cut candidates: deck cards whose fit score for this commander is at or
    below the threshold (weakest first — a high-synergy card is protected
    even at low inclusion), plus cards its page doesn't list at all
    (inclusion_rate=None). EDHREC only lists a commander's top couple of
    hundred cards (down to roughly 5% inclusion), so an unlisted card is
    played even less than anything it does list — the weakest fits, not
    unknowns. A cut the player has ignored stays ignored on regeneration
    (see generate_recommendations), which is how pet cards are kept.

    Unlisted cards are only flagged when the commander has EDHREC data at
    all — with no data, every card would look unlisted."""
    threshold = settings.RECOMMENDATION_REMOVE_THRESHOLD if threshold is None else threshold
    deck = Deck.objects.get(pk=deck_id)
    deck_cards = deck.cards.exclude(is_commander=True)
    if exclude_basics:
        deck_cards = deck_cards.exclude(card_name__in=BASIC_LAND_NAMES)
    deck_card_names = set(deck_cards.values_list("card_name", flat=True))
    if not deck_card_names:
        return []

    commander_stats = CommanderCardStat.objects.filter(commander_id=deck.commander_id)
    if not commander_stats.exists():
        return []

    stats = _commander_stats(deck.commander_id, deck_card_names)
    rated = sorted((c for c in stats if c["score"] <= threshold), key=lambda c: (c["score"], c["card_name"]))
    listed_names = {c["card_name"] for c in stats}
    unlisted = [_scored(name, None, None) for name in sorted(deck_card_names - listed_names)]
    return unlisted + rated


def _refresh_stale_commanders(commanders) -> None:
    """Re-syncs any commander whose cached EDHREC data is stale. A failed
    sync (EDHREC down, a bad slug) is skipped rather than raised — the
    commander's existing cached data, if any, is used as-is."""
    for commander in commanders:
        if is_stale(commander):
            try:
                sync_commander_card_stats(commander.id)
            except Exception:
                continue


def find_best_decks_for_card(player_id, card_name: str, limit: int = 5) -> list[dict]:
    """The inverse of get_candidate_adds: given one card, rank the player's
    OTHER decks (excluding any that already run it) by how strongly their
    commander's EDHREC page recommends it (fit score: inclusion + synergy).
    Decks whose commander has no CommanderCardStat row for this card are
    dropped entirely — same "no data, no suggestion" convention as
    get_candidate_adds."""
    decks = list(Deck.objects.filter(owner_id=player_id).select_related("commander"))
    if not decks:
        return []

    already_has_deck_ids = set(
        DeckCard.objects.filter(deck_id__in=[d.id for d in decks], card_name=card_name).values_list(
            "deck_id", flat=True
        )
    )
    candidate_decks = [d for d in decks if d.id not in already_has_deck_ids]
    if not candidate_decks:
        return []

    _refresh_stale_commanders({d.commander for d in candidate_decks})

    stats_by_commander = {
        s.commander_id: _scored(card_name, s.inclusion_rate, s.synergy)
        for s in CommanderCardStat.objects.filter(
            commander_id__in={d.commander_id for d in candidate_decks}, card_name=card_name
        )
    }

    results = [
        {
            "deck_id": d.id,
            "deck_name": d.name or d.commander.name,
            "commander_name": d.commander.name,
            "inclusion_rate": stats_by_commander[d.commander_id]["inclusion_rate"],
            "synergy": stats_by_commander[d.commander_id]["synergy"],
            "score": stats_by_commander[d.commander_id]["score"],
            "edhrec_url": get_edhrec_url(d.commander),
        }
        for d in candidate_decks
        if d.commander_id in stats_by_commander
    ]
    results.sort(key=lambda r: r["score"], reverse=True)
    return results[:limit]


def find_binder_card_fits(player_id, threshold: float | None = None) -> list[dict]:
    """For every card in the player's binder, the single deck (among the
    player's own) that wants it most per EDHREC (highest fit score) —
    skipping decks that already run the card. Batched in a handful of
    queries rather than looping find_best_decks_for_card per card, since a
    binder can run into the hundreds of cards.

    Only fits scoring at or above the threshold (default: the add
    threshold, so a binder fit is exactly a card that would be suggested as
    an add for that deck) are returned; the point is a worklist of binder
    cards worth moving into a deck, not a review of the whole binder.
    Stale commanders are re-synced first, like find_best_decks_for_card."""
    threshold = settings.RECOMMENDATION_ADD_THRESHOLD if threshold is None else threshold
    binder_card_names = set(BinderCard.objects.filter(player_id=player_id).values_list("card_name", flat=True))
    if not binder_card_names:
        return []

    decks = list(Deck.objects.filter(owner_id=player_id).select_related("commander"))
    if not decks:
        return []

    _refresh_stale_commanders({d.commander for d in decks})

    already_in_deck = set(
        DeckCard.objects.filter(deck_id__in=[d.id for d in decks], card_name__in=binder_card_names).values_list(
            "deck_id", "card_name"
        )
    )

    stats_by_commander: dict = {}
    for s in CommanderCardStat.objects.filter(
        commander_id__in={d.commander_id for d in decks}, card_name__in=binder_card_names
    ).values("commander_id", "card_name", "inclusion_rate", "synergy"):
        stats_by_commander.setdefault(s["commander_id"], {})[s["card_name"]] = _scored(
            s["card_name"], s["inclusion_rate"], s["synergy"]
        )

    best_by_card: dict[str, dict] = {}
    for d in decks:
        card_rates = stats_by_commander.get(d.commander_id)
        if not card_rates:
            continue
        for card_name, stat in card_rates.items():
            if (d.id, card_name) in already_in_deck:
                continue
            current_best = best_by_card.get(card_name)
            if current_best is None or stat["score"] > current_best["score"]:
                best_by_card[card_name] = {
                    **stat,
                    "deck_id": d.id,
                    "deck_name": d.name or d.commander.name,
                    "commander_name": d.commander.name,
                    "edhrec_url": get_edhrec_url(d.commander),
                }

    fits = [fit for fit in best_by_card.values() if fit["score"] >= threshold]
    return sorted(fits, key=lambda r: (-r["score"], r["card_name"]))


def _role_targets() -> dict[str, int]:
    return {
        "ramp": settings.DECK_TARGET_RAMP,
        "draw": settings.DECK_TARGET_DRAW,
        "removal": settings.DECK_TARGET_REMOVAL,
        "land": settings.DECK_TARGET_LANDS,
    }


def pair_swaps(
    adds: list[dict],
    cuts: list[dict],
    roles_by_name: dict[str, list[str]],
    role_counts: dict[str, int],
    targets: dict[str, int],
) -> list[tuple[str, str]]:
    """Pairs adds with cuts into one-for-one swaps so following the
    suggestions keeps the deck at its size. Adds are taken best first
    (highest score); each gets the weakest remaining cut (unlisted cards
    first, then lowest score) that

    - scores lower than the add (an unlisted cut always does), and
    - wouldn't take any ramp/draw/removal/land count below its target —
      unless the add brings that same role back (a land for a land).

    Among equally weak cuts (every unlisted card ties), a like-for-like
    one is preferred — a land for a land, a removal spell for a removal
    spell — unless the add is filling a role that's under target, where
    cutting the same role would undo it.

    Role counts are updated as swaps are made, so two swaps can't both
    spend the same spare land. Adds and cuts left over stay unpaired.
    Returns (add card name, cut card name) pairs."""
    counts = dict(role_counts)
    remaining_cuts = list(cuts)
    pairs = []
    for add in sorted(adds, key=lambda c: (-c["score"], c["card_name"])):
        add_roles = set(roles_by_name.get(add["card_name"], []))

        def is_valid(cut):
            if cut["score"] is not None and cut["score"] >= add["score"]:
                return False
            lost = set(roles_by_name.get(cut["card_name"], [])) - add_roles
            return all(counts.get(r, 0) - 1 >= targets.get(r, 0) for r in lost)

        def preference(cut):
            shared = add_roles & set(roles_by_name.get(cut["card_name"], []))
            if not shared:
                fit = 1
            elif all(counts.get(r, 0) >= targets.get(r, 0) for r in shared):
                fit = 0  # like-for-like with room to spare
            else:
                fit = 2  # would undo the gap the add is filling
            return (cut["score"] is not None, cut["score"] or 0, fit, cut["card_name"])

        valid = [c for c in remaining_cuts if is_valid(c)]
        if not valid:
            continue
        cut = min(valid, key=preference)
        cut_roles = set(roles_by_name.get(cut["card_name"], []))
        for r in add_roles - cut_roles:
            counts[r] = counts.get(r, 0) + 1
        for r in cut_roles - add_roles:
            counts[r] -= 1
        remaining_cuts.remove(cut)
        pairs.append((add["card_name"], cut["card_name"]))
    return pairs


def get_role_gap_adds(deck_id) -> list[dict]:
    """For each archetype role under target (settings.DECK_TARGET_*), suggest
    collection cards tagged with that role that also appear in the
    commander's own CommanderCardStat — the same trick that already keeps
    get_candidate_adds color-identity-safe for free, since a card absent from
    the commander's EDHREC list never gets suggested."""
    deck = Deck.objects.get(pk=deck_id)
    role_counts = get_deck_role_counts(deck_id)
    targets = _role_targets()

    collection_names = get_player_collection_card_names(deck.owner_id, exclude_deck_id=deck.id)
    deck_card_names = set(deck.cards.values_list("card_name", flat=True))
    candidate_names = collection_names - deck_card_names
    if not candidate_names:
        return []

    results = []
    for role, target in targets.items():
        gap = target - role_counts.get(role, 0)
        if gap <= 0:
            continue
        role_card_names = set(
            Card.objects.filter(name__in=candidate_names, roles__contains=[role]).values_list("name", flat=True)
        )
        if not role_card_names:
            continue
        best = sorted(
            _commander_stats(deck.commander_id, role_card_names), key=lambda c: (-c["score"], c["card_name"])
        )[:gap]
        results.extend({**c, "role": role} for c in best)
    return results


def list_recommendations(deck_id):
    """Adds best-first (highest fit score); cuts weakest-first — cards
    EDHREC doesn't list at all, then lowest fit score."""
    return (
        Recommendation.objects.filter(deck_id=deck_id)
        .annotate(
            sort_score=Case(
                When(action=Recommendation.Action.ADD, then=-F("score")),
                default=F("score"),
                output_field=FloatField(),
            )
        )
        .order_by("action", F("sort_score").asc(nulls_first=True), "card_name")
    )


def generate_recommendations(deck_id) -> list[Recommendation]:
    """Refreshes PROPOSED recommendations for a deck. APPROVED/IGNORED rows
    are left untouched — regeneration never overwrites a decision already
    made on a given (deck, action, card) triple.

    New adds and cuts are paired into swaps where possible (pair_swaps);
    each side of a swap points at the other via `pair`."""
    deck = Deck.objects.select_related("commander").get(pk=deck_id)
    if is_stale(deck.commander):
        sync_commander_card_stats(deck.commander_id)

    # Role-gap adds take priority over plain inclusion-rate adds when a card
    # qualifies both ways — the role tag is the more specific, useful reason.
    adds_by_name: dict[str, dict] = {c["card_name"]: {**c, "role": None} for c in get_candidate_adds(deck_id)}
    for c in get_role_gap_adds(deck_id):
        adds_by_name[c["card_name"]] = c

    sources_by_name = get_card_sources(deck.owner_id, list(adds_by_name.keys()), exclude_deck_id=deck_id)
    for card_name, source in sources_by_name.items():
        adds_by_name[card_name] = {**adds_by_name[card_name], **source}

    candidates = [(Recommendation.Action.ADD, c) for c in adds_by_name.values()] + [
        (Recommendation.Action.REMOVE, c) for c in get_candidate_removes(deck_id)
    ]

    with transaction.atomic():
        Recommendation.objects.filter(deck_id=deck_id, status=Recommendation.Status.PROPOSED).delete()

        decided_keys = set(
            Recommendation.objects.filter(deck_id=deck_id)
            .exclude(status=Recommendation.Status.PROPOSED)
            .values_list("action", "card_name")
        )
        rows = [
            Recommendation(
                player_id=deck.owner_id,
                deck_id=deck_id,
                action=action,
                card_name=candidate["card_name"],
                inclusion_rate=candidate["inclusion_rate"],
                synergy=candidate.get("synergy"),
                score=candidate.get("score"),
                role=candidate.get("role"),
                source_type=candidate.get("source_type"),
                source_deck_id=candidate.get("source_deck_id"),
                source_deck_name=candidate.get("source_deck_name"),
            )
            for action, candidate in candidates
            if (action, candidate["card_name"]) not in decided_keys
        ]

        new_adds = [r for r in rows if r.action == Recommendation.Action.ADD]
        new_cuts = [r for r in rows if r.action == Recommendation.Action.REMOVE]
        if new_adds and new_cuts:
            names = [r.card_name for r in rows]
            roles_by_name = dict(Card.objects.filter(name__in=names).values_list("name", "roles"))
            pairs = pair_swaps(
                [{"card_name": r.card_name, "score": r.score} for r in new_adds],
                [{"card_name": r.card_name, "score": r.score} for r in new_cuts],
                roles_by_name,
                get_deck_role_counts(deck_id),
                _role_targets(),
            )
            adds_by_card = {r.card_name: r for r in new_adds}
            cuts_by_card = {r.card_name: r for r in new_cuts}
            # Both rows of a pair are inserted in the same statement; the
            # self-FK is DEFERRABLE INITIALLY DEFERRED on Postgres (Django's
            # default), so the cross-references are checked at commit.
            for add_name, cut_name in pairs:
                add, cut = adds_by_card[add_name], cuts_by_card[cut_name]
                add.pair_id, cut.pair_id = cut.id, add.id

        Recommendation.objects.bulk_create(rows)

    return list(list_recommendations(deck_id))


def update_recommendation(recommendation_id, status: str | None = None, applied: bool | None = None) -> Recommendation:
    rec = Recommendation.objects.get(pk=recommendation_id)
    update_fields = []
    if status is not None:
        rec.status = status
        update_fields.append("status")
    if applied is True:
        rec.applied_at = timezone.now()
        update_fields.append("applied_at")
    elif applied is False:
        rec.applied_at = None
        update_fields.append("applied_at")
    if update_fields:
        rec.save(update_fields=update_fields)
    return rec
