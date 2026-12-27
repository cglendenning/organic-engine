"""What a game's store pages let its videos say. Until a game has a page, nothing is claimed."""

PLACES = {"ios": "the App Store", "android": "Google Play"}


def availability(links):
    """Where the game can be had now, such as "Free on Google Play", or None before launch."""
    places = [name for store, name in PLACES.items() if (links or {}).get(store)]
    return f"Free on {' and '.join(places)}" if places else None


def with_store_pages(description, name, links):
    """Add the game's store pages above the hashtags, unless the description already has one of them.

    Links in a Short's description cannot be tapped, so the name to search for comes first.
    """
    pages = [links[store] for store in PLACES if (links or {}).get(store)]
    if not pages or any(page in description for page in pages):
        return description
    where = "\n".join([f'{availability(links)}. Search "{name}".', *pages])
    text, gap, hashtags = description.rpartition("\n\n")
    if hashtags.startswith("#"):
        return f"{text}{gap}{where}\n\n{hashtags}"
    return f"{description}\n\n{where}"
