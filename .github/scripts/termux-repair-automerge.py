"""Authorize a tested watcher repair without running or checking out PR code."""

import json
import os
import re
import subprocess
from pathlib import Path

REPO = "wallentx/codex-termux"
BOT_ID = 277198073  # unemployabot[bot], not its mutable display name
BRANCH = re.compile(r"wallentx/repair-[0-9a-f]{20}(?:-[0-9a-f]{16})?")
ALLOWED = re.compile(
    r"scripts/termux-release-tree\.py|scripts/test-termux-[\w.-]+\.(?:py|sh)|docs/termux-releases\.md"
)
REVIEW_QUERY = """
query($number: Int!) {
  repository(owner: "wallentx", name: "codex-termux") {
    pullRequest(number: $number) {
      state isDraft baseRefName baseRefOid headRefOid mergeStateStatus reviewDecision
      latestReviews(first: 100) { nodes { state } pageInfo { hasNextPage } }
      reviewThreads(first: 100) { nodes { isResolved } pageInfo { hasNextPage } }
      commits(last: 1) { nodes { commit { oid statusCheckRollup { state } } } }
    }
  }
}
"""


def api(path, *args):
    return json.loads(
        subprocess.check_output(["gh", "api", path, *args], text=True, timeout=30)
    )


def trusted_run(run, workflow, event):
    return (
        run["repository"]["full_name"] == REPO
        and run["head_repository"]["full_name"] == REPO
        and run["path"] == f".github/workflows/{workflow}.yml"
        and run["event"] == event
        and run["status"] == "completed"
        and run["conclusion"] == "success"
    )


def eligible(run):
    if not trusted_run(run, "termux-release-tests", "pull_request"):
        return None
    branch, sha = run["head_branch"], run["head_sha"]
    if not BRANCH.fullmatch(branch) or len(run["pull_requests"]) != 1:
        return None
    link = run["pull_requests"][0]
    number = int(link["number"])
    base = link["base"]["sha"]
    if (
        link["base"]["ref"] != "dev"
        or link["head"]["sha"] != sha
        or not all(re.fullmatch(r"[a-f0-9]{40}", oid) for oid in (base, sha))
    ):
        return None
    root = f"repos/{REPO}"
    pr = api(f"{root}/pulls/{number}")
    if (
        pr["state"] != "open"
        or pr["draft"]
        or pr["user"]["id"] != BOT_ID
        or pr["user"]["type"] != "Bot"
        or not pr["title"].startswith("[termux-repair] ")
        or pr["head"]["repo"]["full_name"] != REPO
        or pr["base"]["repo"]["full_name"] != REPO
        or pr["head"]["ref"] != branch
        or pr["head"]["sha"] != sha
        or pr["base"]["ref"] != "dev"
        or pr["base"]["sha"] != base
        or pr["commits"] != 1
        or not 1 <= pr["changed_files"] <= 20
    ):
        return None

    # Require the App's original GitHub-signed commit, directly on the tested
    # base. A maintainer push or branch update requires human review.
    commit = api(f"{root}/commits/{sha}")
    if (
        (commit["author"] or {}).get("id") != BOT_ID
        or not commit["commit"]["verification"]["verified"]
        or [p["sha"] for p in commit["parents"]] != [base]
    ):
        return None
    files = api(f"{root}/pulls/{number}/files?per_page=100")
    if len(files) != pr["changed_files"] or not all(
        f["status"] in ("added", "modified") and ALLOWED.fullmatch(f["filename"])
        for f in files
    ):
        return None

    # The body is untrusted. Use its numeric ID only to look up the actual
    # publishing workflow and check that safe_outputs made this commit.
    markers = re.findall(
        r"^<!-- gh-aw-execution: (.+) -->$", pr["body"] or "", re.MULTILINE
    )
    if len(markers) != 1:
        return None
    metadata = json.loads(markers[0])
    publisher_id = int(metadata["run_id"])
    job_id = int(metadata["publishing_job"]["check_run_id"])
    publisher = api(f"{root}/actions/runs/{publisher_id}")
    if (
        not trusted_run(publisher, "termux-watch-repair.lock", "workflow_dispatch")
        or publisher["head_sha"] != base
        or publisher["head_branch"] != "dev"
        or publisher["run_attempt"] != int(metadata["run_attempt"])
    ):
        return None
    job = api(f"{root}/actions/jobs/{job_id}")
    if (
        job["run_id"] != publisher_id
        or job["run_attempt"] != publisher["run_attempt"]
        or job["name"] != "safe_outputs"
        or job["conclusion"] != "success"
        or not job["started_at"]
        <= commit["commit"]["committer"]["date"]
        <= job["completed_at"]
    ):
        return None

    # A workflow can succeed with a skipped job. Require the regression job
    # and the aggregate check result, then re-read the PR immediately before
    # exporting the tested commit for the write step.
    jobs = api(f"{root}/actions/runs/{run['id']}/attempts/{run['run_attempt']}/jobs")
    if not any(
        j["name"] == "git-only-regressions"
        and j["head_sha"] == sha
        and j["conclusion"] == "success"
        for j in jobs["jobs"]
    ):
        return None
    current = api("graphql", "-f", f"query={REVIEW_QUERY}", "-F", f"number={number}")[
        "data"
    ]["repository"]["pullRequest"]
    threads = current["reviewThreads"]
    reviews = current["latestReviews"]
    latest = current["commits"]["nodes"][0]["commit"]
    if (
        current["state"] != "OPEN"
        or current["isDraft"]
        or current["baseRefName"] != "dev"
        or current["baseRefOid"] != base
        or current["headRefOid"] != sha
        or current["mergeStateStatus"] != "CLEAN"
        or current["reviewDecision"] not in (None, "APPROVED")
        or reviews["pageInfo"]["hasNextPage"]
        or any(r["state"] == "CHANGES_REQUESTED" for r in reviews["nodes"])
        or threads["pageInfo"]["hasNextPage"]
        or any(not t["isResolved"] for t in threads["nodes"])
        or latest["oid"] != sha
        or (latest["statusCheckRollup"] or {}).get("state") != "SUCCESS"
        or api(f"{root}/git/ref/heads/dev")["object"]["sha"] != base
    ):
        return None
    return number, sha, base


if __name__ == "__main__":
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    trigger = event["workflow_run"]
    run = api(f"repos/{REPO}/actions/runs/{int(trigger['id'])}")
    result = None
    if (
        run["head_sha"] == trigger["head_sha"]
        and run["run_attempt"] == trigger["run_attempt"]
    ):
        result = eligible(run)
    if result:
        number, sha, base = result
        print(f"Eligible watcher repair #{number} at {sha}")
        with open(os.environ["GITHUB_OUTPUT"], "a") as stream:
            print(f"pr={number}\nhead_sha={sha}\nbase_sha={base}", file=stream)
    else:
        print("No eligible current repair. Leaving the PR unchanged.")
