"""End-to-end tests for ``.github/workflows/iteration-trigger.yml``.

The workflow reads a PR's comments, looks for the review bot's verdict and may
answer "cleared to squash merge" with the owner's token. Anyone can comment on
a public PR, so only the review bot's own comments may count.

The tests run the workflow's real shell script. A stub replaces ``gh``, so they
work offline and post nothing.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

WORKFLOW = (
    Path(__file__).resolve().parents[1]
    / ".github"
    / "workflows"
    / "iteration-trigger.yml"
)
STEP_NAME = "Compose and post summary"
REVIEW_BOT = "claude[bot]"
CLEARED = "cleared to squash merge"

# Replays canned API answers and saves the comment the script would post.
GH_STUB = """#!/usr/bin/env bash
set -euo pipefail
case "$*" in
  "api -X POST repos/o/r/issues/7/comments -f body="*)
    printf '%s' "${6#body=}" > "$STUB_DIR/posted.txt" ;;
  "api repos/o/r/issues/7/comments?per_page=100")
    cat "$STUB_DIR/comments_in.json" ;;
  "api repos/o/r/commits/abc123/check-runs?per_page=100")
    echo '{"check_runs": [{"conclusion": "success"}]}' ;;
  *) echo "unexpected gh call: $*" >&2; exit 2 ;;
esac
"""


def _comment(
    comment_id: int, login: str, verdict: str, user_type: str = "Bot"
) -> dict[str, Any]:
    """Build one PR comment in the shape GitHub's API returns."""
    return {
        "id": comment_id,
        "user": {"login": login, "type": user_type},
        "body": f"## Verdict\n{verdict}",
    }


def _run_trigger(tmp_path: Path, comments: list[dict[str, Any]]) -> str:
    """Run the workflow's script and return what it posted ("" if nothing)."""
    steps = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["nudge"][
        "steps"
    ]
    step = next(s for s in steps if s.get("name") == STEP_NAME)

    (tmp_path / "comments_in.json").write_text(json.dumps(comments), encoding="utf-8")
    stub = tmp_path / "gh"
    stub.write_text(GH_STUB, encoding="utf-8")
    stub.chmod(0o755)

    subprocess.run(
        ["bash", "-c", step["run"]],
        check=True,
        cwd=tmp_path,
        env={
            **os.environ,
            "PATH": f"{tmp_path}{os.pathsep}{os.environ['PATH']}",
            "STUB_DIR": str(tmp_path),
            "REPO": "o/r",
            "PR": "7",
            "SHA": "abc123",
            "MARKER": step["env"]["MARKER"],
            "REVIEW_BOT": step["env"]["REVIEW_BOT"],
        },
    )
    posted = tmp_path / "posted.txt"
    return posted.read_text(encoding="utf-8") if posted.exists() else ""


def test_review_bot_lgtm_clears_the_pr(tmp_path: Path) -> None:
    """The review bot's own LGTM still clears a green PR."""
    posted = _run_trigger(tmp_path, [_comment(1, REVIEW_BOT, "LGTM")])

    assert "**VERDICT**: LGTM" in posted
    assert CLEARED in posted


@pytest.mark.parametrize(
    ("login", "user_type"),
    [
        ("stranger", "User"),
        ("claude", "User"),
        ("Geoffe-Ga", "User"),
        ("github-actions[bot]", "Bot"),
        ("other-app[bot]", "Bot"),
    ],
)
def test_lgtm_from_anyone_else_is_ignored(
    tmp_path: Path, login: str, user_type: str
) -> None:
    """With no review from the bot, somebody else's LGTM posts nothing."""
    posted = _run_trigger(tmp_path, [_comment(1, login, "LGTM", user_type)])

    assert posted == ""


def test_later_lgtm_cannot_override_the_review_bot(tmp_path: Path) -> None:
    """A stranger's newer LGTM doesn't replace the bot's change request."""
    posted = _run_trigger(
        tmp_path,
        [
            _comment(1, REVIEW_BOT, "CHANGES_REQUESTED"),
            _comment(2, "stranger", "LGTM", "User"),
        ],
    )

    assert "**VERDICT**: CHANGES REQUESTED" in posted
    assert "pull comment 1 " in posted
    assert CLEARED not in posted
