# Development

```bash
pip install -e ".[dev]"
pytest -m "not network" --cov   # tests marked "network" call the live APIs; CI needs 85% coverage
ruff check src tests scripts
ruff format --check src tests scripts
mypy
```

CI runs these on Linux, Windows and macOS for Python 3.10 to 3.14, reports test coverage, and
builds the package. The dev tools are pinned to a minor version, so a new ruff or mypy release
cannot break CI on its own; raise the pins in a change of their own. A
weekly workflow runs the `network` tests against AniList, Jikan and MangaDex, and pushing a
`v*` tag publishes a release to PyPI. See [CONTRIBUTING.md](https://github.com/HilthonTT/otakrawl/blob/main/CONTRIBUTING.md),
[CHANGELOG.md](https://github.com/HilthonTT/otakrawl/blob/main/CHANGELOG.md) and [SECURITY.md](https://github.com/HilthonTT/otakrawl/blob/main/SECURITY.md).
