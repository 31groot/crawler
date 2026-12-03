# Build phases

Do one phase at a time. Each phase ends with a commit, a short summary, and a stop to wait for review (see CLAUDE.md). Every live run is capped: `--max-pages`, `--max-items` and `--dry-run`, all defaulting to small values. Reordering phases needs the user's approval.

**Minimum submission: Phases 0–7.** Phases 8 and 9 complete the deliverables.

| # | Phase | Status |
|---|---|---|
| 0 | Skeleton and manual login | done |
| 1 | Raw capture, rate limiter, guard | done |
| 2 | Schema inspection (**stop for approval**) | done |
| 3 | Extractors, store, tests | done |
| 4 | Pagination, checkpoint, resume | 4a reels + 4b posts done (live, end of feed); 4c photos pagination skipped (unverified) |
| 5 | Run report and profile status | not started |
| 6 | Media and ffmpeg | not started |
| 7 | 8-profile crawl in background | not started |
| 8 | Video-URL resolver and queue/failover test | not started |
| 9 | README, demo, cleanup | not started |

---

## Phase 0: Skeleton and manual login
- `pyproject.toml` (uv) with playwright, httpx, pyyaml, pytest. `config.yaml` holds accounts, caps, rate limits and proxies.
- `cli.py` with subcommands `login <account>`, `check <account>` and `crawl <url>` (stub), plus global cap flags.
- `login` opens real Chrome on a persistent profile (`profiles/<account>/`) and waits while the user logs in by hand. It never types credentials.
- `check` reports one of: logged in, login wall, or checkpoint.

**Done when:** `contrails login acct1` followed by `contrails check acct1` prints "logged in".

## Phase 1: Raw capture, rate limiter, guard
- `ratelimit.py`: per-account token bucket with randomized waits (most short, a few long), plus hourly and daily caps from config. Records every wait, for the run report.
- Guard (shared helper): detects checkpoint, login or block pages and raises `StopCrawl`. It never retries.
- `capture.py`: listens to `/api/graphql/` responses and the embedded `<script type="application/json">` blocks from the first page load. Each one is saved to `output/<profile>/raw/<section>/NNNN.json` with request metadata (doc_id or friendly name, variables).
- Profile URL normalization covers `/<vanity>/`, `/<vanity>/reels/` and `profile.php?id=…&sk=…`. This is enough for the 8 task URLs. Video URLs come in Phase 8.
- `worker.py` (minimal): open the profile, scroll like a person up to the caps, and run the guard on every navigation. Images, video and fonts are blocked.

**Done when:** `crawl <profile-url> --max-pages 3` leaves raw JSON files on disk and no warnings show up on the account.

## Phase 2: Schema inspection (stop for approval)
- `scripts/keypaths.py` walks the raw files and prints the key paths it finds for items such as post id, `creation_time`, message text, `feedback` counts, media URIs, `page_info`/`end_cursor`, and owner/actor.
- Capture samples from every section: timeline, reels, videos, photos and About.
- **Show the user the key paths and wait for approval** before writing extractors.

**Done when:** the user has approved the field map, saved as `docs/SCHEMA.md`.

## Phase 3: Extractors, store, tests
- `extractors.py`: pure functions from raw JSON to records for profile/About, post, reel/video and photo. They walk the JSON generically, keyed on the approved paths.
- `store.py`: per-profile `profile.json` plus `*.jsonl` files, deduplicated by ID and append-only.
- Representative raw files go in `tests/fixtures/`, with pytest per extractor.
- A `reextract <profile>` command rebuilds records from the raw files without crawling again.

**Done when:** pytest passes and one profile has correct JSONL output, spot-checked against the live page.

## Phase 4: Pagination, checkpoint, resume
- Sections: about, posts, reels, videos, photos, each as its own unit with its own checkpoint.
- The first load is a real page load, then in-page GraphQL calls continue from the saved `end_cursor`, using the page's own tokens and paced by the rate limiter.
- Checkpoint after every page in SQLite: cursor, count of seen IDs, done flag.
- End of feed means `has_next_page == false`. Stall detection: no new IDs after N attempts or T seconds. Recovery ladder: retry with backoff → reload → resume from the cursor → give up on the section and mark it in the report.
- **Kill-and-resume test:** kill the process mid-crawl, rerun, and confirm it continues from the checkpoint with no duplicate records.

**Done when:** one profile is crawled to `has_next_page == false` in every section, and the kill-and-resume test passes.

## Phase 5: Run report and profile status
- `output/<profile>/run_report.json` contains:
  - items per section
  - whether the end of the feed was reached, per section
  - stalls, recoveries and resumes, with timestamps
  - request counts: page loads and GraphQL calls
  - the distribution of rate-limiter waits (min, median, p90, max)
  - warning signs seen
- Profile status is one of `ok`, `empty`, `unavailable` (removed or private) or `blocked` (stopped by the guard).
- Reports merge across resumed runs; they are never overwritten blindly.

**Done when:** the Phase 4 profile and its kill-and-resume run produce one accurate merged report.

## Phase 6: Media and ffmpeg
- `media.py`: async httpx downloads with high concurrency and no account cookies, into `media/<item_id>/`.
- Images use the highest resolution available. Videos use the progressive URL if present, otherwise DASH video and audio merged with ffmpeg. yt-dlp is only a fallback.
- Expired URLs (403/410) are re-extracted from a fresh capture or marked as missing in the report. Downloads are idempotent: existing files are skipped.

**Done when:** one profile's media is fully downloaded and every record points to a file on disk, or is marked missing with a reason.

## Phase 7: Start the 8-profile crawl in the background
- `crawl --file urls.txt` runs the task URLs one after another, **smallest profile first**, on the primary account with conservative limits. The run sets its own caps explicitly.
- It runs in the background and is resumable through the Phase 4 checkpoints. Progress is checked through the run reports.

**Done when:** the crawl is running, and every profile ends with a report and a status as it finishes.

## Phase 8: Video-URL resolver and queue/failover test
- Resolver: `/reel/<id>`, `/watch/?v=` and `/<user>/videos/<id>` resolve to the owner, read from the captured JSON. Tests use saved responses.
- `queue.py`: SQLite job queue of `(profile, section)` jobs with lease and requeue. Account pool with primary and standby accounts, and a circuit breaker.
- **Failover test with a fake worker:** it simulates a block, and the job is requeued and resumed by another fake account from the checkpoint. No live second account is used.

**Done when:** resolver tests and the failover test pass.

## Phase 9: README, demo, cleanup
- README: setup, how to run, design decisions (linking ARCHITECTURE.md), the scaling path, and known limitations (from `docs/LIMITATIONS.md`).
- Record a demo of at most 5 minutes showing one profile end to end.
- Final check of the output and reports for every profile, and remove dead code.

**Done when:** everything is pushed, data is delivered and the demo is recorded.
