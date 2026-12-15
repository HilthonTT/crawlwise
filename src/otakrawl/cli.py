"""Command-line interface: ``otakrawl <command> ...`` (or ``python -m otakrawl``).

Commands:
    markdown URL                     Fetch one page (robots.txt respected) and print it as Markdown.
    map URL                          List a site's URLs from its sitemaps and start page.
    anime lookup QUERY               Search anime/manga sources and print merged records (JSON Lines).
    anime season SEASON YEAR         List an anime season from AniList (JSON Lines).
    anime airing [--days N]          Episodes airing in the next N days, soonest first (JSON Lines).
    anime list USER                  A user's public AniList anime or manga list (JSON Lines).
    manga chapters ID_OR_URL         A manga's chapters on MangaDex, newest first (JSON Lines).

Exit codes: 0 success, 1 nothing found or the fetch failed, 2 bad arguments, 130 interrupted.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from collections import Counter
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import __version__
from .core.engine import Engine
from .core.models import Response
from .core.spider import Spider
from .exceptions import OtakrawlError
from .mapper import map_site
from .parsing.markdown import to_markdown
from .sources.anime.spiders import KINDS, SEASONS, SOURCES, AniListSpider, lookup
from .sources.anime.tracking import (
    LIST_STATUSES,
    AiringScheduleSpider,
    AniListUserListSpider,
    MangaDexChapterSpider,
)

PROG = "otakrawl"
EXIT_OK, EXIT_EMPTY, EXIT_USAGE, EXIT_INTERRUPTED = 0, 1, 2, 130


@dataclass
class Outcome:
    """What a command produced: ``text`` for the output, ``error`` for stderr."""

    text: str = ""
    error: str | None = None
    code: int = EXIT_OK

    @classmethod
    def failed(cls, error: str) -> Outcome:
        return cls(error=error, code=EXIT_EMPTY)


class _PageSpider(Spider):
    """Fetch exactly one URL through the normal middleware stack."""

    name = "page"

    def __init__(self, url: str, only_main: bool) -> None:
        self.start_urls = [url]
        self.only_main = only_main

    def parse(self, response: Response) -> dict[str, Any]:  # type: ignore[override]
        return {"url": response.url, "markdown": to_markdown(response.text, response.url, self.only_main)}


def _jsonl(records: Iterable[dict[str, Any]]) -> str:
    return "".join(json.dumps(r, ensure_ascii=False, default=str) + "\n" for r in records)


def _why_empty(stats: Counter[str]) -> str:
    """Engine stats -> a short reason a crawl produced nothing."""
    if stats["robots_unreachable"]:
        return "the site's robots.txt could not be read, so nothing may be fetched yet"
    if stats["robots_blocked"]:
        return "robots.txt disallows it"
    skipped = sorted(k.removeprefix("skipped_") for k in stats if k.startswith("skipped_"))
    if skipped:
        return "the response was skipped (" + ", ".join(s.replace("_", " ") for s in skipped) + ")"
    statuses = sorted(k.removeprefix("status_") for k in stats if k.startswith("status_"))
    if statuses:
        return "the server answered HTTP " + ", ".join(statuses)
    if stats["errors"]:
        return "network or parse error (run with -v for details)"
    return "no response"


# --- commands -------------------------------------------------------------------


def _engine_kwargs(args: argparse.Namespace) -> dict[str, Any]:
    """Engine options shared by every crawling command."""
    return {"cache_dir": args.cache} if getattr(args, "cache", None) else {}


def _print_stats(args: argparse.Namespace, engine: Engine) -> None:
    """With --stats, the engine's counters as one JSON object on stderr."""
    if getattr(args, "stats", False):
        print(json.dumps(dict(sorted(engine.stats.items()))), file=sys.stderr)


def _cmd_markdown(args: argparse.Namespace) -> Outcome:
    spider = _PageSpider(args.url, only_main=not args.full_page)
    engine = Engine(spider, max_depth=0, concurrency=1, **_engine_kwargs(args))
    items = asyncio.run(engine.run())
    _print_stats(args, engine)
    if not items:
        return Outcome.failed(f"could not fetch {args.url}: {_why_empty(engine.stats)}")
    return Outcome(items[0]["markdown"])


def _cmd_map(args: argparse.Namespace) -> Outcome:
    urls = asyncio.run(map_site(args.url, include=args.include, exclude=args.exclude, limit=args.limit))
    if not urls:
        return Outcome.failed(f"no URLs found for {args.url}")
    return Outcome("".join(u + "\n" for u in urls))


def _cmd_anime_lookup(args: argparse.Namespace) -> Outcome:
    records = asyncio.run(
        lookup(args.query, kind=args.kind, sources=args.source, pages=args.pages, **_engine_kwargs(args))
    )
    if not records:
        return Outcome.failed(f"nothing found for {args.query!r}")
    return Outcome(_jsonl(records))


def _crawl(args: argparse.Namespace, spider: Spider, nothing: str, hint_404: str = "") -> Outcome:
    """Run one spider; its items as JSON Lines, or why there were none."""
    engine = Engine(spider, **_engine_kwargs(args))
    items = asyncio.run(engine.run())
    _print_stats(args, engine)
    if items:
        return Outcome(_jsonl(items))
    reason = _why_empty(engine.stats)
    if hint_404 and engine.stats["status_404"]:
        reason += f" ({hint_404})"
    return Outcome.failed(f"{nothing}: {reason}" if engine.stats else nothing)


def _cmd_anime_season(args: argparse.Namespace) -> Outcome:
    spider = AniListSpider(season=args.season, year=args.year, pages=args.pages)
    return _crawl(args, spider, f"no titles for {args.season} {args.year}")


def _cmd_anime_airing(args: argparse.Namespace) -> Outcome:
    spider = AiringScheduleSpider(days=args.days, include_adult=args.include_adult)
    return _crawl(args, spider, f"nothing airing in the next {args.days:g} days")


def _cmd_anime_list(args: argparse.Namespace) -> Outcome:
    spider = AniListUserListSpider(args.user, kind=args.kind, statuses=args.status)
    return _crawl(
        args, spider, f"no {args.kind} list entries for {args.user}", "unknown user, or a private list"
    )


def _cmd_manga_chapters(args: argparse.Namespace) -> Outcome:
    spider = MangaDexChapterSpider(
        args.manga, languages=args.lang or ["en"], pages=args.pages, newest_first=not args.oldest_first
    )
    return _crawl(args, spider, f"no chapters for {args.manga}")


# --- parser ---------------------------------------------------------------------


def _positive_number(value: str) -> float:
    try:
        n = float(value)
    except ValueError:
        n = 0
    if not 0 < n < float("inf"):  # also refuses nan
        raise argparse.ArgumentTypeError(f"must be a number above 0, got {value!r}")
    return n


def _positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        n = 0
    if n < 1:
        raise argparse.ArgumentTypeError(f"must be a whole number of at least 1, got {value!r}")
    return n


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=PROG, description="Async web crawling toolkit.")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("-v", "--verbose", action="count", default=0, help="-v: info, -vv: debug logging")
    parser.add_argument("-o", "--output", help="write to this file instead of stdout (UTF-8)")
    parser.add_argument(
        "--cache",
        metavar="DIR",
        help="keep responses in DIR for 24 hours and replay them instead of fetching again",
    )
    parser.add_argument(
        "--stats",
        action="store_true",
        help="print the crawl's counters as JSON to stderr at the end (not for anime lookup)",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("markdown", help="print one page as Markdown")
    p.add_argument("url")
    p.add_argument("--full-page", action="store_true", help="keep navigation, header and footer")
    p.set_defaults(func=_cmd_markdown)

    p = sub.add_parser("map", help="list a site's URLs")
    p.add_argument("url")
    p.add_argument("--include", action="append", help="keep URLs matching this pattern (repeatable)")
    p.add_argument("--exclude", action="append", help="drop URLs matching this pattern (repeatable)")
    p.add_argument("--limit", type=_positive_int, default=5000)
    p.set_defaults(func=_cmd_map)

    anime = sub.add_parser("anime", help="anime/manga metadata").add_subparsers(
        dest="anime_command", required=True
    )
    p = anime.add_parser("lookup", help="search sources and merge the results")
    p.add_argument("query")
    p.add_argument("--kind", choices=KINDS, default="anime")
    p.add_argument(
        "--source", action="append", choices=tuple(SOURCES), help="limit to this source (repeatable)"
    )
    p.add_argument("--pages", type=_positive_int, default=1)
    p.set_defaults(func=_cmd_anime_lookup)

    p = anime.add_parser("season", help="list an anime season from AniList")
    p.add_argument("season", choices=SEASONS)
    p.add_argument("year", type=_positive_int)
    p.add_argument("--pages", type=_positive_int, default=1)
    p.set_defaults(func=_cmd_anime_season)

    p = anime.add_parser("airing", help="episodes airing soon, from AniList")
    p.add_argument("--days", type=_positive_number, default=7, help="how far ahead to look (default 7)")
    p.add_argument("--include-adult", action="store_true")
    p.set_defaults(func=_cmd_anime_airing)

    p = anime.add_parser("list", help="a user's public AniList list")
    p.add_argument("user")
    p.add_argument("--kind", choices=KINDS, default="anime")
    p.add_argument("--status", action="append", choices=LIST_STATUSES, help="only this status (repeatable)")
    p.set_defaults(func=_cmd_anime_list)

    manga = sub.add_parser("manga", help="manga releases").add_subparsers(dest="manga_command", required=True)
    p = manga.add_parser("chapters", help="a manga's chapters on MangaDex")
    p.add_argument("manga", help="MangaDex manga ID or title URL")
    p.add_argument("--lang", action="append", help="translation language, e.g. en (repeatable; default en)")
    p.add_argument("--oldest-first", action="store_true")
    p.add_argument("--pages", type=_positive_int, default=5, help="pages of 100 chapters (default 5)")
    p.set_defaults(func=_cmd_manga_chapters)
    return parser


# --- entry point ----------------------------------------------------------------


def _configure_logging(verbose: int) -> None:
    level = {0: logging.WARNING, 1: logging.INFO}.get(verbose, logging.DEBUG)
    logging.basicConfig(level=level, format="%(levelname)s %(name)s: %(message)s")
    if verbose < 2:
        logging.getLogger("httpx").setLevel(logging.WARNING)


def _write(text: str, path: str | None) -> None:
    """UTF-8 always: titles are often Japanese, and a Windows pipe defaults to a code page."""
    if path:
        Path(path).write_text(text, encoding="utf-8")
        return
    buffer = getattr(sys.stdout, "buffer", None)
    if buffer is None:  # replaced by a text-only stream, e.g. in tests
        sys.stdout.write(text)
        return
    sys.stdout.flush()
    buffer.write(text.encode("utf-8"))
    buffer.flush()


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    _configure_logging(args.verbose)
    try:
        outcome: Outcome = args.func(args)
    except ValueError as exc:  # argument combinations the parser cannot see, e.g. MangaDex for anime
        print(f"{PROG}: error: {exc}", file=sys.stderr)
        return EXIT_USAGE
    except OtakrawlError as exc:
        print(f"{PROG}: error: {exc}", file=sys.stderr)
        return EXIT_EMPTY
    except KeyboardInterrupt:
        print(f"{PROG}: interrupted", file=sys.stderr)
        return EXIT_INTERRUPTED
    if outcome.error:
        print(f"{PROG}: error: {outcome.error}", file=sys.stderr)
    # A failed command leaves an existing --output file as it was.
    if outcome.code == EXIT_OK:
        _write(outcome.text, args.output)
    return outcome.code


if __name__ == "__main__":
    raise SystemExit(main())
