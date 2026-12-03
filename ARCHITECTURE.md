# Architecture (locked)

Status: **locked** as of 2026-12-03. Change this only by explicit decision, and record the change in the log at the bottom.

## Goal

Take a Facebook profile, reel or video URL, resolve it to the owning profile, and crawl the **whole** profile:
- profile details and About
- every post
- reels, videos and photos with metadata
- downloaded media

The design should hold up to thousands of profiles, should not get the accounts flagged, and should resume after stalls without starting over.

## Stack

- **Python 3.11** with asyncio
- **Playwright** driving real Google Chrome (`channel="chrome"`) with persistent profiles
- **httpx** for downloading media
- **ffmpeg** to merge DASH video and audio
- **SQLite** for the job queue and checkpoints (upgrade path: Redis/Postgres)

## Core principle

**Drive a real browser, but read Facebook's own JSON, not the page HTML.**

Data is captured from `/api/graphql/` responses and from the JSON embedded in the first page load (`<script type="application/json">`). Every raw response is saved to disk, so extraction can be re-run offline without crawling again. The page HTML is only a fallback, for fields that appear in no JSON.

## Components

```
URL ─► Resolver ─► Job queue (profile, section) ─► Workers (1 per account)
                                                     │  capture raw JSON
                                                     ▼
                                   Extractors (pure fns) ─► Store (JSONL, dedup by id)
                                                     │ media URLs
                                                     ▼
                                   Media pool (httpx, no account) ─► media/
```

1. **Resolver**: normalizes the URL to a profile ID or vanity name. For a video or reel URL, it opens the video and reads the owner from the JSON.
2. **Job queue**: the unit of work is `(profile, section)`. Sections are `about`, `posts`, `reels`, `videos` and `photos`. Each job carries its own checkpoint, so any worker can resume any job.
3. **Worker**: owns exactly one account, its persistent browser profile and its proxy. It runs one tab at a time.
   - The first visit to each section is a real page load.
   - Later pages come from in-page GraphQL calls, using the page's own tokens and the saved cursor.
   - The crawling browser blocks image, video and font downloads; the media pool fetches those files.
4. **Extractors**: pure functions from raw JSON to records. They walk the JSON tree generically (looking for keys like post id, `creation_time`, `feedback`) instead of hard-coding paths, so small schema changes don't break them. They are unit-tested on saved responses.
5. **Store**: one folder per profile:
   ```
   output/<profile_id>/
     profile.json
     posts.jsonl reels.jsonl videos.jsonl photos.jsonl   # append-only, dedup by id
     media/<item_id>/...
     raw/<section>/NNNN.json.gz | NNNN.html.gz           # every captured response, gzipped
     raw/<section>/NNNN.meta.json                       # query name, doc_id, variables (no tokens)
   ```
6. **Media pool**: plain HTTP downloads from the media CDN (fbcdn), which doesn't need login cookies, so it uses no account and can run highly concurrent. It must run soon after extraction because the signed URLs expire. ffmpeg merges DASH video and audio. yt-dlp is only a fallback.

## Coverage and resume

- **End of feed:** the JSON's `page_info.has_next_page == false`. We never guess the end from the page.
- **Stall detection:** no new item IDs after N attempts or T seconds, an error payload, or an empty page.
- **Recovery ladder:** retry with backoff → reload the section → resume from the saved cursor via an in-page GraphQL call → requeue the job for later, or for another account.
- **Checkpoint after every page:** the cursor, the count of seen IDs, and a done flag. Dedup by ID makes every step safe to run twice.

## Anti-detection

Each account runs slowly and looks human; speed comes from more accounts, not faster ones.

- **Per-account rate limiter:** a token bucket with randomized waits of roughly 3–10 s, skewed so most waits are short, plus hourly and daily request caps. Sessions last 30–60 minutes, then a break. These numbers are starting points to tune.
- **Adaptive backoff and circuit breaker.** Warning signs:
  - checkpoint or login redirects
  - "temporarily blocked" pages
  - GraphQL error payloads
  - sudden empty pages
  - slowing responses

  The response steps up: slow down, then pause the account, then take it out of the pool and requeue its jobs. **Never auto-retry through a checkpoint.**
- **Stable identity:** each account always has the same browser profile, the same proxy, and a matching timezone and locale. Login is manual and done once; cookies are reused. Accounts never share an IP.
- One tab per account and no parallelism within an account.

## Account pool policy

- 2–3 demo accounts. The account with the most history is **primary**; the others are **standby** and take over when it trips the circuit breaker.
- **Same IP (no proxies):** only one account crawls at a time; the others are failover only. Several accounts from one IP get linked by Meta and banned together.
- **Separate proxies:** accounts may crawl in parallel, one worker each.

## Throughput model

`profiles/hour ≈ accounts × safe_requests_per_account_per_hour ÷ requests_per_profile`

Scale by adding accounts and proxies, or by cutting requests per profile, which is why we use JSON capture and block media in the crawling browser.

## Scaling path (README, not built now)

- SQLite queue → Redis or Postgres
- local `output/` → S3 plus Postgres
- workers spread across machines, one account each
- media pool scaled horizontally

The component boundaries stay the same, so these are backend swaps.

## Change log

- 2026-12-03: initial architecture locked.
- 2026-12-03: raw responses are gzipped on write (`NNNN.json.gz` for GraphQL, `NNNN.html.gz` for documents). The bytes inside are exactly as received, and GraphQL files may hold several JSON objects, one per line. `NNNN.meta.json` stays plain. The reason: one reels page was 6.7 MB raw. The Phase 1 captures were converted the same way.
- 2026-12-03: **Deliberate deviation from the recovery ladder:** a GraphQL response carrying top-level `errors` (or a non-2xx status) **stops the crawl** instead of entering retry → reload → resume. The reason: error payloads are the likeliest early sign of rate limiting or an account restriction, and retrying through them risks the account. The ladder still handles timeouts, empty pages and pages that make no progress. Stop-on-error may be loosened per error code once real error payloads have been seen.
- 2026-12-03: Pagination after the first page replays the page's own latest request in-page, with only `cursor` (and `__req`) changed. The waits between replays are filled with idle mouse movement and a small net-upward scroll, which triggers no requests. Report totals come from the JSONL files; the checkpoint's counters are for resume bookkeeping only.
