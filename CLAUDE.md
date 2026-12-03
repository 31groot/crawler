# Contrails Facebook crawler

Read ARCHITECTURE.md (locked) and docs/ASSIGNMENT.md before doing anything.
Do not change the architecture. If you think it must change, stop and ask me.
Phase order and status live in docs/PHASES.md; ask before reordering.

## Working rules
- Work on ONE phase at a time. When done, stop, summarize, and wait for me.
- Commit after each working step with a clear message.
- Never run a live crawl without hard caps: always support --max-pages,
  --max-items and --dry-run, and default them to small values.
- Never auto-retry through a checkpoint/login/block page. Stop and report.
- I log in to Facebook manually, once per account. Never write code that
  types credentials or solves captchas/checkpoints.
- Save every raw GraphQL/JSON response to output/<profile_id>/raw/.
  Extractors are pure functions tested on these saved files (pytest).
- Don't guess Facebook's JSON schema. Inspect real captured responses first,
  and show me the key paths you found before writing extractors.
- Keep code small and readable: asyncio, type hints, no framework sprawl.
- Config (rate limits, caps, proxies, account names) lives in config.yaml.
- Keep a running list of known limitations in docs/LIMITATIONS.md for the README.

## Layout
src/contrails/{resolver,queue,worker,capture,extractors,store,media,ratelimit,cli}.py
tests/  fixtures/ (saved raw responses)