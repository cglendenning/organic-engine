"""Finished clips, kept as files of one GitHub release until they are posted."""
import subprocess

CLIP_RELEASE = "gameplay-clips"


def upload_clips(videos, repo, runner=subprocess.run):
    if runner(["gh", "release", "view", CLIP_RELEASE, "--repo", repo], capture_output=True).returncode:
        runner(
            ["gh", "release", "create", CLIP_RELEASE, "--repo", repo, "--latest=false", "--title", "Gameplay clips",
             "--notes", "Finished clips waiting to be posted. Posted clips are deleted."],
            check=True,
        )
    runner(["gh", "release", "upload", CLIP_RELEASE, *map(str, videos), "--repo", repo, "--clobber"], check=True)


def delete_videos(names, repo, runner=subprocess.run):
    for name in names:
        runner(["gh", "release", "delete-asset", CLIP_RELEASE, name, "--repo", repo, "--yes"], check=True)
