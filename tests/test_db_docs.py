"""The database documentation says what the tests prove."""

import re
from pathlib import Path

import pytest

from daily_digest.shadow.postgres import ADVISORY_LOCK_KEY, VERDICTS_IN_ORDER

DOCUMENTS = ("docs/operations/database.md", "docs/DATABASE_RUNTIME_ARCHITECTURE_V2.md")


def squeezed(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


@pytest.mark.parametrize("document", DOCUMENTS)
def test_the_documented_verdict_order_is_the_one_the_tests_read_back_in(
    repo_root: Path, document: str
) -> None:
    # The query is the contract for the future store: run order, domain position,
    # verification order. If it changes, the documents and the tests change together.
    text = (repo_root / document).read_text(encoding="utf-8")

    assert squeezed(VERDICTS_IN_ORDER) in squeezed(text)


def test_the_schema_is_documented_as_amended_before_it_was_frozen(repo_root: Path) -> None:
    text = (repo_root / DOCUMENTS[1]).read_text(encoding="utf-8")

    assert "story_milestones.candidate_id` is removed" in text
    assert "Amended before migration 0001 was frozen" in text


def test_the_runtime_lock_key_is_the_documented_constant(repo_root: Path) -> None:
    # Every state-changing command takes this one key; changing it would let an old and a
    # new version of the code run at once. It is documented, so changing it is deliberate.
    assert ADVISORY_LOCK_KEY == 0x444452756E74696D == int.from_bytes(b"DDRuntim", "big")
    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")
    assert "DDRuntim" in text and "0x444452756E74696D" in text


def test_the_telemetry_stages_and_tables_are_documented(repo_root: Path) -> None:
    from daily_digest.telemetry.context import Stage

    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")

    assert "provider_calls" in text and "0002_provider_call_telemetry" in text
    for stage in Stage:
        assert f"`{stage.value}`" in text, stage
    assert "ADR-0032" in text and "estimated_cost_usd" in text


def test_the_telemetry_semantics_the_review_pinned_are_documented(repo_root: Path) -> None:
    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")

    assert "One row is one\n`httpx.Client.send` invocation" in text and "redirects" in text
    assert "ROUND_HALF_EVEN" in text and "eight decimal places" in text
    assert "`load_pricing_config(config_dir)`" in text and "part of the recorded" in text
    assert "`provider/product/tier/band@effective_from#digest`" in text
    assert "omits `cached_tokens` altogether is **unpriced**" in text


def test_the_postgres_runtime_wiring_is_documented(repo_root: Path) -> None:
    from daily_digest.shadow.__main__ import RUNTIME_DSN_ENV
    from daily_digest.shadow.records import EXIT_CODES, Outcome

    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")
    runbook = (repo_root / "docs/operations/shadow_runbook.md").read_text(encoding="utf-8")

    assert RUNTIME_DSN_ENV == "DAILYDIGEST_RUNTIME_DATABASE_URL" and RUNTIME_DSN_ENV in text
    assert "--runtime postgres" in text and "`--runtime git` is the default" in text
    assert "A command never migrates" in text and "migration(s) behind" in text
    assert "RUNTIME_BUSY" in text and EXIT_CODES[Outcome.RUNTIME_BUSY] == 9
    assert "`RUNTIME_BUSY` | 9" in runbook
    assert "UNCERTAIN" in text and "ALREADY_COMPLETED" in text
    assert "release-identity collision is never waivable" in text
    assert "service_tier" in text and "No production or shadow database exists" in text
    env_example = (repo_root / ".env.example").read_text(encoding="utf-8")
    assert f"{RUNTIME_DSN_ENV}=" in env_example and "postgresql://" not in env_example


def test_the_exit_code_list_in_the_architecture_includes_runtime_busy(repo_root: Path) -> None:
    from daily_digest.shadow.records import EXIT_CODES, Outcome

    text = (repo_root / "docs/architecture.md").read_text(encoding="utf-8")

    assert EXIT_CODES[Outcome.RUNTIME_BUSY] == 9
    assert "9 RUNTIME_BUSY" in text and "advisory lock" in text
    for code, outcome in ((8, Outcome.WAITING_ON_DAILY), (7, Outcome.FAILED_STATE_PERSISTENCE)):
        assert f"{code} {outcome}" in text  # the existing codes are unchanged


def test_the_uncertain_persistence_advice_is_documented_per_outcome(repo_root: Path) -> None:
    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")

    assert "a **completed** run" in text and "a **failed or blocked attempt**" in text
    assert "a **control change**" in text and "inspect `status` first" in text


def test_the_importer_is_documented_with_its_gaps(repo_root: Path) -> None:
    from daily_digest.shadow.importer import GAPS

    text = (repo_root / DOCUMENTS[0]).read_text(encoding="utf-8")

    assert "## Importing Git state into PostgreSQL" in text
    assert "import-state --source-dir" in text and "verify-import --source-dir" in text
    assert "not a cutover" in text and "never a live working tree" in text
    assert "Empty-target rule" in text and "One transaction" in text
    assert "runtime role" in text and "is produced by exactly one verdict" in text
    assert "imports.checksums.gaps" in text and "run_tokens" in text
    assert len(GAPS) >= 8 and all(isinstance(gap, str) and gap for gap in GAPS)
    assert "Verified on the real M9B state" in text
    assert "`--dry-run`" in text and "`--allow-plain-directory`" in text
    assert "git ls-tree -r HEAD" in text and "--no-optional-locks" in text
    assert "column by column" in text and "deterministic bootstrap" in text
    assert "never a live working tree" in text


# ---------------------------------------------------------------------------
# The production foundation (nothing here is run; the documents are the procedure)
# ---------------------------------------------------------------------------

PRODUCTION_DOCUMENTS = (
    "docs/operations/vps_production.md",
    "docs/operations/backup_restore.md",
    "docs/operations/cutover.md",
)


def test_the_production_documents_exist_and_every_deploy_file_they_name_exists(
    repo_root: Path,
) -> None:
    for document in PRODUCTION_DOCUMENTS:
        text = (repo_root / document).read_text(encoding="utf-8")
        for name in set(
            re.findall(r"deploy/[A-Za-z0-9_./{},-]+\.(?:sh|sql|service|timer|example)", text)
        ):
            if "{" in name:
                continue
            assert (repo_root / name).exists(), f"{document} names {name}"


def test_the_vps_document_states_the_decisions(repo_root: Path) -> None:
    text = squeezed((repo_root / PRODUCTION_DOCUMENTS[0]).read_text(encoding="utf-8"))

    assert "prepared, not installed" in text
    assert (
        "`PostgreSQL 16 tests`" in text
        and "REQUIRED before the V2 PostgreSQL runtime merges" in text
    )
    assert "/home/pj/dailydigest/" in text and "Under `pj`, no dedicated service user yet" in text
    assert "`dailydigest_prod`" in text and "`dailydigest_prod_app`" in text
    assert "`dailydigest_prod_migrate`" in text and "`pg_read_all_data`" in text
    assert "Never granted: `DELETE`, `TRUNCATE`" in text
    assert "PostgreSQL stays local-only" in text and "No firewall rule is added" in text
    assert "`idle_session_timeout`" in text and "Keep off" in text
    assert "No automatic retry, anywhere" in text and "UNCERTAIN" in text and "exit 9" in text
    assert "`Persistent=true`" in text and "Asia/Dubai" in text and "`TimeoutStartSec=4h`" in text
    assert "EnvironmentFile=" in text and "journalctl -u dailydigest-daily.service" in text
    assert "Not validated here" in text


def test_the_backup_document_covers_both_halves_and_a_restore_only_into_a_disposable_database(
    repo_root: Path,
) -> None:
    text = squeezed((repo_root / PRODUCTION_DOCUMENTS[1]).read_text(encoding="utf-8"))

    assert "the PostgreSQL dump" in text and "the artefact archive" in text
    assert "A database dump alone is therefore enough to *run*, but not to *review*" in text
    assert "Never restore over production" in text and "dailydigest_restore_check" in text
    assert "`.sha256` matches" in text and "no `--clean`" in text
    assert "python -m daily_digest.db status" in text and "verify-import" in text
    assert "The scripts delete nothing" in text and "Off-host copy" in text


def test_the_cutover_runbook_is_ordered_and_conservative(repo_root: Path) -> None:
    text = (repo_root / PRODUCTION_DOCUMENTS[2]).read_text(encoding="utf-8")
    flat = squeezed(text)

    assert "Nothing in this document has been executed" in flat
    assert "no dual-write" in flat and "no Git↔PostgreSQL synchronisation" in flat
    order = [
        "### 1. Pre-cutover checks",
        "create_production_database.sql",
        "db migrate",
        "### 7. Rehearse the import",
        "### 8. Stop the Git schedule",
        "import-state --source-dir $FINAL --dry-run",
        "import-state --source-dir $FINAL ",
        "verify-import --source-dir $FINAL",
        "ALREADY_COMPLETED",
        "rsync -a --dry-run",
        "### 11. The pre-run backup",
        "### 12. Run it",
        "### 13. Inspect it",
        "### 14. The service-tier check",
        "enable --now dailydigest-daily.timer",
        "enable --now dailydigest-weekly.timer",
    ]
    positions = [text.index(item) for item in order]
    assert positions == sorted(positions), "the cutover steps are out of order"
    assert "The first PostgreSQL Daily is manual, with the timers disabled" in flat
    assert "service_tier" in text and "do **not** change provider behaviour" in flat
    assert "Before any PostgreSQL-backed live run" in flat
    assert "After the first PostgreSQL live run: Git and PostgreSQL have diverged" in flat
    assert "STOP AND DIAGNOSE" in flat and "Do **not** re-enable the GitHub schedule" in flat
    assert "data-authority decision" in flat
    assert (
        f"classid = {ADVISORY_LOCK_KEY >> 32} AND objid = {ADVISORY_LOCK_KEY & 0xFFFFFFFF}" in text
    )


def test_claude_md_and_the_adr_record_the_production_foundation(repo_root: Path) -> None:
    claude = squeezed((repo_root / "CLAUDE.md").read_text(encoding="utf-8"))
    adr = squeezed(
        (repo_root / "docs/decisions/0031-v2-postgresql-vps-runtime-persistence.md").read_text(
            encoding="utf-8"
        )
    )

    assert "`PostgreSQL 16 tests`" in claude and "required check" in claude
    assert "one authority at a time" in claude and "no automatic retry" in claude
    assert "Amendment (production foundation)" in adr
    assert "Runtime under the existing `pj` account" in adr


# ---------------------------------------------------------------------------
# The six reviewed corrections to the cutover documentation
# ---------------------------------------------------------------------------


def cutover(repo_root: Path) -> str:
    return (repo_root / PRODUCTION_DOCUMENTS[2]).read_text(encoding="utf-8")


def hba_block(repo_root: Path) -> list[str]:
    text = (repo_root / PRODUCTION_DOCUMENTS[0]).read_text(encoding="utf-8")
    match = re.search(
        r"# --- DailyDigest production isolation.*?# --- end DailyDigest production isolation ---",
        text,
        re.S,
    )
    assert match is not None
    return [
        line.strip()
        for line in match.group(0).splitlines()
        if line.strip() and not line.strip().startswith("#")
    ]


def test_the_daily_catch_up_wording_is_the_actual_behaviour(repo_root: Path) -> None:
    vps = squeezed((repo_root / PRODUCTION_DOCUMENTS[0]).read_text(encoding="utf-8"))
    runbook = squeezed(cutover(repo_root))
    timer = squeezed((repo_root / "deploy/systemd/dailydigest-daily.timer").read_text("utf-8"))

    for text in (vps, runbook, timer):
        assert "BLOCKED" in text and "out of order" in text.replace("out-of-order", "out of order")
        assert "abandon" in text
    assert "A dateless Daily runs *today*" in vps and "does **not** block it" in vps
    assert "BEFORE any later day is allowed to complete" in vps
    assert "`Persistent=` does not cause this" in vps
    assert "**in chronological order, BEFORE allowing any later day to complete**" in runbook
    assert "run them by hand with > `--date YYYY-MM-DD`" in runbook
    assert "If today's run date (Asia/Dubai) is exactly the next Daily due" in runbook
    assert "Otherwise do not start the unit" in runbook
    assert "It is NOT a backfill" in timer and "does NOT block it" in timer
    # the claims that were wrong must not come back
    for wrong in (
        "is refused before any provider call",
        "refused before any provider is called",
        "A day cannot run ahead of an unfinished earlier one",
    ):
        assert wrong not in vps + runbook + timer


def test_an_off_host_backup_is_a_required_cutover_gate(repo_root: Path) -> None:
    text = cutover(repo_root)
    flat = squeezed(text)
    backup = squeezed((repo_root / PRODUCTION_DOCUMENTS[1]).read_text(encoding="utf-8"))

    gate = text.index("### Go / no-go gate (before Phase 2)")
    freeze = text.index("### 8. Stop the Git schedule")
    assert gate < freeze, "the gate comes before the Git schedule is touched"
    assert "Any unticked box is NO-GO" in flat and "Local backups alone are NO-GO" in flat
    assert "an off-host destination has been **selected**" in flat
    assert "a database + artefact pair has been taken" in flat and "**copied there**" in flat
    assert "the copy is **verified**" in flat
    step11 = squeezed(text[text.index("### 11.") : text.index("### 12.")])
    assert "**Copy this pair off the VPS and verify the copy. This is a gate" in step11
    assert "sha256sum --check <name>.dump.sha256" in step11
    assert "Off-host copy is a REQUIRED gate before cutover" in backup
    assert "local staged backup → verified off-host copy" in backup
    assert "Nothing here implements the copy or any cloud integration" in backup
    assert "a deliberate gap" not in backup


def test_the_freeze_disables_first_proves_idle_and_rechecks_final_sha(repo_root: Path) -> None:
    text = cutover(repo_root)
    step8 = text[text.index("### 8. Stop the Git schedule") : text.index("### 9. The final import")]

    order = [
        "**Disable the schedule first:**",
        "gh workflow disable shadow.yml",
        "for state in in_progress queued waiting requested pending",
        "gh run list --workflow shadow.yml --status",
        "FINAL_SHA=$(git -C $APP ls-remote origin refs/heads/shadow-state",
        "frozen() {",
        'git -C $FINAL checkout --detach "$FINAL_SHA"',
        "immediately",
    ]
    positions = [step8.index(item) for item in order]
    assert positions == sorted(positions), "disable, prove idle, record, check out, re-check"
    flat = squeezed(step8)
    assert (
        "make a last Git-backed mutation of `shadow-state` impossible between the freeze and the "
        "PostgreSQL import"
    ) in flat
    assert "wait for it** (do not cancel it)" in flat
    assert (
        "before the production import (step 9)" in flat
        and "before the first PostgreSQL-backed live Daily (step 12)" in flat
    )
    step9 = text[text.index("### 9. The final import") : text.index("### 10.")]
    step12 = text[text.index("### 12. Run it") : text.index("### 13.")]
    assert "frozen " in step9.split("```")[1].splitlines()[1]
    assert "`frozen` (step 8, item 5" in step12
    # the old, racy order is gone
    assert "1. Wait for any running `Shadow run` workflow to finish" not in text


def test_the_production_login_access_is_documented_truthfully_and_isolated_by_pg_hba(
    repo_root: Path,
) -> None:
    vps = squeezed((repo_root / PRODUCTION_DOCUMENTS[0]).read_text(encoding="utf-8"))
    runbook = squeezed(cutover(repo_root))
    database = squeezed((repo_root / "docs/operations/database.md").read_text(encoding="utf-8"))

    assert "Revoking `PUBLIC`'s access does not prevent this" in vps
    assert "`dailydigest_dev` and `dailydigest_test`" in vps
    assert "REQUIRED cutover step, not optional hardening" in vps
    assert "optional hardening at cutover, do the same" not in vps
    assert "A caveat that `CONNECT` and `PUBLIC` cannot fix" in database
    assert "### 4a. Isolate the production logins" in cutover(repo_root)
    assert "**This is a required step, not optional hardening.**" in runbook
    assert "`pg_hba.conf rejects connection`" in runbook

    block = hba_block(repo_root)
    kinds = [(line.split()[0], line.split()[-1]) for line in block]
    assert kinds == [
        ("host", "scram-sha-256"),
        ("host", "scram-sha-256"),
        ("host", "reject"),
        ("host", "reject"),
        ("local", "reject"),
        ("host", "reject"),
        ("host", "reject"),
    ], "allow on the production database first, reject everywhere else, then reject others there"
    logins = "dailydigest_prod_migrate,dailydigest_prod_app,dailydigest_prod_backup"
    assert all(logins in line for line in block[:5])
    assert block[0].split()[1] == "dailydigest_prod,/^dailydigest_restore_.*$"
    assert block[2].split()[1] == "all" and block[5].split()[1] == "dailydigest_prod"
    assert block[5].split()[2] == "all" and block[6].split()[2] == "all"
    # applied before Ubuntu's catch-alls, with a saved copy, a syntax check and a reload
    for command in (
        "pg_hba.conf.pre-dailydigest",
        "pg_hba_file_rules WHERE error IS NOT NULL",
        "systemctl reload postgresql",
        "pg_hba.conf rejects connection",
    ):
        assert command in vps
    runbook_text = cutover(repo_root)
    assert runbook_text.index("### 4a.") < runbook_text.index("### 5. Migrate")
    assert '-w "postgresql://dailydigest_prod_app@127.0.0.1:5432/dailydigest_prod"' in (
        repo_root / PRODUCTION_DOCUMENTS[0]
    ).read_text(encoding="utf-8")
    sql = (repo_root / "deploy/sql/create_production_database.sql").read_text(encoding="utf-8")
    assert "STEP 4a" in sql and "does not remove it" in sql


def test_secrets_never_enter_the_cutover_transcript(repo_root: Path) -> None:
    text = cutover(repo_root)
    flat = squeezed(text)
    step3 = text[text.index("### 3. Create the production database") : text.index("### 4a.")]

    assert "secrets never enter a transcript" in flat
    assert "type `exit` to end it before step 3 begins" in flat.replace("**", "")
    assert "SECRET STEP" in step3 and "NO TRANSCRIPT" in step3
    assert "cutover-A-" in text and "cutover-B-" in text
    assert (
        text.index("cutover-A-")
        < text.index("### 3.")
        < text.index("cutover-B-", text.index("### 3."))
    )
    assert "END OF THE SECRET STEPS" in text
    assert (
        "grep -rIlE 'sk-[A-Za-z0-9_-]{16,}|:dailydigest_prod_(app|migrate|backup):' $ROOT/logs"
        in text
    )
    # the commands never print a password or a secret file (the prose may forbid them)
    commands = [
        line.strip()
        for block in re.findall(r"```(?:bash|text)?\n(.*?)```", text, re.S)
        for line in block.splitlines()
    ]
    for stripped in commands:
        assert not stripped.startswith("openssl rand"), stripped
        assert not re.match(
            r"(cat|less|more|echo|printenv|env)\b.*(\.env|pgpass|PASSWORD|KEY)", stripped
        ), stripped
        assert ">> ~/.pgpass" not in stripped and not stripped.startswith("set -x"), stripped
    assert "in this terminal: never print one with `openssl rand`" in flat
    assert "Write the passfiles **with an editor**" in flat


def test_the_post_divergence_rollback_is_conservative(repo_root: Path) -> None:
    text = cutover(repo_root)
    section = text[text.index("### After the first PostgreSQL live run") :]
    flat = squeezed(section)

    assert "STOP AND DIAGNOSE" in flat and 'not "switch Git back on"' in flat
    assert "Do **not** re-enable the GitHub schedule" in flat
    assert (
        "no reverse importer, no dual-write and no automatic PostgreSQL → Git synchronisation"
        in flat
    )
    order = [
        "Determine which PostgreSQL-only Daily windows exist",
        "deliberately discarded or reconstructed",
        "manually and in chronological order",
        "Verify the resulting Story and runtime state",
        "Record the authority-transition decision",
        "Only then re-enable the Git schedule",
    ]
    positions = [flat.index(item) for item in order]
    assert positions == sorted(positions)
    assert "Git becomes the authority again" not in text
    assert "Mind the missed-day rule on the Git runtime too" in squeezed(text)
