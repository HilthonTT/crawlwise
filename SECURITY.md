# Security policy

## Supported versions

otakrawl is in alpha: only the latest release gets security fixes.

## Reporting a vulnerability

Please report it privately through
[GitHub's private vulnerability reporting](https://github.com/HilthonTT/otakrawl/security/advisories/new),
not in a public issue. Include what an attacker could do, the steps to reproduce it, and the
version you tested.

You should get a first answer within 7 days. Once a fix is released, the advisory is published
with credit to you, unless you prefer otherwise.

Areas where a report is especially welcome: parsing untrusted HTML or XML (sitemaps), the
browser fetcher, the Claude-driven `BrowserAgent`, and anything that could make a crawl ignore
robots.txt or rate limits.
