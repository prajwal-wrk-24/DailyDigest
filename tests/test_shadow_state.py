"""Shadow run identity, records and Git-backed persistence (Milestone 9A).

Git persistence is tested offline against a temporary bare remote: separate
clones stand in for separate scheduled runners.
"""

from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
import pytest
from pydantic import ValidationError

from daily_digest.config.schema import ShadowConfig
from daily_digest.models.digest import ReportingWindow
from daily_digest.models.enums import MonitoringDomain
from daily_digest.providers.base import SearchRequest
from daily_digest.providers.errors import (
    ProviderAuthError,
    ProviderQuotaExhaustedError,
    ProviderResponseError,
)
from daily_digest.providers.model import ModelRequest
from daily_digest.reporting.schema import DailyDigestDraft
from daily_digest.shadow.gitstate import (
    MARKER_FILENAME,
    GitStateStore,
    LocalStateStore,
    StatePersistenceError,
)
from daily_digest.shadow.pipeline import SYSTEMIC_FAILURE_MINIMUM, StageFailedError, _all_failed
from daily_digest.shadow.providers import (
    FailFastModelProvider,
    FailFastSearchProvider,
    RunAbortedError,
)
from daily_digest.shadow.records import (
    EXIT_CODES,
    STATUS_OF,
    Attempt,
    Outcome,
    RunKind,
    RunRecord,
    RunStatus,
    blocked_dailies,
    completed_dailies,
    daily_run_id,
    latest_closed_week_end,
    load_records,
    timezone_slug,
    weekly_run_id,
    weekly_window,
    write_record,
)
from tests.factories_openai import mock_model_provider
from tests.factories_search import mock_provider
from tests.factories_shadow import clone, git, git_remote

DUBAI = ZoneInfo("Asia/Dubai")
NOW = datetime(2026, 10, 1, 1, 0, tzinfo=UTC)


class TestIdentity:
    def test_daily_and_weekly_ids_name_kind_window_timezone_and_mode(self) -> None:
        assert timezone_slug("Asia/Dubai") == "asia-dubai"
        assert daily_run_id(date(2026, 10, 1), timezone="Asia/Dubai") == (
            "shadow-daily-2026-10-01-asia-dubai"
        )
        window = weekly_window(date(2026, 10, 4), timezone="Asia/Dubai", week_ends_on="sunday")
        assert weekly_run_id(window) == "shadow-weekly-2026-09-27-2026-10-04-asia-dubai"
        assert window.local(window.start) == datetime(2026, 9, 27, tzinfo=DUBAI)

    def test_a_weekly_window_must_end_on_the_configured_day(self) -> None:
        with pytest.raises(ValueError, match="thursday"):
            weekly_window(date(2026, 10, 1), timezone="Asia/Dubai", week_ends_on="sunday")

    @pytest.mark.parametrize(
        ("now", "expected"),
        [
            (datetime(2026, 10, 3, 19, 59, tzinfo=UTC), date(2026, 9, 27)),  # Sat 23:59 Dubai
            (datetime(2026, 10, 3, 20, 0, tzinfo=UTC), date(2026, 10, 4)),  # Sun 00:00 Dubai
            (datetime(2026, 10, 6, 8, 0, tzinfo=UTC), date(2026, 10, 4)),
        ],
    )
    def test_the_latest_closed_week_is_read_in_dubai(self, now: datetime, expected: date) -> None:
        got = latest_closed_week_end(now, timezone="Asia/Dubai", week_ends_on="sunday")
        assert got == expected

    def test_every_outcome_has_an_exit_code_and_success_is_zero_only_when_settled(self) -> None:
        assert set(EXIT_CODES) == set(Outcome)
        zero = {o for o, code in EXIT_CODES.items() if code == 0}
        assert zero == {Outcome.COMPLETED, Outcome.ALREADY_COMPLETED, Outcome.ABANDONED}
        assert len({c for c in EXIT_CODES.values() if c}) == len(Outcome) - 3
        assert STATUS_OF[Outcome.BLOCKED_COLLISION] is RunStatus.BLOCKED

    def test_the_shadow_branch_can_never_be_main(self) -> None:
        with pytest.raises(ValidationError):
            ShadowConfig(state_branch="main")
        assert ShadowConfig().state_branch == "shadow-state"


def _record(
    run_id: str, status: RunStatus, *, day: int, kind: RunKind = RunKind.DAILY
) -> RunRecord:
    end = datetime(2026, 10, day, 1, 0, tzinfo=UTC)
    return RunRecord(
        run_id=run_id,
        kind=kind,
        timezone="Asia/Dubai",
        run_date=date(2026, 10, day),
        status=status,
        window=ReportingWindow.ending(end, timezone="Asia/Dubai")
        if status is RunStatus.COMPLETED
        else None,
        config_fingerprint="f",
        attempts=(Attempt(number=1, started_at=end, finished_at=end, outcome=Outcome.COMPLETED),),
    )


class TestRecords:
    def test_records_round_trip_and_order(self, tmp_path: Path) -> None:
        for record in (
            _record("d3", RunStatus.COMPLETED, day=3),
            _record("d1", RunStatus.COMPLETED, day=1),
            _record("d2", RunStatus.BLOCKED, day=2),
            _record("w", RunStatus.COMPLETED, day=4, kind=RunKind.WEEKLY),
        ):
            write_record(tmp_path, record)
        records = load_records(tmp_path)

        assert set(records) == {"d1", "d2", "d3", "w"}
        assert [r.run_id for r in completed_dailies(records)] == ["d1", "d3"]
        assert [r.run_id for r in blocked_dailies(records, other_than="x")] == ["d2"]
        assert blocked_dailies(records, other_than="d2") == []
        assert not list(tmp_path.rglob("*.tmp"))

    def test_no_records_is_empty(self, tmp_path: Path) -> None:
        assert load_records(tmp_path) == {}


class TestLocalStore:
    def test_an_uninitialised_directory_is_refused(self, tmp_path: Path) -> None:
        with pytest.raises(StatePersistenceError, match="init"):
            LocalStateStore(tmp_path).verify()

    def test_it_persists_nothing(self, tmp_path: Path) -> None:
        (tmp_path / MARKER_FILENAME).write_text("{}", encoding="utf-8")
        store = LocalStateStore(tmp_path)
        assert store.verify() is None
        assert store.persist("m", base=None) is None


class TestGitStore:
    def test_state_persists_across_separate_runners(self, tmp_path: Path) -> None:
        remote, first = git_remote(tmp_path)
        base = first.verify()
        (first.root / "state" / "story_ledger.jsonl").write_text('{"x": 1}\n', encoding="utf-8")

        commit = first.persist("shadow: day 1", base=base)

        second = GitStateStore(clone(remote, tmp_path / "runner-2"), branch="shadow-state")
        assert second.verify() == commit
        assert (second.root / "state" / "story_ledger.jsonl").read_text() == '{"x": 1}\n'
        assert git("log", "-1", "--format=%s", cwd=second.root) == "shadow: day 1"
        assert git("log", "-1", "--format=%an", cwd=second.root) == "daily-digest shadow"

    def test_a_stale_base_is_refused_and_the_other_runs_state_stands(self, tmp_path: Path) -> None:
        remote, first = git_remote(tmp_path)
        second = GitStateStore(clone(remote, tmp_path / "runner-2"), branch="shadow-state")
        base = first.verify()
        assert second.verify() == base
        (first.root / "a.txt").write_text("first", encoding="utf-8")
        winner = first.persist("first", base=base)
        (second.root / "b.txt").write_text("second", encoding="utf-8")

        with pytest.raises(StatePersistenceError, match="moved"):
            second.persist("second", base=base)

        assert git("ls-remote", str(remote), "shadow-state").split()[0] == winner

    def test_a_push_rejected_after_the_check_is_refused_without_force(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        remote, first = git_remote(tmp_path)
        second = GitStateStore(clone(remote, tmp_path / "runner-2"), branch="shadow-state")
        base = second.verify()
        (first.root / "a.txt").write_text("first", encoding="utf-8")
        winner = first.persist("first", base=base)
        monkeypatch.setattr(second, "_remote_head", lambda: base)  # the race: checked too early
        (second.root / "b.txt").write_text("second", encoding="utf-8")

        with pytest.raises(StatePersistenceError, match="push"):
            second.persist("second", base=base)

        assert git("ls-remote", str(remote), "shadow-state").split()[0] == winner

    def test_verify_refuses_unsafe_checkouts(self, tmp_path: Path) -> None:
        remote, store = git_remote(tmp_path)
        with pytest.raises(StatePersistenceError, match="does not exist"):
            GitStateStore(tmp_path / "missing", branch="shadow-state").verify()
        with pytest.raises(StatePersistenceError, match="top of a Git checkout"):
            GitStateStore(store.root / "state", branch="shadow-state").verify()
        with pytest.raises(StatePersistenceError, match="not the shadow branch"):
            GitStateStore(store.root, branch="other").verify()
        (store.root / "stray.txt").write_text("x", encoding="utf-8")
        with pytest.raises(StatePersistenceError, match="uncommitted"):
            store.verify()
        (store.root / "stray.txt").unlink()
        (store.root / ".staging").mkdir()
        (store.root / ".staging" / "ledger.jsonl").write_text("x", encoding="utf-8")
        assert store.verify()  # the staging directory is ignored on the branch
        # Behind the remote: another runner pushed since this checkout.
        other = GitStateStore(clone(remote, tmp_path / "runner-2"), branch="shadow-state")
        other_base = other.verify()
        (other.root / "a.txt").write_text("a", encoding="utf-8")
        other.persist("other", base=other_base)
        with pytest.raises(StatePersistenceError, match="check out the remote's head"):
            store.verify()

    def test_a_checkout_without_the_marker_is_not_shadow_state(self, tmp_path: Path) -> None:
        _, store = git_remote(tmp_path)
        git("rm", "--quiet", MARKER_FILENAME, cwd=store.root)
        git(
            "-c", "user.name=t", "-c", "user.email=t@example.com",
            "commit", "--quiet", "-m", "drop marker", cwd=store.root,
        )  # fmt: skip
        with pytest.raises(StatePersistenceError, match="not initialised"):
            store.verify()

    def test_initialise_happens_once(self, tmp_path: Path) -> None:
        remote, store = git_remote(tmp_path)
        with pytest.raises(StatePersistenceError, match="already has commits"):
            store.initialise()
        fresh = tmp_path / "fresh"
        git("init", "--quiet", "-b", "shadow-state", str(fresh))
        git("remote", "add", "origin", str(remote), cwd=fresh)
        with pytest.raises(StatePersistenceError, match="already has a shadow-state branch"):
            GitStateStore(fresh, branch="shadow-state").initialise()

    def test_a_git_failure_is_a_persistence_error(self, tmp_path: Path) -> None:
        _, store = git_remote(tmp_path)
        broken = GitStateStore(store.root, branch="shadow-state", remote="nowhere")
        with pytest.raises(StatePersistenceError, match="git ls-remote"):
            broken.verify()


class TestFailFast:
    def test_search_passes_item_failures_and_aborts_on_account_failures(self) -> None:
        request = SearchRequest(query="q")
        ok, _ = mock_provider(httpx.Response(200, json={"web": {"results": []}}))
        assert FailFastSearchProvider(ok, stage="search").search(request, query_id="q")
        bad, _ = mock_provider(httpx.Response(418, text="teapot"))
        with pytest.raises(ProviderResponseError):
            FailFastSearchProvider(bad, stage="search").search(request, query_id="q")
        dead, _ = mock_provider(httpx.Response(401, text="{}"))
        wrapped = FailFastSearchProvider(dead, stage="search")
        assert wrapped.name == "brave"
        with pytest.raises(RunAbortedError) as caught:
            wrapped.search(request, query_id="q")
        assert isinstance(caught.value.error, ProviderAuthError)
        assert caught.value.classification == "auth"
        assert caught.value.attempts is None
        assert caught.value.stage == "search"

    def test_model_passes_item_failures_and_aborts_on_exhausted_quota(self) -> None:
        request = ModelRequest(instructions="x", input="y")
        refused, _ = mock_model_provider(httpx.Response(200, text="{{"), max_attempts=1)
        with pytest.raises(ProviderResponseError):
            FailFastModelProvider(refused, stage="daily_writer").generate(
                request, response_model=DailyDigestDraft, call_id="c"
            )
        body = '{"error": {"code": "insufficient_quota"}}'
        spent, requests = mock_model_provider(httpx.Response(429, text=body), max_attempts=3)
        with pytest.raises(RunAbortedError) as caught:
            FailFastModelProvider(spent, stage="extraction").generate(
                request, response_model=DailyDigestDraft, call_id="c"
            )
        assert isinstance(caught.value.error, ProviderQuotaExhaustedError)
        assert caught.value.attempts == 1
        assert len(requests) == 1
        assert not isinstance(caught.value, ProviderAuthError)


class TestSystemicFailure:
    def test_a_stage_fails_only_when_enough_items_all_failed(self) -> None:
        domain = MonitoringDomain.LOGISTICS
        _all_failed(domain, "extraction", 2, ["a", "b"])  # too few to tell
        _all_failed(domain, "extraction", 5, ["a"] * 4)  # one succeeded
        with pytest.raises(StageFailedError, match="every extraction item failed"):
            _all_failed(domain, "extraction", SYSTEMIC_FAILURE_MINIMUM, ["a"] * 3)
