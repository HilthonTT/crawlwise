# Command line

```bash
otakrawl anime lookup "dungeon meshi" --kind manga      # JSON Lines, one merged record per title
otakrawl anime season fall 2023 --pages 2
otakrawl anime airing --days 3                          # what airs in the next 3 days
otakrawl anime list USERNAME --status current           # a public AniList list
otakrawl manga chapters https://mangadex.org/title/<id> --lang en --lang fr
otakrawl markdown https://example.com/post/1 -o post.md
otakrawl map https://example.com --include "*/anime/*" --limit 500
```

Output is UTF-8 on every platform, so Japanese titles survive a pipe into `jq`. Exit codes: `0`
results, `1` nothing found or the source failed (the reason is on stderr), `2` bad arguments,
`130` interrupted. `-o FILE` writes the result to a file, and leaves an existing file alone when
the command fails. `-v` logs each request and a progress line every minute. `--stats` prints the
crawl's counters as JSON on stderr at the end. `--cache DIR` keeps responses in `DIR` for 24 hours
and replays them, which saves the sources' rate limits while you experiment.
