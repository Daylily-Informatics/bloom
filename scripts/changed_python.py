"""Supply the existing CI jobs with the Python paths in the GitHub event."""

import json
import os
import subprocess
from pathlib import Path


def changed_files(event, payload):
    if event == "pull_request":
        pr = payload["pull_request"]
        revisions = [f"{pr['base']['sha']}...{pr['head']['sha']}"]
    elif event == "push":
        # The first publication of an independent repository has no old revision.
        if payload["created"]:
            return subprocess.check_output(["git", "ls-files", "-z", "--", "*.py"])
        revisions = [payload["before"], payload["after"]]
    else:
        raise ValueError(f"Unsupported CI event {event}")
    command = ["git", "diff", "--diff-filter=ACMRT", "--name-only", "-z"]
    return subprocess.check_output([*command, *revisions, "--", "*.py"])


if __name__ == "__main__":
    payload = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
    paths = changed_files(os.environ["GITHUB_EVENT_NAME"], payload)
    Path(os.environ["RUNNER_TEMP"], "changed-python").write_bytes(paths)
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as output:
        print("count=" + str(paths.count(b"\0")), file=output)
