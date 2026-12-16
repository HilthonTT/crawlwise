# Parsing

Everything lives in `otakrawl.parsing`.

## Selector

`Selector(html, url=...)` wraps an lxml tree. `.css(query)` and `.xpath(query)` return a
`SelectorList` of `Selector`s. `.get(default=None)` gives the text of the first match and
`.getall()` the text of each, whitespace collapsed. Each `Selector` has `.text`, `.attrib` (a dict
of its attributes) and its own `.css()`/`.xpath()` for nested queries. `.links()` returns every
link on the page as an absolute URL, resolved against the page's `<base href>` when it has one
(`.base_url`).

**Adaptive selection.** Pass `auto_save=True` to store a fingerprint of the matched element
(tag, attributes, text, position among its parents). Later, pass `adaptive=True`: if the query
no longer matches, otakrawl picks the element on the new page that is most similar to the
fingerprint, if the similarity is at least 0.55. Fingerprints are keyed by domain and by the
query, or by `identifier=` when you give one, and are saved in `.otakrawl_adaptive.json`. Pass
`store=AdaptiveStore(path)` to a `Selector` (its child selectors inherit it), or assign one to
`Selector.store` for the whole process, to save them elsewhere. Inside a crawl, new fingerprints
are written when the crawl ends rather than on every page, so the disk never holds up a request;
outside an event loop they are written at once. `store.flush()` writes pending ones yourself.

## Markdown

`to_markdown(html, base_url="", only_main=True)` picks the main content (`<main>`, `<article>`,
`[role=main]`, `#content`, `.content`, else `<body>`), removes scripts, styles, forms, navigation,
page headers and footers, and elements whose class or id suggests a cookie banner, sidebar,
newsletter box or advert, and renders headings, lists, tables, links and images as
Markdown. Relative links are resolved against the page's `<base href>`, else `base_url`. Pass `only_main=False` to keep the
whole page.

## Structured data

`structured_data(html)` returns `{"json_ld": [...], "meta": {...}}`: every JSON-LD object
(`@graph` arrays flattened) and the page's `<meta>` tags, OpenGraph and Twitter cards included.
`find_types(objects, "Product", "Offer")` keeps the objects of the given `@type`s.
