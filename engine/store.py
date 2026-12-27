"""What a game's store pages let its videos say. Until a game has a page, nothing is claimed."""

PLACES = {"ios": "the App Store", "android": "Google Play"}

# The one route to a store that can be tapped from a Short, in the order a viewer meets it on screen.
CHANNEL_ROUTE = {
    "en": "TAP @{handle} TO PLAY FREE. Then tap the link under our channel name, then tap the download link.",
    "ja": "@{handle} をタップして無料でプレイ！次にチャンネル名の下のリンク、最後にダウンロードリンクをタップ。",
}


def with_channel_route(description, linked_handle, language=None):
    """Open with the taps that lead to the download, for a channel that has its store pages as links."""
    if not linked_handle:
        return description
    route = CHANNEL_ROUTE.get(language, CHANNEL_ROUTE["en"]).format(handle=linked_handle)
    return f"{route}\n\n{description}"


def availability(links):
    """Where the game can be had now, such as "Free on Google Play", or None before launch."""
    places = [name for store, name in PLACES.items() if (links or {}).get(store)]
    return f"Free on {' and '.join(places)}" if places else None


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
