"""Orders for Squeaky Movers' gameplay bot: which levels to film, how, and with what words.

The words live in queues/squeaky-movers-hooks.json. The closing line names the stores that have the game, and is the
one in the game's own clip book until there is one.
"""

import json
import random
from pathlib import Path

from engine.store import availability

LEVELS = "Assets/Game/Resources/*Levels/level-*.json"
CLIP_BOOK = "marketing/clips.json"


def load_levels(root):
    """Every level the bot can film, by its number: its room and how many blocks bury it."""
    levels = {}
    for path in sorted(Path(root).glob(LEVELS)):
        level = json.loads(path.read_text(encoding="utf-8"))
        levels[level["id"]] = {"room": level["room"], "blocks": sum(map(len, level["cells"]))}
    if not levels:
        raise RuntimeError(f"No levels found in {root}. Check the app's sparse_paths.")
    return levels


def closing_words(root, store_links=None):
    book = json.loads((Path(root) / CLIP_BOOK).read_text(encoding="utf-8"))
    return {"closingName": book["closingName"], "closingLine": availability(store_links) or book["closingLine"]}


def plan_clips(levels, hooks, posts, count, seed):
    """`count` levels, the ones not filmed lately first, each with a hook that is true of its room."""
    dice = random.Random(seed)
    filmed = {post.get("level") for post in posts}
    numbers = sorted(levels)
    dice.shuffle(numbers)
    numbers.sort(key=lambda number: number in filmed)
    clips = []
    for index in range(count):
        number = numbers[index % len(numbers)]
        level = levels[number]
        fitting = [hook for hook in hooks if level["room"] in hook.get("rooms", [level["room"]])]
        # The least used words in this batch, so one run never says the same thing over and over.
        uses = [clip["hook"]["id"] for clip in clips]
        fewest = min(uses.count(hook["id"]) for hook in fitting)
        hook = dice.choice([hook for hook in fitting if uses.count(hook["id"]) == fewest])
        clips.append({
            "hook": hook, "level": number, "blocks": level["blocks"], "seed": dice.randrange(1, 2**31),
            "style": dice.choice(hook["styles"]),
            "text": hook["text"].format(blocks=level["blocks"]),
            "title": hook["title"].format(blocks=level["blocks"]),
        })
    return clips
