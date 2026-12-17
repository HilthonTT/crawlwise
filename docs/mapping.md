# Mapping a site

```python
from otakrawl.mapper import map_site

urls = await map_site(
    "https://example.com",
    include=["*/blog/*"],     # shell-style patterns; keep a URL if any matches
    exclude=["*/tag/*"],      # ...and none of these do
    limit=5000,
    user_agent="MyBot/1.0 (+https://me.example)",  # default: otakrawl's own
    obey_robots=True,
    delay=0.25,               # seconds between two requests, or the site's Crawl-delay if longer
)
```

`map_site` reads `robots.txt` for `Sitemap:` lines, follows `/sitemap.xml` and nested sitemap
indexes, adds the links on the start page, and returns up to `limit` sorted URLs of the same site.
It is the fastest way to see what a site has before you crawl it. It keeps only the URLs that
`robots.txt` allows, and maps nothing when `robots.txt` cannot be read (a `5xx`, a `429` or a
network error). Sitemaps are read whatever their XML namespace, each once, only on the mapped
site when an index lists them, and never past 50 MB uncompressed; links are taken from the start
page only if it is a `2xx` HTML page. It stops downloading sitemaps once `limit` URLs are kept, so memory stays bounded
on huge sites; the result is then the first `limit` URLs found, not the alphabetically first.
