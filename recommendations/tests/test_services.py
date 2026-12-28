import uuid
from unittest.mock import patch

from django.test import SimpleTestCase, TestCase, override_settings
from django.utils import timezone

from binder.models import BinderCard
from cards.models import Card
from commanders.models import Commander, CommanderCardStat
from decks.models import Deck, DeckCard
from players.models import Player
from recommendations.models import Recommendation
from recommendations.services import (
    find_best_decks_for_card,
    find_binder_card_fits,
    fit_score,
    generate_recommendations,
    get_candidate_adds,
    get_candidate_removes,
    get_card_sources,
    get_player_collection_card_names,
    get_role_gap_adds,
    list_recommendations,
    pair_swaps,
    update_recommendation,
)


def _fresh_commander(name="Commander") -> Commander:
    """A commander whose EDHREC data is considered fresh, so service calls
    never try to perform a real network sync."""
    return Commander.objects.create(id=uuid.uuid4(), name=name, edhrec_synced_at=timezone.now())


class GetPlayerCollectionCardNamesTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander = _fresh_commander()
        self.deck_a = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)
        self.deck_b = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Sol Ring", quantity=1)
        DeckCard.objects.create(deck=self.deck_b, card_name="Arcane Signet", quantity=1)
        DeckCard.objects.create(deck=self.deck_a, card_name="Already In This Deck", quantity=1)

    def test_union_of_binder_and_other_decks(self):
        names = get_player_collection_card_names(self.owner.id, exclude_deck_id=self.deck_a.id)
        self.assertEqual(names, {"Sol Ring", "Arcane Signet"})

    def test_excludes_evaluated_decks_own_cards(self):
        names = get_player_collection_card_names(self.owner.id, exclude_deck_id=self.deck_a.id)
        self.assertNotIn("Already In This Deck", names)

    def test_without_exclusion_includes_everything(self):
        names = get_player_collection_card_names(self.owner.id)
        self.assertIn("Already In This Deck", names)


class GetCandidateAddsTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander = _fresh_commander()
        self.deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="High Inclusion", quantity=1)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Low Inclusion", quantity=1)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="No EDHREC Data", quantity=1)
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="High Inclusion", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=80.0,
        )
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="Low Inclusion", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=5.0,
        )

    def test_above_threshold_suggested(self):
        results = get_candidate_adds(self.deck.id, threshold=40.0)
        names = {r["card_name"] for r in results}
        self.assertIn("High Inclusion", names)

    def test_below_threshold_excluded(self):
        results = get_candidate_adds(self.deck.id, threshold=40.0)
        names = {r["card_name"] for r in results}
        self.assertNotIn("Low Inclusion", names)

    def test_no_edhrec_data_never_suggested(self):
        results = get_candidate_adds(self.deck.id, threshold=0.0)
        names = {r["card_name"] for r in results}
        self.assertNotIn("No EDHREC Data", names)

    def test_card_already_in_deck_not_suggested(self):
        DeckCard.objects.create(deck=self.deck, card_name="High Inclusion", quantity=1)
        results = get_candidate_adds(self.deck.id, threshold=40.0)
        names = {r["card_name"] for r in results}
        self.assertNotIn("High Inclusion", names)

    def test_empty_collection_returns_empty(self):
        BinderCard.objects.filter(player=self.owner).delete()
        self.assertEqual(get_candidate_adds(self.deck.id), [])


class GetCandidateRemovesTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander = _fresh_commander()
        self.deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)
        DeckCard.objects.create(deck=self.deck, card_name="Weak Card", quantity=1)
        DeckCard.objects.create(deck=self.deck, card_name="Strong Card", quantity=1)
        DeckCard.objects.create(deck=self.deck, card_name="Plains", quantity=10)
        DeckCard.objects.create(
            deck=self.deck, card_name=self.commander.name, quantity=1, is_commander=True
        )
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="Weak Card", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=5.0,
        )
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="Strong Card", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=90.0,
        )

    def test_low_inclusion_card_flagged(self):
        results = get_candidate_removes(self.deck.id, threshold=20.0)
        names = {r["card_name"] for r in results}
        self.assertIn("Weak Card", names)

    def test_high_inclusion_card_not_flagged(self):
        results = get_candidate_removes(self.deck.id, threshold=20.0)
        names = {r["card_name"] for r in results}
        self.assertNotIn("Strong Card", names)

    def test_commander_never_flagged(self):
        results = get_candidate_removes(self.deck.id, threshold=100.0)
        names = {r["card_name"] for r in results}
        self.assertNotIn(self.commander.name, names)

    def test_basics_excluded_by_default(self):
        results = get_candidate_removes(self.deck.id, threshold=100.0)
        names = {r["card_name"] for r in results}
        self.assertNotIn("Plains", names)

    def test_basics_included_when_requested(self):
        # Plains has no CommanderCardStat row, so it shows up as unlisted.
        results = get_candidate_removes(self.deck.id, threshold=100.0, exclude_basics=False)
        names = {r["card_name"] for r in results}
        self.assertIn("Plains", names)

    def test_card_not_on_edhrec_flagged_with_null_rate(self):
        DeckCard.objects.create(deck=self.deck, card_name="Unknown Card", quantity=1)
        results = get_candidate_removes(self.deck.id, threshold=20.0)
        self.assertIn({"card_name": "Unknown Card", "inclusion_rate": None, "synergy": None, "score": None}, results)

    def test_unlisted_cards_come_before_rated_cuts_lowest_first(self):
        DeckCard.objects.create(deck=self.deck, card_name="Unknown Card", quantity=1)
        DeckCard.objects.create(deck=self.deck, card_name="Weaker Card", quantity=1)
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="Weaker Card", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=2.0,
        )
        results = get_candidate_removes(self.deck.id, threshold=20.0)
        self.assertEqual([r["card_name"] for r in results], ["Unknown Card", "Weaker Card", "Weak Card"])

    def test_commander_without_edhrec_data_flags_nothing(self):
        CommanderCardStat.objects.filter(commander=self.commander).delete()
        DeckCard.objects.create(deck=self.deck, card_name="Unknown Card", quantity=1)
        self.assertEqual(get_candidate_removes(self.deck.id, threshold=100.0), [])


class FindBestDecksForCardTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander_a = _fresh_commander("Commander A")
        self.commander_b = _fresh_commander("Commander B")
        self.commander_c = _fresh_commander("Commander C")
        self.deck_a = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander_a)
        self.deck_b = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander_b)
        self.deck_c = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander_c)
        CommanderCardStat.objects.create(
            commander=self.commander_a, card_name="Mayhem Devil", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=50.0,
        )
        CommanderCardStat.objects.create(
            commander=self.commander_b, card_name="Mayhem Devil", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=20.0,
        )
        # commander_c has no CommanderCardStat row for this card at all.

    def test_ranks_by_inclusion_rate_descending(self):
        results = find_best_decks_for_card(self.owner.id, "Mayhem Devil")
        self.assertEqual([r["deck_id"] for r in results], [self.deck_a.id, self.deck_b.id])

    def test_decks_without_edhrec_data_excluded(self):
        results = find_best_decks_for_card(self.owner.id, "Mayhem Devil")
        deck_ids = {r["deck_id"] for r in results}
        self.assertNotIn(self.deck_c.id, deck_ids)

    def test_deck_already_running_card_excluded(self):
        DeckCard.objects.create(deck=self.deck_a, card_name="Mayhem Devil", quantity=1)
        results = find_best_decks_for_card(self.owner.id, "Mayhem Devil")
        deck_ids = {r["deck_id"] for r in results}
        self.assertNotIn(self.deck_a.id, deck_ids)

    def test_limit_caps_results(self):
        results = find_best_decks_for_card(self.owner.id, "Mayhem Devil", limit=1)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["deck_id"], self.deck_a.id)

    def test_no_decks_returns_empty(self):
        lonely = Player.objects.create(id=uuid.uuid4(), name="Lonely")
        self.assertEqual(find_best_decks_for_card(lonely.id, "Mayhem Devil"), [])

    @patch("recommendations.services.sync_commander_card_stats")
    def test_stale_commander_sync_failure_does_not_abort(self, mock_sync):
        import requests

        self.commander_a.edhrec_synced_at = None
        self.commander_a.save(update_fields=["edhrec_synced_at"])
        mock_sync.side_effect = requests.RequestException("boom")

        # A failed refresh attempt isn't fatal to the whole lookup — it just
        # means commander_a's existing (now possibly stale) stats are used
        # as-is rather than refreshed first.
        results = find_best_decks_for_card(self.owner.id, "Mayhem Devil")

        self.assertEqual([r["deck_id"] for r in results], [self.deck_a.id, self.deck_b.id])
        mock_sync.assert_called_once_with(self.commander_a.id)


class FindBinderCardFitsTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander_a = _fresh_commander("Commander A")
        self.commander_b = _fresh_commander("Commander B")
        self.deck_a = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander_a)
        self.deck_b = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander_b)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Sol Ring", quantity=1)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="No Match", quantity=1)
        CommanderCardStat.objects.create(
            commander=self.commander_a, card_name="Sol Ring", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=30.0,
        )
        CommanderCardStat.objects.create(
            commander=self.commander_b, card_name="Sol Ring", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=90.0,
        )

    def test_picks_single_best_deck_per_card(self):
        results = find_binder_card_fits(self.owner.id)
        sol_ring = next(r for r in results if r["card_name"] == "Sol Ring")
        self.assertEqual(sol_ring["deck_id"], self.deck_b.id)
        self.assertEqual(sol_ring["inclusion_rate"], 90.0)

    def test_card_with_no_deck_match_is_absent(self):
        results = find_binder_card_fits(self.owner.id)
        names = {r["card_name"] for r in results}
        self.assertNotIn("No Match", names)

    def test_card_already_in_best_deck_falls_back_to_next_best(self):
        DeckCard.objects.create(deck=self.deck_b, card_name="Sol Ring", quantity=1)
        results = find_binder_card_fits(self.owner.id, threshold=0.0)
        sol_ring = next(r for r in results if r["card_name"] == "Sol Ring")
        self.assertEqual(sol_ring["deck_id"], self.deck_a.id)

    def test_empty_binder_returns_empty(self):
        BinderCard.objects.filter(player=self.owner).delete()
        self.assertEqual(find_binder_card_fits(self.owner.id), [])

    def test_fit_below_threshold_is_dropped(self):
        # Best remaining deck only scores 30.
        DeckCard.objects.create(deck=self.deck_b, card_name="Sol Ring", quantity=1)
        self.assertEqual(find_binder_card_fits(self.owner.id, threshold=40.0), [])

    def test_fit_at_threshold_is_kept(self):
        results = find_binder_card_fits(self.owner.id, threshold=90.0)
        self.assertEqual([r["card_name"] for r in results], ["Sol Ring"])

    @override_settings(RECOMMENDATION_ADD_THRESHOLD=95.0)
    def test_defaults_to_add_threshold(self):
        self.assertEqual(find_binder_card_fits(self.owner.id), [])

    @patch("recommendations.services.sync_commander_card_stats")
    def test_stale_commander_is_resynced(self, mock_sync):
        self.commander_a.edhrec_synced_at = None
        self.commander_a.save(update_fields=["edhrec_synced_at"])

        find_binder_card_fits(self.owner.id)

        mock_sync.assert_called_once_with(self.commander_a.id)

    @patch("recommendations.services.sync_commander_card_stats", side_effect=RuntimeError("EDHREC down"))
    def test_failed_resync_falls_back_to_cached_data(self, mock_sync):
        self.commander_b.edhrec_synced_at = None
        self.commander_b.save(update_fields=["edhrec_synced_at"])

        results = find_binder_card_fits(self.owner.id, threshold=0.0)

        mock_sync.assert_called_once_with(self.commander_b.id)
        self.assertEqual(results[0]["deck_id"], self.deck_b.id)


class GetCardSourcesTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander = _fresh_commander()
        self.deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)
        self.other_deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander, name="Other Deck")

    def test_binder_takes_priority_over_deck(self):
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Mayhem Devil", quantity=1)
        DeckCard.objects.create(deck=self.other_deck, card_name="Mayhem Devil", quantity=1)

        sources = get_card_sources(self.owner.id, ["Mayhem Devil"])

        self.assertEqual(sources["Mayhem Devil"]["source_type"], Recommendation.SourceType.BINDER)
        self.assertIsNone(sources["Mayhem Devil"]["source_deck_id"])

    def test_deck_only_source_used_when_not_in_binder(self):
        DeckCard.objects.create(deck=self.other_deck, card_name="Mayhem Devil", quantity=1)

        sources = get_card_sources(self.owner.id, ["Mayhem Devil"])

        self.assertEqual(sources["Mayhem Devil"]["source_type"], Recommendation.SourceType.DECK)
        self.assertEqual(sources["Mayhem Devil"]["source_deck_id"], self.other_deck.id)
        self.assertEqual(sources["Mayhem Devil"]["source_deck_name"], "Other Deck")

    def test_excludes_the_deck_being_evaluated(self):
        DeckCard.objects.create(deck=self.deck, card_name="Mayhem Devil", quantity=1)

        sources = get_card_sources(self.owner.id, ["Mayhem Devil"], exclude_deck_id=self.deck.id)

        self.assertNotIn("Mayhem Devil", sources)

    def test_card_nowhere_in_collection_absent(self):
        sources = get_card_sources(self.owner.id, ["Mayhem Devil"])
        self.assertEqual(sources, {})

    def test_empty_card_names_returns_empty(self):
        self.assertEqual(get_card_sources(self.owner.id, []), {})


class GetRoleGapAddsTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander = _fresh_commander()
        self.deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Rampant Growth", quantity=1)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Not Ramp", quantity=1)
        Card.objects.create(name="Rampant Growth", roles=["ramp"])
        Card.objects.create(name="Not Ramp", roles=["draw"])
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="Rampant Growth", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=50.0,
        )

    @override_settings(DECK_TARGET_RAMP=1, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0)
    def test_suggests_card_for_unmet_role(self):
        results = get_role_gap_adds(self.deck.id)
        names = {r["card_name"] for r in results}
        self.assertIn("Rampant Growth", names)
        match = next(r for r in results if r["card_name"] == "Rampant Growth")
        self.assertEqual(match["role"], "ramp")

    @override_settings(DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0)
    def test_no_gap_means_no_suggestions(self):
        self.assertEqual(get_role_gap_adds(self.deck.id), [])

    @override_settings(DECK_TARGET_RAMP=1, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0)
    def test_wrong_role_card_not_suggested_for_ramp_gap(self):
        results = get_role_gap_adds(self.deck.id)
        names = {r["card_name"] for r in results}
        self.assertNotIn("Not Ramp", names)

    @override_settings(DECK_TARGET_RAMP=5, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0)
    def test_gap_count_limits_results(self):
        Card.objects.create(name="Second Ramp Card", roles=["ramp"])
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Second Ramp Card", quantity=1)
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="Second Ramp Card", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=10.0,
        )
        # Gap is 5, but only 2 ramp candidates exist in the collection — both returned.
        results = get_role_gap_adds(self.deck.id)
        self.assertEqual(len(results), 2)


class GenerateRecommendationsTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander = _fresh_commander()
        self.deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Good Add", quantity=1)
        DeckCard.objects.create(deck=self.deck, card_name="Bad Card", quantity=1)
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="Good Add", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=90.0,
        )
        CommanderCardStat.objects.create(
            commander=self.commander, card_name="Bad Card", category="c", num_decks=1,
            potential_decks=1, inclusion_rate=1.0,
        )

    @override_settings(
        RECOMMENDATION_ADD_THRESHOLD=40.0,
        RECOMMENDATION_REMOVE_THRESHOLD=20.0,
        DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0,
    )
    def test_creates_add_and_remove_rows(self):
        recs = generate_recommendations(self.deck.id)
        actions = {(r.action, r.card_name) for r in recs}
        self.assertIn((Recommendation.Action.ADD, "Good Add"), actions)
        self.assertIn((Recommendation.Action.REMOVE, "Bad Card"), actions)

    @override_settings(
        RECOMMENDATION_ADD_THRESHOLD=40.0,
        RECOMMENDATION_REMOVE_THRESHOLD=20.0,
        DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0,
    )
    def test_add_row_has_binder_source(self):
        generate_recommendations(self.deck.id)
        rec = Recommendation.objects.get(deck=self.deck, card_name="Good Add")
        self.assertEqual(rec.source_type, Recommendation.SourceType.BINDER)

    @override_settings(
        RECOMMENDATION_ADD_THRESHOLD=40.0,
        RECOMMENDATION_REMOVE_THRESHOLD=20.0,
        DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0,
    )
    def test_regenerate_does_not_touch_approved_rows(self):
        generate_recommendations(self.deck.id)
        rec = Recommendation.objects.get(deck=self.deck, card_name="Good Add")
        rec.status = Recommendation.Status.APPROVED
        rec.save(update_fields=["status"])

        generate_recommendations(self.deck.id)

        rec.refresh_from_db()
        self.assertEqual(rec.status, Recommendation.Status.APPROVED)
        self.assertEqual(
            Recommendation.objects.filter(deck=self.deck, card_name="Good Add").count(), 1
        )

    @override_settings(
        RECOMMENDATION_ADD_THRESHOLD=40.0,
        RECOMMENDATION_REMOVE_THRESHOLD=20.0,
        DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0,
    )
    def test_stale_proposed_rows_are_cleared_on_regenerate(self):
        stale = Recommendation.objects.create(
            player=self.owner, deck=self.deck, action=Recommendation.Action.ADD,
            card_name="No Longer Relevant", inclusion_rate=99.0,
        )
        generate_recommendations(self.deck.id)
        self.assertFalse(Recommendation.objects.filter(pk=stale.id).exists())

    @override_settings(
        RECOMMENDATION_ADD_THRESHOLD=40.0,
        RECOMMENDATION_REMOVE_THRESHOLD=20.0,
        DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0,
    )
    def test_unlisted_card_becomes_remove_row_with_null_rate(self):
        DeckCard.objects.create(deck=self.deck, card_name="Unlisted Card", quantity=1)
        generate_recommendations(self.deck.id)
        rec = Recommendation.objects.get(deck=self.deck, card_name="Unlisted Card")
        self.assertEqual(rec.action, Recommendation.Action.REMOVE)
        self.assertIsNone(rec.inclusion_rate)

    @override_settings(
        RECOMMENDATION_ADD_THRESHOLD=40.0,
        RECOMMENDATION_REMOVE_THRESHOLD=20.0,
        DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0,
    )
    def test_ignored_unlisted_cut_stays_ignored(self):
        DeckCard.objects.create(deck=self.deck, card_name="Pet Card", quantity=1)
        generate_recommendations(self.deck.id)
        Recommendation.objects.filter(card_name="Pet Card").update(status=Recommendation.Status.IGNORED)

        generate_recommendations(self.deck.id)

        recs = Recommendation.objects.filter(deck=self.deck, card_name="Pet Card")
        self.assertEqual([r.status for r in recs], [Recommendation.Status.IGNORED])

    @patch("recommendations.services.sync_commander_card_stats")
    def test_stale_commander_triggers_sync(self, mock_sync):
        self.commander.edhrec_synced_at = None
        self.commander.save(update_fields=["edhrec_synced_at"])

        generate_recommendations(self.deck.id)

        mock_sync.assert_called_once_with(self.commander.id)

    @patch("recommendations.services.sync_commander_card_stats")
    def test_fresh_commander_skips_sync(self, mock_sync):
        generate_recommendations(self.deck.id)
        mock_sync.assert_not_called()


class UpdateRecommendationTests(TestCase):
    def setUp(self):
        owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        commander = _fresh_commander()
        deck = Deck.objects.create(id=uuid.uuid4(), owner=owner, commander=commander)
        self.rec = Recommendation.objects.create(
            player=owner, deck=deck, action=Recommendation.Action.ADD,
            card_name="Sol Ring", inclusion_rate=50.0,
        )

    def test_updates_status(self):
        updated = update_recommendation(self.rec.id, status=Recommendation.Status.APPROVED)
        self.assertEqual(updated.status, Recommendation.Status.APPROVED)

    def test_applied_true_sets_timestamp(self):
        updated = update_recommendation(self.rec.id, applied=True)
        self.assertIsNotNone(updated.applied_at)

    def test_applied_false_clears_timestamp(self):
        update_recommendation(self.rec.id, applied=True)
        updated = update_recommendation(self.rec.id, applied=False)
        self.assertIsNone(updated.applied_at)

    def test_no_args_leaves_record_unchanged(self):
        updated = update_recommendation(self.rec.id)
        self.assertEqual(updated.status, Recommendation.Status.PROPOSED)
        self.assertIsNone(updated.applied_at)


class ListRecommendationsTests(TestCase):
    def test_adds_best_first_then_cuts_weakest_first(self):
        owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        deck = Deck.objects.create(id=uuid.uuid4(), owner=owner, commander=_fresh_commander())

        def rec(action, name, rate):
            Recommendation.objects.create(
                player=owner, deck=deck, action=action, card_name=name, inclusion_rate=rate, score=rate
            )

        rec(Recommendation.Action.ADD, "Add 60", 60.0)
        rec(Recommendation.Action.ADD, "Add 90", 90.0)
        rec(Recommendation.Action.REMOVE, "Cut 10", 10.0)
        rec(Recommendation.Action.REMOVE, "Cut unlisted", None)
        rec(Recommendation.Action.REMOVE, "Cut 3", 3.0)

        self.assertEqual(
            [r.card_name for r in list_recommendations(deck.id)],
            ["Add 90", "Add 60", "Cut unlisted", "Cut 3", "Cut 10"],
        )


@override_settings(RECOMMENDATION_SYNERGY_WEIGHT=0.5)
class FitScoreTests(SimpleTestCase):
    def test_adds_weighted_synergy_percentage(self):
        self.assertEqual(fit_score(60.0, 0.4), 80.0)

    def test_negative_synergy_lowers_score(self):
        self.assertEqual(fit_score(80.0, -0.2), 70.0)

    def test_missing_synergy_is_plain_inclusion(self):
        self.assertEqual(fit_score(42.0, None), 42.0)

    def test_unlisted_card_has_no_score(self):
        self.assertIsNone(fit_score(None, None))


@override_settings(RECOMMENDATION_SYNERGY_WEIGHT=0.5)
class SynergyRankingTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander = _fresh_commander()
        self.deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)

    def _stat(self, name, rate, synergy, commander=None):
        CommanderCardStat.objects.create(
            commander=commander or self.commander, card_name=name, category="c", num_decks=1,
            potential_decks=1, inclusion_rate=rate, synergy=synergy,
        )

    def test_high_synergy_card_outranks_more_popular_staple(self):
        for name in ("Staple", "Signature"):
            BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name=name, quantity=1)
        self._stat("Staple", 85.0, -0.01)  # score 84.5
        self._stat("Signature", 64.0, 0.56)  # score 92.0
        results = get_candidate_adds(self.deck.id, threshold=60.0)
        self.assertEqual([r["card_name"] for r in results], ["Signature", "Staple"])
        self.assertEqual(results[0]["synergy"], 56.0)
        self.assertEqual(results[0]["score"], 92.0)

    def test_synergy_lifts_card_over_add_threshold(self):
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Niche", quantity=1)
        self._stat("Niche", 45.0, 0.4)  # score 65
        self.assertEqual([r["card_name"] for r in get_candidate_adds(self.deck.id, threshold=60.0)], ["Niche"])

    def test_high_synergy_card_protected_from_cut(self):
        DeckCard.objects.create(deck=self.deck, card_name="Low But Synergistic", quantity=1)
        DeckCard.objects.create(deck=self.deck, card_name="Low And Generic", quantity=1)
        self._stat("Low But Synergistic", 10.0, 0.3)  # score 25
        self._stat("Low And Generic", 12.0, -0.1)  # score 7
        names = [r["card_name"] for r in get_candidate_removes(self.deck.id, threshold=15.0)]
        self.assertEqual(names, ["Low And Generic"])

    def test_role_gap_picks_highest_score(self):
        Card.objects.create(name="Popular Rock", roles=["ramp"])
        Card.objects.create(name="Synergy Rock", roles=["ramp"])
        for name in ("Popular Rock", "Synergy Rock"):
            BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name=name, quantity=1)
        self._stat("Popular Rock", 50.0, 0.0)  # score 50
        self._stat("Synergy Rock", 40.0, 0.4)  # score 60
        with self.settings(DECK_TARGET_RAMP=1, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0):
            results = get_role_gap_adds(self.deck.id)
        self.assertEqual([r["card_name"] for r in results], ["Synergy Rock"])

    def test_card_fit_ranks_decks_by_score(self):
        other_commander = _fresh_commander("Other")
        other_deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=other_commander)
        self._stat("Card", 70.0, 0.0)  # score 70 for self.deck
        self._stat("Card", 60.0, 0.5, commander=other_commander)  # score 85
        results = find_best_decks_for_card(self.owner.id, "Card")
        self.assertEqual([r["deck_id"] for r in results], [other_deck.id, self.deck.id])
        self.assertEqual(results[0]["synergy"], 50.0)

    def test_binder_fit_picks_deck_with_highest_score(self):
        other_commander = _fresh_commander("Other")
        other_deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=other_commander)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Card", quantity=1)
        self._stat("Card", 70.0, 0.0)
        self._stat("Card", 60.0, 0.5, commander=other_commander)
        [fit] = find_binder_card_fits(self.owner.id)
        self.assertEqual(fit["deck_id"], other_deck.id)
        self.assertEqual(fit["score"], 85.0)

    @override_settings(
        RECOMMENDATION_ADD_THRESHOLD=60.0, RECOMMENDATION_REMOVE_THRESHOLD=15.0,
        DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0,
    )
    def test_generate_stores_synergy_and_score(self):
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Signature", quantity=1)
        self._stat("Signature", 64.0, 0.56)
        generate_recommendations(self.deck.id)
        rec = Recommendation.objects.get(deck=self.deck, card_name="Signature")
        self.assertEqual((rec.synergy, rec.score), (56.0, 92.0))


class PairSwapsTests(SimpleTestCase):
    TARGETS = {"ramp": 10, "draw": 10, "removal": 10, "land": 36}
    COUNTS = {"ramp": 12, "draw": 12, "removal": 12, "land": 37}

    def _pair(self, adds, cuts, roles=None, counts=None):
        return pair_swaps(
            [{"card_name": n, "score": sc} for n, sc in adds],
            [{"card_name": n, "score": sc} for n, sc in cuts],
            roles or {},
            counts or self.COUNTS,
            self.TARGETS,
        )

    def test_best_add_gets_weakest_cut(self):
        pairs = self._pair([("Good", 70.0), ("Best", 90.0)], [("Meh", 12.0), ("Worst", 3.0)])
        self.assertEqual(pairs, [("Best", "Worst"), ("Good", "Meh")])

    def test_unlisted_cut_is_weakest_and_always_pairable(self):
        pairs = self._pair([("Add", 41.0)], [("Rated", 10.0), ("Unlisted", None)])
        self.assertEqual(pairs, [("Add", "Unlisted")])

    def test_no_swap_when_cut_scores_higher_than_add(self):
        self.assertEqual(self._pair([("Add", 15.0)], [("Cut", 18.0)]), [])

    def test_leftovers_stay_unpaired(self):
        pairs = self._pair([("A1", 80.0), ("A2", 70.0)], [("C1", 5.0)])
        self.assertEqual(pairs, [("A1", "C1")])

    def test_wont_cut_role_below_target(self):
        counts = {**self.COUNTS, "removal": 10}  # at target: no spare removal
        pairs = self._pair(
            [("Creature", 80.0)], [("Removal Spell", 2.0), ("Filler", 8.0)],
            roles={"Removal Spell": ["removal"]}, counts=counts,
        )
        self.assertEqual(pairs, [("Creature", "Filler")])

    def test_like_for_like_role_swap_allowed_at_target(self):
        counts = {**self.COUNTS, "removal": 10}
        pairs = self._pair(
            [("Better Removal", 80.0)], [("Worse Removal", 2.0)],
            roles={"Better Removal": ["removal"], "Worse Removal": ["removal"]}, counts=counts,
        )
        self.assertEqual(pairs, [("Better Removal", "Worse Removal")])

    def test_spare_land_only_spent_once(self):
        # 37 lands vs target 36: one land may go, the second cut must be a nonland.
        pairs = self._pair(
            [("A1", 80.0), ("A2", 70.0)], [("Tapland 1", 1.0), ("Tapland 2", 2.0), ("Spell", 9.0)],
            roles={"Tapland 1": ["land"], "Tapland 2": ["land"]},
        )
        self.assertEqual(pairs, [("A1", "Tapland 1"), ("A2", "Spell")])

    def test_prefers_like_for_like_among_equally_weak_cuts(self):
        pairs = self._pair(
            [("Good Land", 60.0)], [("A Creature", None), ("B Land", None)],
            roles={"Good Land": ["land"], "B Land": ["land"]},
        )
        self.assertEqual(pairs, [("Good Land", "B Land")])

    def test_gap_filling_add_avoids_cutting_same_role(self):
        counts = {**self.COUNTS, "land": 35}  # under the 36 target
        pairs = self._pair(
            [("Good Land", 60.0)], [("A Land", None), ("B Creature", None)],
            roles={"Good Land": ["land"], "A Land": ["land"]}, counts=counts,
        )
        self.assertEqual(pairs, [("Good Land", "B Creature")])

    def test_lower_score_still_beats_like_for_like(self):
        pairs = self._pair(
            [("Good Land", 60.0)], [("Bad Creature", 2.0), ("Okay Land", 9.0)],
            roles={"Good Land": ["land"], "Okay Land": ["land"]},
        )
        self.assertEqual(pairs, [("Good Land", "Bad Creature")])

    def test_add_filling_role_frees_that_role_for_a_later_cut(self):
        counts = {**self.COUNTS, "ramp": 10}
        pairs = self._pair(
            [("Signet", 80.0), ("Creature", 70.0)], [("Bad Rock", 1.0), ("Filler", 5.0)],
            roles={"Signet": ["ramp"], "Bad Rock": ["ramp"]}, counts=counts,
        )
        # Signet swaps for Bad Rock like-for-like; ramp stays at 10.
        self.assertEqual(pairs, [("Signet", "Bad Rock"), ("Creature", "Filler")])


@override_settings(
    RECOMMENDATION_ADD_THRESHOLD=40.0, RECOMMENDATION_REMOVE_THRESHOLD=20.0,
    DECK_TARGET_RAMP=0, DECK_TARGET_DRAW=0, DECK_TARGET_REMOVAL=0, DECK_TARGET_LANDS=0,
)
class GenerateSwapPairingTests(TestCase):
    def setUp(self):
        self.owner = Player.objects.create(id=uuid.uuid4(), name="Owner")
        self.commander = _fresh_commander()
        self.deck = Deck.objects.create(id=uuid.uuid4(), owner=self.owner, commander=self.commander)
        BinderCard.objects.create(id=uuid.uuid4(), player=self.owner, card_name="Good Add", quantity=1)
        DeckCard.objects.create(deck=self.deck, card_name="Bad Card", quantity=1)
        for name, rate in (("Good Add", 90.0), ("Bad Card", 1.0)):
            CommanderCardStat.objects.create(
                commander=self.commander, card_name=name, category="c", num_decks=1,
                potential_decks=1, inclusion_rate=rate,
            )

    def test_add_and_cut_point_at_each_other(self):
        generate_recommendations(self.deck.id)
        add = Recommendation.objects.get(deck=self.deck, card_name="Good Add")
        cut = Recommendation.objects.get(deck=self.deck, card_name="Bad Card")
        self.assertEqual((add.pair_id, cut.pair_id), (cut.id, add.id))

    def test_regenerate_repairs_without_dangling_pairs(self):
        generate_recommendations(self.deck.id)
        generate_recommendations(self.deck.id)
        self.assertEqual(Recommendation.objects.filter(deck=self.deck).count(), 2)
        add = Recommendation.objects.get(deck=self.deck, card_name="Good Add")
        self.assertEqual(add.pair.card_name, "Bad Card")

    def test_decided_partner_unpaired_when_other_side_regenerates(self):
        generate_recommendations(self.deck.id)
        Recommendation.objects.filter(card_name="Good Add").update(status=Recommendation.Status.APPROVED)

        generate_recommendations(self.deck.id)

        add = Recommendation.objects.get(deck=self.deck, card_name="Good Add")
        cut = Recommendation.objects.get(deck=self.deck, card_name="Bad Card")
        self.assertIsNone(add.pair_id)
        self.assertIsNone(cut.pair_id)
