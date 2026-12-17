"""Offline tests for the privileged watcher-repair merge decision."""

import importlib.util
import json
import unittest
from pathlib import Path
from unittest.mock import patch

spec = importlib.util.spec_from_file_location(
    "automerge", Path(__file__).with_name("termux-repair-automerge.py")
)
policy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(policy)

REPO = {"full_name": "wallentx/codex-termux"}
BOT = {"id": 277198073, "type": "Bot"}
BASE, HEAD = "a" * 40, "b" * 40
BRANCH = "wallentx/repair-09b58325902ddccb2528-f777454fe85e1b0c"
ROOT = "repos/wallentx/codex-termux"


class RepairMergeTests(unittest.TestCase):
    def setUp(self):
        self.run_data = {
            "id": 15,
            "run_attempt": 1,
            "event": "pull_request",
            "status": "completed",
            "conclusion": "success",
            "path": ".github/workflows/termux-release-tests.yml",
            "repository": REPO,
            "head_repository": REPO,
            "head_branch": BRANCH,
            "head_sha": HEAD,
            "pull_requests": [
                {
                    "number": 40,
                    "base": {"ref": "dev", "sha": BASE},
                    "head": {"sha": HEAD},
                }
            ],
        }
        marker = json.dumps(
            {
                "run_id": "12",
                "run_attempt": "1",
                "publishing_job": {"check_run_id": "14"},
            }
        )
        self.pr = {
            "user": BOT,
            "state": "open",
            "draft": False,
            "title": "[termux-repair] Fix lock",
            "body": f"<!-- gh-aw-execution: {marker} -->",
            "head": {"repo": REPO, "ref": BRANCH, "sha": HEAD},
            "base": {"repo": REPO, "ref": "dev", "sha": BASE},
            "commits": 1,
            "changed_files": 1,
        }
        self.commit = {
            "author": BOT,
            "commit": {
                "verification": {"verified": True},
                "committer": {"date": "2026-12-17T01:00:22Z"},
            },
            "parents": [{"sha": BASE}],
        }
        self.current = {
            "state": "OPEN",
            "isDraft": False,
            "baseRefName": "dev",
            "baseRefOid": BASE,
            "headRefOid": HEAD,
            "mergeStateStatus": "CLEAN",
            "reviewDecision": None,
            "latestReviews": {"nodes": [], "pageInfo": {"hasNextPage": False}},
            "reviewThreads": {"nodes": [], "pageInfo": {"hasNextPage": False}},
            "commits": {
                "nodes": [
                    {"commit": {"oid": HEAD, "statusCheckRollup": {"state": "SUCCESS"}}}
                ]
            },
        }
        self.publisher = dict(
            self.run_data,
            id=12,
            event="workflow_dispatch",
            head_branch="dev",
            path=".github/workflows/termux-watch-repair.lock.yml",
            head_sha=BASE,
        )
        self.job = {
            "run_id": 12,
            "run_attempt": 1,
            "name": "safe_outputs",
            "conclusion": "success",
            "started_at": "2026-12-17T01:00:00Z",
            "completed_at": "2026-12-17T01:00:26Z",
        }
        self.files = [
            {"filename": "scripts/termux-release-tree.py", "status": "modified"}
        ]
        self.check = {
            "name": "git-only-regressions",
            "head_sha": HEAD,
            "conclusion": "success",
        }
        self.ref = {"sha": BASE}
        responses = {
            f"{ROOT}/pulls/40": self.pr,
            f"{ROOT}/commits/{HEAD}": self.commit,
            f"{ROOT}/pulls/40/files?per_page=100": self.files,
            f"{ROOT}/actions/runs/12": self.publisher,
            f"{ROOT}/actions/jobs/14": self.job,
            f"{ROOT}/actions/runs/15/attempts/1/jobs": {"jobs": [self.check]},
            "graphql": {"data": {"repository": {"pullRequest": self.current}}},
            f"{ROOT}/git/ref/heads/dev": {"object": self.ref},
        }
        self.enterContext(
            patch.object(policy, "api", side_effect=lambda path, *_: responses[path])
        )

    def test_current_signed_repair_after_regressions(self):
        self.assertEqual(policy.eligible(self.run_data), (40, HEAD, BASE))

    def test_untrusted_stale_or_unreviewed_changes_do_not_merge(self):
        for data, changes in [
            (self.run_data, {"event": "push"}),
            (self.run_data, {"head_repository": {"full_name": "other/fork"}}),
            (self.run_data, {"conclusion": "failure"}),
            (self.run_data, {"pull_requests": []}),
            (self.pr, {"draft": True}),
            (self.pr, {"user": {"type": "Bot", "id": 999}}),
            (self.pr, {"body": "Handwritten PR"}),
            (self.pr, {"commits": 2}),
            (self.pr, {"changed_files": 2}),
            (self.pr["head"], {"sha": "c" * 40}),
            (self.commit["commit"]["verification"], {"verified": False}),
            (self.commit, {"parents": [{"sha": "c" * 40}]}),
            (self.files[0], {"filename": ".github/workflows/anything.yml"}),
            (self.files[0], {"status": "renamed"}),
            (self.publisher, {"path": ".github/workflows/other.yml"}),
            (self.job, {"run_id": 55}),
            (self.job, {"conclusion": "failure"}),
            (self.check, {"conclusion": "skipped"}),
            (self.current, {"mergeStateStatus": "DIRTY"}),
            (self.current, {"headRefOid": "c" * 40}),
            (
                self.current["latestReviews"],
                {"nodes": [{"state": "CHANGES_REQUESTED"}]},
            ),
            (self.current["reviewThreads"], {"nodes": [{"isResolved": False}]}),
            (self.ref, {"sha": "c" * 40}),
        ]:
            with self.subTest(changes=changes), patch.dict(data, changes):
                self.assertIsNone(policy.eligible(self.run_data))


if __name__ == "__main__":
    unittest.main()
