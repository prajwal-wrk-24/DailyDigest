"""Durable shadow state on a dedicated Git branch (Milestone 9A, ADR-0029).

A scheduled runner's disk is thrown away after every job, so shadow state
must live somewhere the next job can read. It lives where the canonical
Story Ledger's history already lives - Git - but on its own orphan branch
(``shadow.state_branch``, ``shadow-state`` by default), which is never merged
into ``main``. The job checks the branch out into its own directory, the run
works there, and the outcome is committed and pushed as one commit.

The rules that keep that safe:

* **Start from the remote's head.** :meth:`GitStateStore.verify` fetches the
  branch and refuses a checkout that is dirty, on another branch, not
  initialised as shadow state, or not at the remote's head.
* **Never overwrite.** :meth:`GitStateStore.persist` fetches again before
  pushing and refuses if the branch moved since the run started (another run
  got there first), then pushes without force: the push is itself a
  compare-and-swap, so a race lost between the check and the push is also
  refused. A refusal leaves the remote exactly as it was.
* **One commit per run outcome**, whose message names the run and its
  status, so ``git log`` on the branch is the audit trail.

:class:`LocalStateStore` is the same contract without Git, for development
and tests only: it persists nothing beyond the directory itself.

Both are :class:`~daily_digest.shadow.runtime.FileRuntimeStore` directories:
they inherit where state lives and add only how it is made durable.
"""

import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Final

from daily_digest.shadow.outcome import RunOutcome
from daily_digest.shadow.runtime import STAGING_DIRNAME, FileRuntimeStore

MARKER_FILENAME: Final = ".shadow-state"
"""Written by ``init``: a directory without it is not shadow state."""

BRANCH_GITIGNORE: Final = f"{STAGING_DIRNAME}/\n*.tmp\n"

COMMITTER: Final = ("daily-digest shadow", "shadow-runner@users.noreply.github.com")

BRANCH_README: Final = """# Shadow state (Milestone 9A, ADR-0029)

This branch is **not code** and is never merged into `main`. It holds the state
of the scheduled shadow runs: nothing here is delivered to anyone.

    state/story_ledger.jsonl        the shadow Story Ledger (never the canonical one)
    shadow_runs/<run_id>/record.json the durable run record: status, window, attempts
    shadow_runs/<run_id>/review.md   the human review packet for the run
    runs/<research_run_id>/          each domain run's artefacts
    digests/daily|weekly/...         the digests the runs produced

One commit per run outcome. Never edit these files by hand: an operator acts
only through `python -m daily_digest.shadow` (see docs/operations/shadow_runbook.md
on `main`).
"""


class StatePersistenceError(Exception):
    """The shadow state could not be read or written safely."""


class RuntimeBusyError(StatePersistenceError):
    """Another state-changing command holds the runtime lock; nothing was run.

    Raised by a store that serialises commands with a lock (PostgreSQL). The orchestrator
    reports it as ``RUNTIME_BUSY``, not as a persistence failure: nothing failed.
    """


class PersistenceOutcomeUncertainError(StatePersistenceError):
    """The connection failed while the final commit was in flight, so whether the outcome
    became durable is unknown. It is not a definite failure: the commit may have succeeded.
    Asking for the same window again finds out (a completed window is a no-op)."""


class LocalStateStore(FileRuntimeStore):
    """A plain directory. Development and tests only: nothing leaves the disk."""

    def verify(self) -> str | None:
        if not (self.root / MARKER_FILENAME).exists():
            raise StatePersistenceError(
                f"{self.root} is not initialised shadow state (no {MARKER_FILENAME}); "
                "run `python -m daily_digest.shadow init` first"
            )
        return None

    def persist(
        self, message: str, *, base: str | None, outcome: RunOutcome | None = None
    ) -> str | None:
        return None


def write_layout(root: Path, *, branch: str) -> None:
    """The files every shadow state starts with."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text(BRANCH_README, encoding="utf-8")
    (root / ".gitignore").write_text(BRANCH_GITIGNORE, encoding="utf-8")
    (root / MARKER_FILENAME).write_text(
        json.dumps(
            {"branch": branch, "created_at": datetime.now(UTC).isoformat(), "mode": "shadow"},
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    (root / "state").mkdir(exist_ok=True)
    (root / "state" / "story_ledger.jsonl").touch()


class GitStateStore(FileRuntimeStore):
    """A checkout of the shadow state branch that is pushed after every run."""

    def __init__(self, root: Path, *, branch: str, remote: str = "origin") -> None:
        super().__init__(root)
        self.branch = branch
        self.remote = remote

    def _git(self, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
        result = subprocess.run(
            ["git", "-C", str(self.root), *args],
            capture_output=True,
            text=True,
            check=False,
        )
        if check and result.returncode != 0:
            raise StatePersistenceError(
                f"git {' '.join(args)} failed: {(result.stderr or result.stdout).strip()}"
            )
        return result

    def _remote_head(self) -> str | None:
        """The branch's commit on the remote, or ``None`` if it has none."""
        listed = self._git("ls-remote", "--heads", self.remote, self.branch).stdout.split()
        return listed[0] if listed else None

    def _checkout_ok(self) -> None:
        if not self.root.is_dir():
            raise StatePersistenceError(f"{self.root} does not exist")
        top = self._git("rev-parse", "--show-toplevel").stdout.strip()
        if Path(top).resolve() != self.root.resolve():
            raise StatePersistenceError(f"{self.root} is not the top of a Git checkout")
        current = self._git("symbolic-ref", "--short", "HEAD").stdout.strip()
        if current != self.branch:
            raise StatePersistenceError(
                f"{self.root} is on branch {current!r}, not the shadow branch {self.branch!r}"
            )

    def verify(self) -> str:
        self._checkout_ok()
        if not (self.root / MARKER_FILENAME).exists():
            raise StatePersistenceError(
                f"{self.root} is not initialised shadow state (no {MARKER_FILENAME})"
            )
        if self._git("status", "--porcelain").stdout.strip():
            raise StatePersistenceError(f"{self.root} has uncommitted changes; refusing to run")
        head = self._git("rev-parse", "HEAD").stdout.strip()
        remote = self._remote_head()
        if remote != head:
            raise StatePersistenceError(
                f"{self.root} is at {head[:12]} but {self.remote}/{self.branch} is at "
                f"{(remote or 'nothing')[:12]}; check out the remote's head and retry"
            )
        return head

    def persist(self, message: str, *, base: str | None, outcome: RunOutcome | None = None) -> str:
        """Commit everything and push it, only on top of ``base``. The commit is the
        record: ``outcome`` is not needed."""
        remote = self._remote_head()
        if remote != base:
            raise StatePersistenceError(
                f"{self.remote}/{self.branch} moved from {(base or 'nothing')[:12]} to "
                f"{(remote or 'nothing')[:12]} while this run was working; nothing was "
                "pushed, and the other run's state stands"
            )
        self._git("add", "--all")
        name, email = COMMITTER
        self._git(
            "-c", f"user.name={name}", "-c", f"user.email={email}",
            "commit", "--allow-empty", "--quiet", "-m", message,
        )  # fmt: skip
        self._git("push", "--quiet", self.remote, f"HEAD:refs/heads/{self.branch}")
        return self._git("rev-parse", "HEAD").stdout.strip()

    def initialise(self) -> str:
        """Create the branch's first commit and push it.

        The checkout must be on the shadow branch with no commits yet - for
        example ``git init -b shadow-state`` with ``origin`` added, or
        ``git worktree add --orphan -b shadow-state``. Refuses if the remote
        already has the branch: shadow state is created once.
        """
        self._checkout_ok()
        if self._git("rev-parse", "--verify", "--quiet", "HEAD", check=False).returncode == 0:
            raise StatePersistenceError(f"{self.branch} already has commits in {self.root}")
        if self._remote_head() is not None:
            raise StatePersistenceError(f"{self.remote} already has a {self.branch} branch")
        write_layout(self.root, branch=self.branch)
        return self.persist(f"shadow: initialise {self.branch}", base=None)
