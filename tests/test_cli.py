"""The command-line interface. Network calls are replaced by canned replies."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

import otakrawl
import otakrawl.cli as cli
from otakrawl.core import Engine, Request

from .conftest import FakeFetcher, json_reply, offline

SRC = str(Path(__file__).resolve().parents[1] / "src")


def use_fetcher(monkeypatch: pytest.MonkeyPatch, fetcher: FakeFetcher) -> None:
    """Make every engine the CLI builds use ``fetcher`` and no middlewares."""
    monkeypatch.setattr(cli, "Engine", lambda spider, **kw: Engine(spider, **{**kw, **offline(fetcher)}))


def run_cli(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = cli.main(list(argv))
    out, err = capsys.readouterr()
    return code, out, err


# --- argument parsing ---------------------------------------------------------------------


@pytest.mark.parametrize(
    "argv",
    [
        ["anime", "lookup", "x", "--pages", "0"],
        ["map", "https://x.example", "--limit", "-5"],
        ["anime", "season", "fall", "abc"],
        ["anime", "airing", "--days", "0"],
        ["anime", "airing", "--days", "inf"],
        ["anime", "list", "someone", "--status", "watching"],
        ["manga", "chapters", "x", "--pages", "0"],
    ],
)
def test_parser_rejects_bad_values(argv: list[str], capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exc:
        cli.main(argv)
    assert exc.value.code == cli.EXIT_USAGE


def test_mangadex_for_anime_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, out, err = run_cli(capsys, "anime", "lookup", "x", "--source", "mangadex")
    assert code == cli.EXIT_USAGE
    assert "only lists manga" in err and out == ""


def test_bad_mangadex_id_is_a_usage_error(capsys: pytest.CaptureFixture[str]) -> None:
    code, _, err = run_cli(capsys, "manga", "chapters", "one piece")
    assert code == cli.EXIT_USAGE
    assert "not a MangaDex manga ID" in err


# --- anime lookup ---------------------------------------------------------------------------


def test_lookup_prints_json_lines(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def fake(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return [{"title": "葬送のフリーレン"}, {"title": "Dungeon Meshi"}]

    monkeypatch.setattr(cli, "lookup", fake)
    code, out, _ = run_cli(capsys, "anime", "lookup", "frieren")
    assert code == cli.EXIT_OK
    assert [json.loads(line) for line in out.splitlines()] == [
        {"title": "葬送のフリーレン"},
        {"title": "Dungeon Meshi"},
    ]


def test_lookup_without_results(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    async def fake(*args: Any, **kwargs: Any) -> list[dict[str, Any]]:
        return []

    monkeypatch.setattr(cli, "lookup", fake)
    code, out, err = run_cli(capsys, "anime", "lookup", "zzz")
    assert (code, out) == (cli.EXIT_EMPTY, "")
    assert "nothing found" in err


# --- tracking commands ----------------------------------------------------------------------


def test_airing(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    slot = {
        "airingAt": 1767600000,
        "episode": 3,
        "media": {"id": 7, "type": "ANIME", "title": {"romaji": "Show"}},
    }
    reply = {"data": {"Page": {"pageInfo": {"hasNextPage": False}, "airingSchedules": [slot]}}}
    fetcher = FakeFetcher(lambda r: json_reply(reply))
    use_fetcher(monkeypatch, fetcher)
    code, out, _ = run_cli(capsys, "anime", "airing", "--days", "0.5")
    assert code == cli.EXIT_OK
    record = json.loads(out)
    assert (record["episode"], record["media"]["title"]) == (3, "Show")
    sent = json.loads(fetcher.requests[0].body or b"{}")["variables"]
    assert sent["to"] - sent["from"] == 43200


def test_list_of_unknown_user_explains_the_404(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    reply = {"errors": [{"message": "User not found", "status": 404}], "data": {"MediaListCollection": None}}
    use_fetcher(monkeypatch, FakeFetcher(lambda r: json_reply(reply, status=404)))
    code, out, err = run_cli(capsys, "anime", "list", "nobody")
    assert (code, out) == (cli.EXIT_EMPTY, "")
    assert "HTTP 404" in err and "private list" in err


def test_chapters_options_reach_the_request(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    chapter = {"id": "c1", "attributes": {"chapter": "1", "translatedLanguage": "fr"}, "relationships": []}
    fetcher = FakeFetcher(lambda r: json_reply({"result": "ok", "total": 1, "data": [chapter]}))
    use_fetcher(monkeypatch, fetcher)
    url = "https://mangadex.org/title/a1c7c817-4e59-43b7-9365-09675a149a6f/one-piece"
    code, out, _ = run_cli(capsys, "manga", "chapters", url, "--lang", "fr", "--oldest-first")
    assert code == cli.EXIT_OK
    assert json.loads(out)["language"] == "fr"
    request: Request = fetcher.requests[0]
    assert "translatedLanguage%5B%5D=fr" in request.url and "order%5Bchapter%5D=asc" in request.url


# --- output ---------------------------------------------------------------------------------


def test_failed_command_leaves_output_file_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    target = tmp_path / "page.md"
    target.write_text("previous run", "utf-8")
    use_fetcher(monkeypatch, FakeFetcher(lambda r: json_reply({}, status=503)))
    code, _, err = run_cli(capsys, "-o", str(target), "markdown", "https://site.example/")
    assert code == cli.EXIT_EMPTY
    assert "could not fetch" in err and "HTTP 503" in err
    assert target.read_text("utf-8") == "previous run"


def _python(code: str) -> subprocess.CompletedProcess[bytes]:
    env = {**os.environ, "PYTHONPATH": SRC}
    env.pop("PYTHONIOENCODING", None)
    env.pop("PYTHONUTF8", None)
    return subprocess.run([sys.executable, "-c", code], capture_output=True, env=env, timeout=60)


def test_version_through_python_m() -> None:
    p = _python(
        "import runpy, sys; sys.argv = ['otakrawl', '--version']; runpy.run_module('otakrawl', run_name='__main__')"
    )
    assert p.returncode == 0
    assert p.stdout.decode().strip() == f"otakrawl {otakrawl.__version__}"


def test_japanese_titles_survive_a_pipe() -> None:
    """A Windows pipe defaults to a legacy code page; the CLI writes UTF-8 regardless."""
    p = _python(
        "import otakrawl.cli as c\n"
        "async def fake(*a, **k): return [{'title': '葬送のフリーレン'}]\n"
        "c.lookup = fake\n"
        "raise SystemExit(c.main(['anime', 'lookup', 'frieren']))"
    )
    assert p.returncode == 0, p.stderr.decode(errors="replace")
    assert p.stdout.decode("utf-8").strip() == '{"title": "葬送のフリーレン"}'


def test_cache_option_reaches_every_engine(tmp_path: Path) -> None:
    args = cli.build_parser().parse_args(["--cache", str(tmp_path), "anime", "airing"])
    assert cli._engine_kwargs(args) == {"cache_dir": str(tmp_path)}
    assert cli._engine_kwargs(cli.build_parser().parse_args(["anime", "airing"])) == {}


def test_stats_go_to_stderr(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    reply = {"data": {"Page": {"pageInfo": {"hasNextPage": False}, "airingSchedules": []}}}
    use_fetcher(monkeypatch, FakeFetcher(lambda r: json_reply(reply)))
    _, out, err = run_cli(capsys, "--stats", "anime", "airing")
    stats = json.loads(err.splitlines()[0])
    assert stats["pages"] == 1 and out == ""
