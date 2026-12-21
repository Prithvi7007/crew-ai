# Native adaptive search

The private SearXNG endpoint is configured through `CREW_SEARCH_URL`. It serves
JSON on `/config` and `/search`. CREW AI reads the enabled catalog each search;
it never hardcodes engine names or sends requests directly to arbitrary result
URLs. The native permission and exact durable dispatch ledger are retained.

An optional model-supplied category is matched to the catalog; otherwise the
query and discovered categories determine intent. General engines are a
category fallback. The router ranks available engines by intent and observed
successful/failed results and latency, with a query-dependent tie break. Each
eligible engine is attempted at most once for a single query; there is no
attempt or result-count ceiling. A usable result is returned to Qwen4, which
decides whether to make another distinct query using the count-free V2 progress
policy. The engine list and outcomes are traceable in the durable search
receipt. Identical search calls in a single run reuse their ledger receipt,
including failures, without replay or duplicate labels. There is no cross-run
content cache, so past evidence is not misrepresented as current.

SearXNG owns upstream CAPTCHA/access/rate-limit suspensions. The router
never tries to bypass an endpoint-wide 429 and respects a reported Retry-After
deadline. In-memory performance statistics contain names, counts and elapsed
time only, not queries or source bodies. Health resets on service restart.
Unknown or newly enabled engines remain candidates; failed engines are
deprioritized rather than banned forever.

A real transport watchdog (`CREW_SEARCH_REQUEST_TIMEOUT`, default 20 seconds)
and existing 2 MiB response resource protection remain. Actual V2 context
capacity governs evidence size; no five-result or per-excerpt fixed count.
SearXNG is still a metasearch layer and cannot guarantee upstream availability
or full page contents. Source fidelity and backend-rendered citations are unchanged.

## Release validation

The legacy Exa gate remains unmodified and independently runnable with its
original anonymous provider, which may be rate-limited. The new primary-search
gate uses private actual SearXNG, the same official Python version/features and
source-anchor assertions, independent actual Python/PostgreSQL queries,
substantive official PostgreSQL release excerpts, actual FlightMapWorld,
DeepWiki, Microsoft Learn, browser/memory/tasks/isolation, unavailable-provider
honesty, and the existing actual >32-round Qwen4 fixture. Native search
returns excerpts; the native release gate does not pretend to fetch full pages.
