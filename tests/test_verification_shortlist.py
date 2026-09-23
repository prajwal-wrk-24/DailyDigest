"""Historical shortlisting: what the verifier is given to compare against.

The shortlist's job is to avoid missing the right prior story while staying
small and inspectable. It must never decide the match itself - that a story
was shortlisted says only that it was worth looking at.
"""

from datetime import date

from daily_digest.models.verification import MatchReason
from daily_digest.verification.shortlist import shortlist_stories
from tests.factories import make_candidate, make_story


class TestSelection:
    def test_nothing_related_yields_an_empty_shortlist(self) -> None:
        candidate = make_candidate(
            entities=("Maersk",),
            countries=("Singapore",),
            corridors=("Asia-Europe",),
            event_type="FLEET_ORDER",
            headline="Maersk orders methanol vessels",
            possible_event_date=date(2020, 1, 1),
        )
        unrelated = make_story(
            entities=("Hapag-Lloyd",),
            geographies=("Germany",),
            corridors=("Transatlantic",),
            event_type="SURCHARGE_CHANGE",
            canonical_title="Hapag-Lloyd revises peak season surcharge",
            event_date=date(2026, 6, 1),
        )

        assert shortlist_stories(candidate, [unrelated]) == ()

    def test_an_empty_ledger_yields_an_empty_shortlist(self) -> None:
        assert shortlist_stories(make_candidate(), []) == ()

    def test_a_shared_entity_alone_is_enough_to_compare(self) -> None:
        # Worth *looking at*, never enough to match - the verifier decides.
        candidate = make_candidate(
            entities=("Maersk",),
            countries=(),
            corridors=(),
            event_type="FLEET_ORDER",
            headline="Maersk orders methanol vessels",
            possible_event_date=None,
        )
        same_carrier = make_story(
            entities=("Maersk",),
            geographies=(),
            corridors=(),
            event_type="SURCHARGE_CHANGE",
            canonical_title="Peak season surcharge revised",
            event_date=None,
        )

        shortlist = shortlist_stories(candidate, [same_carrier])

        assert len(shortlist) == 1
        assert shortlist[0].reasons == (MatchReason.SHARED_ENTITY,)

    def test_every_structured_signal_is_recorded(self) -> None:
        candidate = make_candidate(
            entities=("Example Carrier",),
            countries=("United Arab Emirates",),
            corridors=("Gulf-North Europe",),
            event_type="SERVICE_LAUNCH",
            headline="Example Carrier launches Gulf-North Europe service",
            possible_event_date=date(2026, 2, 24),
        )
        story = make_story(event_date=date(2026, 2, 26))

        reasons = shortlist_stories(candidate, [story])[0].reasons

        assert set(reasons) == {
            MatchReason.SHARED_ENTITY,
            MatchReason.SAME_EVENT_TYPE,
            MatchReason.SHARED_CORRIDOR,
            MatchReason.SHARED_GEOGRAPHY,
            MatchReason.DATE_PROXIMITY,
            MatchReason.TITLE_OVERLAP,
        }

    def test_matching_is_case_insensitive(self) -> None:
        candidate = make_candidate(entities=("MAERSK",), countries=(), corridors=())
        story = make_story(
            entities=("maersk",),
            geographies=(),
            corridors=(),
            event_type="OTHER_SHIPPING_EVENT",
            canonical_title="Unrelated",
            event_date=None,
        )

        assert shortlist_stories(candidate, [story])[0].reasons == (MatchReason.SHARED_ENTITY,)

    def test_distant_dates_are_not_proximity(self) -> None:
        candidate = make_candidate(possible_event_date=date(2026, 1, 1))
        story = make_story(event_date=date(2026, 12, 1))

        reasons = shortlist_stories(candidate, [story])[0].reasons

        assert MatchReason.DATE_PROXIMITY not in reasons

    def test_an_unknown_date_is_never_proximity(self) -> None:
        candidate = make_candidate(possible_event_date=None)
        story = make_story(event_date=None)

        reasons = shortlist_stories(candidate, [story])[0].reasons

        assert MatchReason.DATE_PROXIMITY not in reasons

    def test_a_single_shared_word_is_not_title_overlap(self) -> None:
        candidate = make_candidate(
            entities=(), countries=(), corridors=(), event_type="FLEET_ORDER", headline="Service"
        )
        story = make_story(
            entities=(),
            geographies=(),
            corridors=(),
            event_type="BLANK_SAILING",
            canonical_title="Service",
            event_date=None,
        )

        assert shortlist_stories(candidate, [story]) == ()


class TestRankingAndLimit:
    def test_never_returns_more_than_the_limit(self) -> None:
        candidate = make_candidate()
        stories = [make_story() for _ in range(9)]

        assert len(shortlist_stories(candidate, stories, limit=5)) == 5

    def test_the_default_limit_is_five(self) -> None:
        candidate = make_candidate()
        stories = [make_story() for _ in range(9)]

        assert len(shortlist_stories(candidate, stories)) == 5

    def test_stronger_matches_rank_first(self) -> None:
        candidate = make_candidate()
        weak = make_story(
            entities=("Example Carrier",),
            geographies=(),
            corridors=(),
            event_type="BLANK_SAILING",
            canonical_title="Unrelated blank sailing",
            event_date=None,
        )
        strong = make_story()

        ranked = shortlist_stories(candidate, [weak, strong])

        assert ranked[0].event_id == strong.event_id
        assert len(ranked[0].reasons) > len(ranked[1].reasons)

    def test_ranking_is_deterministic(self) -> None:
        candidate = make_candidate()
        stories = [make_story() for _ in range(6)]

        first = shortlist_stories(candidate, stories)
        second = shortlist_stories(candidate, list(reversed(stories)))

        assert [m.event_id for m in first] == [m.event_id for m in second]

    def test_a_zero_limit_returns_nothing(self) -> None:
        assert shortlist_stories(make_candidate(), [make_story()], limit=0) == ()

    def test_the_whole_ledger_is_never_returned(self) -> None:
        # The guarantee that the full ledger never reaches a model starts
        # here: whatever its size, at most `limit` stories leave this call.
        candidate = make_candidate()
        ledger_contents = [make_story() for _ in range(50)]

        assert len(shortlist_stories(candidate, ledger_contents, limit=5)) == 5
