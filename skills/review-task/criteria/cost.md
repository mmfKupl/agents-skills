# Cost of the change

Most changes cost nothing worth measuring; say nothing about cost then. Look closer only
when the change adds or moves work that runs often, for many users, or on large data.

- Extra requests, queries, file or model loads, or full parses per user action or per
  request, including the same lookup done twice on one path, and N+1 loops.
- Work per request that grows with the size of the data: a whole document, table or
  collection read or copied where a part would do.
- Work moved to a hot path or to every user: a check, a load or a parse that used to run
  for a few callers now runs on each call.
- Caching that is added, removed or keyed differently, and when it is invalidated: a
  deploy or a schema change that empties it at once and sends every first request to
  the slow path together.
- Memory kept after the work is done: listeners, timers, caches or references that grow
  with use.
- Evidence is a count, not a benchmark: the calls or queries one action makes, counted in
  the existing tests or in a small probe on the base and on the head. Time it only when
  a count cannot settle it, on realistic data, base against head.
