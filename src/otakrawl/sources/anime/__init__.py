"""Anime and manga metadata from AniList, Jikan (MyAnimeList), MangaDex and websites.

Every source gives records of one shape (see :data:`FIELDS`); :func:`merge_media`
joins records about the same work, and :func:`lookup` searches several sources at once.
"""

from .records import (
    FIELDS,
    STATUS,
    MediaRecord,
    from_anilist,
    from_jikan,
    from_mangadex,
    from_structured,
    merge_media,
    name_key,
    new_record,
    normalize_status,
    normalize_title,
)
from .spiders import (
    API_USER_AGENT,
    MEDIA_SCHEMA,
    SOURCES,
    AniListSpider,
    JikanSpider,
    MangaDexSpider,
    MediaPageSpider,
    lookup,
)

__all__ = [
    "API_USER_AGENT",
    "FIELDS",
    "MEDIA_SCHEMA",
    "SOURCES",
    "STATUS",
    "AniListSpider",
    "JikanSpider",
    "MangaDexSpider",
    "MediaPageSpider",
    "MediaRecord",
    "from_anilist",
    "from_jikan",
    "from_mangadex",
    "from_structured",
    "lookup",
    "merge_media",
    "name_key",
    "new_record",
    "normalize_status",
    "normalize_title",
]
