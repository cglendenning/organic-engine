"""What a game's store pages let its videos say. Until a game has a page, nothing is claimed."""

import json

PLACES = {"ios": "the App Store", "android": "Google Play"}

# The one route to a store that can be tapped from a Short, in the order a viewer meets it on screen.
CHANNEL_ROUTE = {
    "en": "TAP @{handle} TO PLAY FREE. Then tap the link under our channel name.",
    "ja": "@{handle} をタップして無料でプレイ！次にチャンネル名の下のリンクをタップ。",
}


# The same route, short enough to read while the video plays. A Short shows the channel's name just below it.
SCREEN_ROUTE = {
    "en": ("TAP @{handle} BELOW", "THEN THE LINK TO PLAY FREE"),
    "ja": ("下の @{handle} をタップ", "次にリンクから無料でプレイ"),
}


# Instagram's one link is on the account's profile, which a tap on its name opens.
PROFILE_ROUTE = {
    "en": "TAP @{handle} TO PLAY FREE. Then tap the link in our profile.",
    "ja": "@{handle} をタップして無料でプレイ！次にプロフィールのリンクをタップ。",
}


def screen_route(linked_handle, language=None):
    """The two lines shown over a whole video, for a channel whose one link is its counted download page."""
    if not linked_handle:
        return None
    return [line.format(handle=linked_handle) for line in SCREEN_ROUTE.get(language, SCREEN_ROUTE["en"])]


def with_channel_route(description, linked_handle, language=None, routes=CHANNEL_ROUTE):
    """Open with the taps that lead to the download, for a channel whose one link is its counted download page."""
    if not linked_handle:
        return description
    route = routes.get(language, routes["en"]).format(handle=linked_handle)
    return f"{route}\n\n{description}"


def availability(links):
    """Where the game can be had now, such as "Free on Google Play", or None before launch."""
    places = [name for store, name in PLACES.items() if (links or {}).get(store)]
    return f"Free on {' and '.join(places)}" if places else None


def free_on(links):
    """The same, short enough for a caption."""
    if all((links or {}).get(store) for store in PLACES):
        return "Free on iOS & Android"
    return availability(links) or "Play free"


def name_stores(words, links):
    """Fill {free_on} in captions, so that no clip names a store that does not have the game."""
    return json.loads(json.dumps(words).replace("{free_on}", free_on(links).upper()))


def with_store_pages(description, name, links, linked_handle=None):
    """Add the game's store pages above the hashtags, unless the description already has one of them.

    Links in a Short's description cannot be tapped, so the name to search for comes first. `linked_handle` is the
    channel's handle once the store pages are links on its channel page, where they can be tapped.
    """
    pages = [links[store] for store in PLACES if (links or {}).get(store)]
    if not pages or any(page in description for page in pages):
        return description
    tap = [f"Or tap @{linked_handle}, then the link on the channel page."] if linked_handle else []
    where = "\n".join([f'{availability(links)}. Search "{name}".', *tap, *pages])
    text, gap, hashtags = description.rpartition("\n\n")
    if hashtags.startswith("#"):
        return f"{text}{gap}{where}\n\n{hashtags}"
    return f"{description}\n\n{where}"
