"""One record shape for anime and manga metadata from AniList, Jikan, Kitsu, MangaDex and web pages."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Callable, Iterable
from typing import Any
from urllib.parse import urljoin

from ...parsing.structured import find_types

#: A metadata record: a plain dict with every key in FIELDS present.
MediaRecord = dict[str, Any]

FIELDS = (
    "source",
    "kind",
    "format",
    "title",
    "title_english",
    "title_native",
    "alt_titles",
    "status",
    "episodes",
    "chapters",
    "volumes",
    "season",
    "year",
    "start_date",
    "score",
    "genres",
    "studios",
    "authors",
    "country",
    "is_adult",
    "cover_url",
    "url",
    "ids",
)
_TITLE_FIELDS = ("title", "title_english", "title_native")

#: Every source's status words -> one vocabulary.
STATUS = {
    # AniList (already the target words)
    "finished": "finished",
    "releasing": "releasing",
    "not_yet_released": "not_yet_released",
    "cancelled": "cancelled",
    "hiatus": "hiatus",
    # Jikan / MyAnimeList
    "finished airing": "finished",
    "currently airing": "releasing",
    "not yet aired": "not_yet_released",
    "publishing": "releasing",
    "on hiatus": "hiatus",
    "discontinued": "cancelled",
    "not yet published": "not_yet_released",
    # MangaDex
    "ongoing": "releasing",
    "completed": "finished",
    # Kitsu
    "current": "releasing",
    "upcoming": "not_yet_released",
    "tba": "not_yet_released",
    "unreleased": "not_yet_released",
}

#: Country of origin -> what the comic is usually called.
COMIC_BY_COUNTRY = {"JP": "manga", "KR": "manhwa", "CN": "manhua", "TW": "manhua", "HK": "manhua"}
#: MangaDex gives a language code, not a country.
COUNTRY_BY_LANG = {"ja": "JP", "ko": "KR", "zh": "CN", "zh-hk": "HK", "zh-tw": "TW"}

#: AniList staff roles that mean "created the original work" (not "Art Director",
#: nor "Story & Art Director").
_CREATOR_ROLE = re.compile(
    r"^(?:story(?: & art)?|art|original (?:story|creator|work))\b(?!.*\bdirector\b)", re.IGNORECASE
)

_ANIME_LD_TYPES = ("TVSeries", "TVSeason", "Movie", "VideoObject", "CreativeWorkSeason")
_MANGA_LD_TYPES = ("Book", "BookSeries", "ComicSeries", "ComicStory", "ComicIssue", "CreativeWorkSeries")


# --- text and value helpers --------------------------------------------------


def normalize_title(title: str | None) -> str:
    """Comparison key for titles.

    NFKC folds full-width forms (``ＦＲＩＥＲＥＮ`` -> ``frieren``), apostrophes
    vanish, other punctuation becomes a space. Japanese, Korean and Chinese
    characters are kept (``\\w`` is Unicode-aware).
    """
    t = unicodedata.normalize("NFKC", title or "").casefold()
    t = re.sub(r"['‘’`]", "", t)
    t = re.sub(r"[\W_]+", " ", t)
    return " ".join(t.split())


def name_key(name: str) -> frozenset[str]:
    """Order-insensitive key for people and studios.

    AniList writes "Kanehito Yamada", MangaDex "Yamada Kanehito", MyAnimeList
    "Yamada, Kanehito"; all three give the same key.
    """
    return frozenset(normalize_title(name).split())


#: How duplicates are spotted in each list field.
_LIST_KEYS: dict[str, Callable[[Any], Any]] = {
    "alt_titles": normalize_title,
    "genres": normalize_title,
    "studios": name_key,
    "authors": name_key,
}


def _get(data: Any, *path: str, default: Any = None) -> Any:
    """``data[a][b]...``, or ``default`` where a level is missing, ``None`` or not a dict."""
    for key in path:
        if not isinstance(data, dict):
            return default
        data = data.get(key)
    return default if data is None else data


def _lower(value: str | None) -> str | None:
    return value.strip().lower() or None if value else None


def normalize_status(value: str | None) -> str | None:
    """Any source's status word -> the :data:`STATUS` vocabulary ("Finished Airing" -> "finished")."""
    v = _lower(value)
    return STATUS.get(v, v.replace(" ", "_")) if v else None


def _format(value: str | None) -> str | None:
    """ "Light Novel" / "TV_SHORT" / "One-shot" -> "light_novel" / "tv_short" / "one_shot"."""
    v = _lower(value)
    return re.sub(r"[\s-]+", "_", v) if v else None


def _number(value: Any) -> int | float | None:
    """ "12", "12.5", 12 -> a number; "", None, "?", True, "nan" -> None."""
    if isinstance(value, bool):
        return None
    try:
        n = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(n):
        return None
    return int(n) if n.is_integer() else n


def _unique(values: Iterable[Any], key: Callable[[Any], Any] = normalize_title) -> list[Any]:
    """Drop empties and duplicates (by ``key``), strip strings, keep order.

    A value whose key is empty (a title of only punctuation or emoji) is compared
    as itself, so such values are not all merged into one.
    """
    seen: set[Any] = set()
    out = []
    for v in values:
        if isinstance(v, str):
            v = v.strip()
        if not v:
            continue
        k = key(v) or v
        if k not in seen:
            seen.add(k)
            out.append(v)
    return out


def _date(d: Any) -> str | None:
    """``{"year": 2023, "month": 9, "day": 29}`` -> ``"2023-09-29"`` (partial dates allowed)."""
    parts = []
    for key, width in (("year", 4), ("month", 2), ("day", 2)):
        n = _number(_get(d, key))
        if not isinstance(n, int) or n <= 0:
            break
        parts.append(f"{n:0{width}d}")
    return "-".join(parts) or None


def _names(value: Any) -> list[str]:
    """Names from JSON-LD values: ``"X"``, ``{"name": "X"}``, or lists of either."""
    if isinstance(value, list):
        return [n for v in value for n in _names(v)]
    if isinstance(value, dict):
        return [value["name"]] if isinstance(value.get("name"), str) else []
    return [value] if isinstance(value, str) else []


def _western_order(name: str) -> str:
    """MyAnimeList's "Last, First" -> "First Last"."""
    last, sep, first = name.partition(", ")
    return f"{first} {last}" if sep else name


# --- records -----------------------------------------------------------------


def new_record(source: str, **values: Any) -> MediaRecord:
    """A record with every field present; unknown keys in ``values`` are ignored.

    List fields are never ``None``, ``ids`` is always a dict, and titles already
    in a main title field are left out of ``alt_titles``.
    """
    rec: MediaRecord = dict.fromkeys(FIELDS)
    rec.update({k: v for k, v in values.items() if k in FIELDS})
    rec["source"] = source
    for f, key in _LIST_KEYS.items():
        rec[f] = _unique(rec[f] or [], key=key)
    rec["ids"] = {k: v for k, v in (rec["ids"] or {}).items() if v}
    _drop_main_titles(rec)
    return rec


def _drop_main_titles(rec: MediaRecord) -> None:
    main = {normalize_title(rec[f]) for f in _TITLE_FIELDS if rec[f]}
    rec["alt_titles"] = [t for t in rec["alt_titles"] if normalize_title(t) not in main]


def from_anilist(m: dict[str, Any]) -> MediaRecord:
    """Convert an AniList ``Media`` object."""
    kind = (m.get("type") or "ANIME").lower()
    fmt = _format(m.get("format"))
    country = m.get("countryOfOrigin")
    # AniList labels Korean and Chinese comics "MANGA" too.
    if kind == "manga" and fmt == "manga":
        fmt = COMIC_BY_COUNTRY.get(country or "", "manga")
    title = _get(m, "title", default={})
    # AniList lists producers next to animation studios; keep the studios when it says which is which.
    studios = [
        n.get("name")
        for n in _get(m, "studios", "nodes", default=[])
        if isinstance(n, dict) and n.get("isAnimationStudio", True)
    ]
    authors = [
        _get(e, "node", "name", "full")
        for e in _get(m, "staff", "edges", default=[])
        if _CREATOR_ROLE.match(_get(e, "role", default=""))
    ]
    return new_record(
        "anilist",
        kind=kind,
        format=fmt,
        title=title.get("romaji") or title.get("english"),
        title_english=title.get("english"),
        title_native=title.get("native"),
        alt_titles=m.get("synonyms"),
        status=normalize_status(m.get("status")),
        episodes=m.get("episodes"),
        chapters=m.get("chapters"),
        volumes=m.get("volumes"),
        season=_lower(m.get("season")),
        year=m.get("seasonYear") or _get(m, "startDate", "year"),
        start_date=_date(m.get("startDate")),
        score=m.get("averageScore"),
        genres=m.get("genres"),
        studios=studios,
        authors=authors,
        country=country,
        is_adult=m.get("isAdult"),
        cover_url=_get(m, "coverImage", "large"),
        url=m.get("siteUrl"),
        ids={"anilist": m.get("id"), "mal": m.get("idMal")},
    )


def from_jikan(d: dict[str, Any], kind: str) -> MediaRecord:
    """Convert a Jikan v4 anime or manga object (``kind`` is ``"anime"`` or ``"manga"``)."""
    dates = d.get("aired") or d.get("published") or {}

    def named(key: str) -> list[str]:
        return [x["name"] for x in d.get(key) or [] if isinstance(x, dict) and x.get("name")]

    fmt = _format(d.get("type"))
    score = _number(d.get("score"))
    return new_record(
        "jikan",
        kind=kind,
        format=fmt,
        title=d.get("title"),
        title_english=d.get("title_english"),
        title_native=d.get("title_japanese"),
        alt_titles=[*(d.get("title_synonyms") or []), *(_get(t, "title") for t in d.get("titles") or [])],
        status=normalize_status(d.get("status")),
        episodes=d.get("episodes"),
        chapters=d.get("chapters"),
        volumes=d.get("volumes"),
        season=_lower(d.get("season")),
        year=d.get("year") or _get(dates, "prop", "from", "year"),
        start_date=(dates.get("from") or "")[:10] or None,
        # MyAnimeList scores out of 10; records use 0-100 like AniList.
        score=round(score * 10) if score is not None else None,
        genres=named("genres") + named("themes") + named("demographics"),
        studios=named("studios"),
        authors=[_western_order(a) for a in named("authors")],
        country={"manhwa": "KR", "manhua": "CN"}.get(fmt or ""),
        is_adult=bool(d.get("explicit_genres")) or str(d.get("rating") or "").startswith("Rx"),
        cover_url=_get(d, "images", "jpg", "large_image_url"),
        url=d.get("url"),
        ids={"mal": d.get("mal_id")},
    )


def from_mangadex(d: dict[str, Any]) -> MediaRecord:
    """Convert a MangaDex ``manga`` object (fetched with author/artist/cover_art includes)."""
    a = d.get("attributes") or {}
    manga_id = d.get("id")
    lang = (a.get("originalLanguage") or "").lower()
    titles = a.get("title") or {}
    alts = [t for t in a.get("altTitles") or [] if isinstance(t, dict)]
    rel = [r for r in d.get("relationships") or [] if isinstance(r, dict)]
    links = a.get("links") or {}
    country = COUNTRY_BY_LANG.get(lang)

    def alt_in(code: str) -> str | None:
        return next((t[code] for t in alts if code in t), None)

    def related(*types: str, field: str) -> list[Any]:
        return [_get(r, "attributes", field) for r in rel if r.get("type") in types]

    tags = [
        _get(t, "attributes", "name", "en")
        for t in a.get("tags") or []
        if _get(t, "attributes", "group") in ("genre", "theme")
    ]
    cover = next(iter(_unique(related("cover_art", field="fileName"), key=str)), None)
    return new_record(
        "mangadex",
        kind="manga",
        format=COMIC_BY_COUNTRY.get(country or "", "manga"),
        title=next(iter(titles.values()), None),
        title_english=titles.get("en") or alt_in("en"),
        title_native=alt_in(lang) if lang else None,
        alt_titles=[*titles.values(), *(v for t in alts for v in t.values())],
        status=normalize_status(a.get("status")),
        # Filled by MangaDex only once a final chapter is known.
        chapters=_number(a.get("lastChapter")),
        volumes=_number(a.get("lastVolume")),
        year=a.get("year"),
        genres=[*tags, (a.get("publicationDemographic") or "").capitalize()],
        authors=related("author", "artist", field="name"),
        country=country,
        is_adult=a.get("contentRating") in ("erotica", "pornographic"),
        # The image's own address: MangaDex asks apps that show covers to proxy them, not hotlink.
        cover_url=f"https://uploads.mangadex.org/covers/{manga_id}/{cover}" if manga_id and cover else None,
        url=f"https://mangadex.org/title/{manga_id}" if manga_id else None,
        ids={"mangadex": manga_id, "anilist": _number(links.get("al")), "mal": _number(links.get("mal"))},
    )


def from_kitsu(d: dict[str, Any], included: Iterable[dict[str, Any]] = ()) -> MediaRecord:
    """Convert a Kitsu ``anime`` or ``manga`` resource (fetched with ``include=mappings``).

    ``included`` is the response's ``included`` list. Kitsu sends the mappings of
    every title on the page there together, so this title's are picked out by ID.
    """
    a = d.get("attributes") or {}
    kitsu_id = d.get("id")
    kind = d.get("type") or "anime"
    titles = a.get("titles") or {}
    fmt = _format(a.get("subtype"))
    fmt = "one_shot" if fmt == "oneshot" else fmt
    own = {
        r.get("id") for r in _get(d, "relationships", "mappings", "data", default=[]) if isinstance(r, dict)
    }
    external = {
        _get(m, "attributes", "externalSite"): _get(m, "attributes", "externalId")
        for m in included
        if isinstance(m, dict) and m.get("type") == "mappings" and m.get("id") in own
    }
    start = a.get("startDate")
    rating = _number(a.get("averageRating"))  # a string such as "88.87", already 0-100
    page = a.get("slug") or kitsu_id
    return new_record(
        "kitsu",
        kind=kind,
        format=fmt,
        title=a.get("canonicalTitle") or titles.get("en_jp"),
        title_english=titles.get("en") or titles.get("en_us"),
        title_native=titles.get("ja_jp") or titles.get("ko_kr") or titles.get("zh_cn"),
        alt_titles=[*(a.get("abbreviatedTitles") or []), *titles.values()],
        status=normalize_status(a.get("status")),
        episodes=a.get("episodeCount"),
        chapters=a.get("chapterCount"),
        volumes=a.get("volumeCount"),
        year=_number(start[:4]) if isinstance(start, str) else None,
        start_date=start,
        score=round(rating) if rating is not None else None,
        country={"manhwa": "KR", "manhua": "CN"}.get(fmt or ""),
        is_adult=bool(a.get("nsfw")) or a.get("ageRating") == "R18",
        cover_url=_get(a, "posterImage", "large") or _get(a, "posterImage", "original"),
        url=f"https://kitsu.app/{kind}/{page}" if page else None,
        ids={
            "kitsu": kitsu_id,
            "mal": _number(external.get(f"myanimelist/{kind}")),
            "anilist": _number(external.get(f"anilist/{kind}")),
        },
    )


def _join(base: str, href: str) -> str | None:
    """``urljoin``, or None for a malformed link such as ``http://[oops/`` (it raises ValueError)."""
    try:
        return urljoin(base, href)
    except ValueError:
        return None


def from_structured(data: dict[str, Any], url: str, kind: str | None = None) -> MediaRecord | None:
    """Build a record from :func:`~otakrawl.parsing.structured.structured_data` output.

    Returns ``None`` when the page carries no title in JSON-LD or OpenGraph.
    """
    objs = data.get("json_ld") or []
    meta = data.get("meta") or {}
    anime, manga = find_types(objs, *_ANIME_LD_TYPES), find_types(objs, *_MANGA_LD_TYPES)
    obj = (anime or manga or [{}])[0]
    title = obj.get("name") or meta.get("og:title")
    if not title:
        return None

    rating = obj.get("aggregateRating") or {}
    value = _number(rating.get("ratingValue"))
    best = _number(rating.get("bestRating")) or 10
    start = str(obj.get("startDate") or obj.get("datePublished") or "")[:10] or None
    image = obj.get("image") or meta.get("og:image")
    if isinstance(image, list):
        image = image[0] if image else None
    if isinstance(image, dict):
        image = image.get("url")
    return new_record(
        "web",
        kind=kind or ("anime" if anime else "manga" if manga else None),
        title=title,
        alt_titles=_names(obj.get("alternateName")),
        episodes=_number(obj.get("numberOfEpisodes")),
        year=int(start[:4]) if start and start[:4].isdigit() else None,
        start_date=start,
        score=round(value / best * 100) if value is not None and best > 0 else None,
        genres=_names(obj.get("genre")),
        studios=_names(obj.get("productionCompany")),
        authors=_names(obj.get("author")) + _names(obj.get("creator")),
        # Pages often give root-relative image paths.
        cover_url=_join(url, image) if isinstance(image, str) else None,
        url=obj.get("url") or url,
    )


# --- merging -----------------------------------------------------------------


def _match_keys(r: MediaRecord) -> list[tuple[Any, ...]]:
    """Keys two records about the same work share: an ID, or title + kind + year."""
    # MyAnimeList numbers anime and manga separately, so its IDs need the kind.
    keys: list[tuple[Any, ...]] = [
        (src, r.get("kind") if src == "mal" else None, v) for src, v in (r.get("ids") or {}).items() if v
    ]
    if r.get("year"):
        keys += [
            ("title", r.get("kind"), key, r["year"])
            for key in {normalize_title(r.get(f)) for f in _TITLE_FIELDS}
            if key
        ]
    return keys


def merge_media(records: list[MediaRecord]) -> list[MediaRecord]:
    """Join records about the same work.

    Two records match when they share an ID (AniList / MyAnimeList / MangaDex;
    MangaDex lists the other two), or have the same normalised title, kind **and**
    year; requiring the year keeps remakes such as Hunter x Hunter (1999) and
    (2011) apart. Earlier records win for single values, lists are combined,
    ``is_adult`` is true if any source says so, and every source's score is kept
    under ``"scores"``. Merging already merged records gives the same result.
    """
    parent = list(range(len(records)))

    def root(i: int) -> int:
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i

    owner: dict[tuple[Any, ...], int] = {}
    for i, r in enumerate(records):
        for k in _match_keys(r):
            if k in owner:
                parent[root(i)] = root(owner[k])
            else:
                owner[k] = i

    groups: dict[int, list[MediaRecord]] = {}
    for i, r in enumerate(records):
        groups.setdefault(root(i), []).append(r)
    return [_combine(group) for group in groups.values()]


def _combine(group: list[MediaRecord]) -> MediaRecord:
    out = new_record("+".join(_unique((s for r in group for s in r["source"].split("+")), key=str)))
    scores: dict[str, Any] = {}
    for r in group:
        for f in FIELDS:
            value = r.get(f)
            if f == "source":
                continue
            if f == "ids":
                out["ids"] = {**(value or {}), **out["ids"]}
            elif f in _LIST_KEYS:
                out[f] = _unique(out[f] + list(value or []), key=_LIST_KEYS[f])
            elif f == "is_adult":
                out[f] = True if value is True else out[f] if out[f] is not None else value
            elif out[f] is None and value not in (None, ""):
                out[f] = value
        # A merged record carries its sources' scores already.
        own = r.get("scores") or ({r["source"]: r["score"]} if r.get("score") is not None else {})
        for src, s in own.items():
            scores.setdefault(src, s)
    _drop_main_titles(out)
    out["scores"] = scores
    return out
