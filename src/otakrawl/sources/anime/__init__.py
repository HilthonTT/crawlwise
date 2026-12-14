"""Anime and manga data from AniList, Jikan (MyAnimeList), Kitsu, MangaDex and websites.

Every source gives records of one shape (see :data:`FIELDS`); :func:`merge_media`
joins records about the same work, and :func:`lookup` searches several sources at once.
:mod:`.tracking` follows what is new: the airing schedule, manga chapters and public lists.
"""

from .records import (
    FIELDS,
    STATUS,
    MediaRecord,
    from_anilist,
    from_jikan,
    from_kitsu,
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
    AniListApiSpider,
    AniListSpider,
    ApiSpider,
    JikanSpider,
    KitsuSpider,
    MangaDexSpider,
    MediaPageSpider,
    lookup,
)
from .tracking import (
    LIST_STATUSES,
    AiringScheduleSpider,
    AniListUserListSpider,
    MangaDexChapterSpider,
    airing_from_anilist,
    chapter_from_mangadex,
    list_entry_from_anilist,
    mangadex_id,
)

__all__ = [
    "API_USER_AGENT",
    "FIELDS",
    "LIST_STATUSES",
    "MEDIA_SCHEMA",
    "SOURCES",
    "STATUS",
    "AiringScheduleSpider",
    "AniListApiSpider",
    "AniListSpider",
    "AniListUserListSpider",
    "ApiSpider",
    "JikanSpider",
    "KitsuSpider",
    "MangaDexChapterSpider",
    "MangaDexSpider",
    "MediaPageSpider",
    "MediaRecord",
    "airing_from_anilist",
    "chapter_from_mangadex",
    "from_anilist",
    "from_jikan",
    "from_kitsu",
    "from_mangadex",
    "from_structured",
    "list_entry_from_anilist",
    "lookup",
    "mangadex_id",
    "merge_media",
    "name_key",
    "new_record",
    "normalize_status",
    "normalize_title",
]
