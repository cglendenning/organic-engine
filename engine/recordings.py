"""The recordings GitHub is making for the engine."""

import subprocess

ENGINE_REPO = "cglendenning/organic-engine"


def recording_now():
    """True while GitHub is recording clips. Another request would record them twice."""
    runs = subprocess.run(
        ["gh", "run", "list", "--workflow", "record-gameplay.yml", "--repo", ENGINE_REPO, "--limit", "5",
         "--json", "status", "--jq", ".[].status"],
        check=True, capture_output=True, text=True,
    ).stdout.split()
    return any(status != "completed" for status in runs)
