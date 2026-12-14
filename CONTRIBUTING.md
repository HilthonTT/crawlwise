# Contributing to otakrawl

Thanks for helping! Bug reports, new sources and fixes are all welcome.

## Set up

```bash
git clone https://github.com/HilthonTT/otakrawl
cd otakrawl
python -m venv .venv
.venv/Scripts/activate        # Windows; on macOS and Linux: source .venv/bin/activate
pip install -e ".[dev]"
pre-commit install            # optional: run ruff and mypy before every commit (pip install pre-commit)
```

## Before you open a pull request

```bash
ruff check src tests
ruff format src tests
mypy
pytest -m "not network"
```

CI runs the same commands on Linux, Windows and macOS, on Python 3.10 to 3.14, and builds the
package. Tests must not use the network: serve canned replies with `FakeFetcher` from
`tests/conftest.py`, which also makes any real HTTP request fail the test. A check against a
live API goes in `tests/test_live.py`, marked `network`; it runs every week in the "Live APIs"
workflow.

## Adding an anime or manga source

1. Check the site's terms and `robots.txt`. Prefer a documented API; never work around a block.
2. For a JSON API, subclass `ApiSpider` (or `AniListApiSpider` for another AniList query) in
   `src/otakrawl/sources/anime/`. Set `allowed_domains`, and `site_delays` from the API's
   published rate limit.
3. Write a `from_<source>()` converter in `records.py` that fills the shared `FIELDS`, with
   `ids` holding the MyAnimeList and AniList IDs whenever the source has them, so records merge.
4. Add tests built from a real (trimmed) reply, and a line in `CHANGELOG.md`.

## Style

- Code: ruff's rules and formatting, type hints on every function (mypy checks them).
- Docstrings and messages: short, plain sentences that say what happens.
- Commits: one change per commit, with a message such as `impl: added Kitsu spider` or
  `impl: fixed MangaDex paging past 10,000 results`.

## Releasing (maintainers)

1. Set `__version__` in `src/otakrawl/__init__.py` and move the "Unreleased" notes in
   `CHANGELOG.md` under the new version.
2. Commit, then tag and push: `git tag v0.2.0 && git push origin v0.2.0`.
3. The "Release" workflow checks the tag matches the version, builds, publishes to PyPI and
   creates the GitHub release.

By contributing you agree that your work is released under the [MIT License](LICENSE), and to
follow the [code of conduct](CODE_OF_CONDUCT.md).
