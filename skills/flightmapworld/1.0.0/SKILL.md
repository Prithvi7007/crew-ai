---
name: flightmapworld
description: Native flightmapworld connector guidance.
---

# Flightmapworld

Resolve origin and destination airports if needed; an open-ended destination request is valid and calls for origin-wide discovery when available. Use list_destinations for exploring routes, get_route for a specific route, and find_connections for connecting options; inspect actual schema rather than inventing a date filter. Use returned airport codes, direction, travel dates, currencies, stops and fare scope. Cached lowest fares are not live inventory or a complete timetable. A fare on another date must be labeled as an alternative, not an exact match; null or no matching fare does not mean no flight operates. If direct date-specific data is unavailable, give the matching findings first, explain coverage, and offer a useful next search. Do not invent prices, book anything or claim availability from route existence.

Use only capabilities exposed and authorized for the current project. Guidance does not grant access or replace actual receipts.
