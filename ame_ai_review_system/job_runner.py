"""Child-process entrypoint that executes one queued job."""

from __future__ import annotations

import argparse
import os
import pathlib
import sys
from typing import Any, cast

from . import github_client


def main() -> int:
    """Run the job described by AME_JOB_* environment variables."""
    kind = os.environ.get("AME_JOB_KIND", "").strip()
    pr_text = os.environ.get("AME_PR_NUMBER", "").strip()
    token = os.environ.get("REVIEWER_TOKEN", "").strip()
    if kind not in {"review", "reply"} or not pr_text.isdigit() or not token:
        print(
            "[job] missing AME_JOB_KIND / AME_PR_NUMBER / REVIEWER_TOKEN",
            file=sys.stderr,
        )
        return 2
    pr_number = int(pr_text)

    if kind == "review":
        api_url, repo = github_client.resolve_env()
        pr_data = github_client.get_pull_request(api_url, repo, pr_number, token)
        base_raw = pr_data.get("base")
        base = cast("dict[str, Any]", base_raw) if isinstance(base_raw, dict) else {}
        base_ref = os.environ.get("BASE_REF", "") or str(base.get("ref", "main"))
        prompt_raw = os.environ.get("AME_REVIEW_PROMPT", "").strip()
        args = argparse.Namespace(
            pr_number=pr_number,
            base_ref=base_ref,
            pr_title=str(pr_data.get("title", "") or ""),
            pr_body=str(pr_data.get("body") or ""),
            prompt_file=pathlib.Path(prompt_raw) if prompt_raw else None,
            token=token,
        )
        from . import main as cli_main

        return cli_main.cmd_review(args)

    from . import reply

    reply.run_scoped_reply(pr_number)
    return 0


if __name__ == "__main__":
    sys.exit(main())
