# Contrails Facebook crawler

> **Draft skeleton (2026-12-03).** The results table is a snapshot of the work-in-progress crawls. It will be regenerated from `output/*/run_report.json` after the 8-profile crawl. The demo recording is still to come.

Give it a Facebook profile URL and it downloads everything publicly visible on that profile:
- profile details: name, bio, About fields, links, profile and cover photos, follower counts
- every post and reel: text, timestamp, reaction, comment and share counts, media
- the photos tab
- the media files themselves

It's built to avoid getting the logged-in account flagged, to reach the true end of each feed, and to resume after crashes.

## Quickstart

Requirements: Linux or macOS, Python 3.11+, [uv](https://docs.astral.sh/uv/), Google Chrome, and `ffmpeg`.

```bash
uv sync                                   # installs playwright, httpx, pyyaml, yt-dlp
uv run contrails login acct1 --keep-open 900   # log in BY HAND in the window; warm the account up
uv run contrails check acct1              # -> "logged in"

# crawl one profile (small default caps; add --config config.crawl.yaml for a full run)
uv run contrails crawl "https://www.facebook.com/profile.php?id=61596822062123&sk=reels_tab" \
    --sections reels,posts,photos,about,about_details,about_contact --max-pages 15
uv run contrails media 61596822062123     # download media (CDN only, no account)
uv run contrails reextract 61596822062123 # rebuild all JSON from saved raw responses, offline

uv run pytest -q                          # 128 offline tests
```

Every live command is capped (`--max-pages`, `--max-items`, `--max-actions`, `--dry-run`). Interrupting with Ctrl-C is safe: rerunning the same command resumes from the checkpoint.

## Output

```
output/<profile>/
  profile.json         name, bio, about fields, links, profile/cover photo, followers, category, tabs
  reels.jsonl          one reel per line: text, created_at, reactions, comments, shares, plays, audio, media
  posts.jsonl          one post per line: text, created_at, reactions (+ by type), comments, shares, media
  photos.jsonl         photos tab + intro-tile photos
  media/<item>/…       videos (.mp4, DASH merged), thumbnails, photos; media/_profile/ for picture + cover
  media_index.jsonl    every record → file on disk, or "missing" with the reason; low_res flag per file
  run_report.json      status, end-of-feed per section, resumes, stalls, counts, media summary
  state.sqlite         per-section checkpoint (cursor, pages, status)
  raw/<section>/       every captured response, gzipped, byte-exact (+ .meta.json without tokens)
```

The JSONL files are derived data. `raw/` is the source of truth, and `contrails reextract` rebuilds everything from it.

## Architecture

The full design is in [ARCHITECTURE.md](ARCHITECTURE.md), the field-level evidence in [docs/SCHEMA.md](docs/SCHEMA.md), and the build plan in [docs/PHASES.md](docs/PHASES.md).

```
URL → resolver → crawl sections (one account, one real Chrome) → raw/ (gzip)
                     │  Facebook's own GraphQL JSON, not the page HTML
                     ├─ extractors (pure functions) → JSONL + profile.json
                     ├─ checkpoint (SQLite) after every page
                     └─ media downloader (httpx, CDN only) → media/
```

- **Why Playwright with real Chrome:** Facebook's data arrives as GraphQL JSON in its own page requests. A real, logged-in Chrome profile produces that traffic with genuine tokens and fingerprint. Plain HTTP would need us to forge runtime tokens (`__dyn`, `__csr`, …) that aren't present anywhere on disk (SCHEMA.md §8).
- **Read JSON, not HTML:** the crawler listens to the page's `/api/graphql/` responses and to the JSON embedded in the first page load. It saves them raw, then extracts with pure functions that are tested against redacted real responses.
- **Pagination:** the first page is a real page load. Later pages replay the page's own latest pagination request from inside the page, with only the cursor changed. These replays are paced by the rate limiter, and each wait is filled with mouse-only idle movement.

## How each evaluation criterion is met

### Staying undetected
- **One real Chrome profile per account, logged in by hand once.** The code never types credentials or touches a checkpoint page.
- **Per-account rate limiter:** log-normal waits of 3–10 s (median about 4.5 s) before every navigation, scroll and replay, plus hourly and daily caps that hold across runs, plus a hard per-run action budget.
- **Guard on every page:** a checkpoint, login wall or block page stops the crawl immediately. So does an unknown page (no expected markers), an unavailable profile, or any GraphQL error. None of these is retried.
- **Human-like activity:** real page loads and human-style scrolls. Waits between replays are mouse-only (no wheel events), and every gesture's timing is logged. A stop rule fires if a GraphQL request follows a scroll event we sent.
- **No extra traffic:** media, fonts and images are blocked in the crawling browser and downloaded separately from the CDN without cookies. Session tokens are never written to disk.
- **Single IP:** only one account crawls at a time; the others are standby (`config.yaml`).

### Complete coverage
- **End of feed** means `page_info.has_next_page == false` in Facebook's own response, not a guess from the page. It's recorded per section in `run_report.json`.
- **Checkpoint after every page:** raw saved, then records appended (deduplicated by ID), then the SQLite checkpoint committed.
- **Stall ladder:**
  1. retry with a doubled wait
  2. reload the section
  3. go home, then reload
  4. mark the section stalled, keeping the cursor
- **Resume:** a killed or capped run continues from the saved cursor. This was verified live: SIGINT after 3 pages, and the rerun continued 3 → 9 pages with no duplicates. Offline tests cover the same.
- **Quiet wait:** replays start only after the page has stopped loading on its own (15 s with no requests, 45 s at most).

### Scalability
- The unit of work is a `(profile, section)` pair with its own checkpoint, so any worker can resume any section.
- Speed comes from **more accounts, not faster accounts.** With proxies, several accounts each run their own worker in parallel; without them, one at a time.
- Media is the bulk of the bytes, and it's downloaded concurrently from the CDN with no account involved, so it scales independently.
- Storage is append-only JSONL plus raw gzip per profile. The scaling path is described below.

## Results

_Generated by `python scripts/results_table.py` from `output/*/run_report.json` and `dist/MANIFEST.json` (2026-12-03). **No profile is complete yet**: crawling was stopped by the operator after batch 1's first profile, with 1.4 GB of disk left. Every incomplete section keeps a saved cursor, so a rerun of the same command resumes where it stopped._

| Profile | Status | Reels | Posts | Photos | Bio / cover | End of feed reached | Incomplete because | Media | Zip |
|---|---|---|---|---|---|---|---|---|---|
| `TinyTrouble3` | **not run** | – | – | – | – | – | not started: crawling stopped by the operator on 2026-12-03 (low disk space) | – | – |
| `digitalsophiaaa` | **partial** (ok) | 146 | 111 | 9 | no / yes | reels | posts: stopped (resumable); not crawled: photos, about; last stop: rate cap reached (120/hour, 164/day) | 324/325 files, 940 MB | 1.1 MB, metadata only (media skipped: disk) |
| `61596767847159` | **partial** (ok) | 34 | 33 | 4 | yes / yes | reels | posts: paused at page cap (resumable); about, about_contact, about_details, photos: loaded before checkpoints existed (end not confirmed) | 74/74 files, 613 MB | 613.4 MB, with media |
| `Alexander.Blake5p` | **not run** | – | – | – | – | – | not started: crawling stopped by the operator on 2026-12-03 (low disk space) | – | – |
| `61596822062123` | **partial** (ok) | 21 | 21 | 1 | no / no | posts, reels | about, photos: loaded before checkpoints existed (end not confirmed) | 44/44 files, 35 MB | 35.5 MB, with media |
| `alexnazarovfilm` | **partial** (ok) | 130 | 0 | 0 | no / yes | none yet | reels: paused at page cap (resumable); not crawled: posts, photos, about | not downloaded | 0.5 MB, metadata only |
| `100046911284829` | **partial** (ok) | 10 | 9 | 9 | yes / yes | none yet | posts: paused at page cap (resumable); about, about_contact, about_details: loaded before checkpoints existed (end not confirmed); not crawled: reels, photos | not downloaded | 0.1 MB, metadata only |
| `61595419017309` | **not run** | – | – | – | – | – | not started: crawling stopped by the operator on 2026-12-03 (low disk space) | – | – |

**Deliverable packages** (`dist/`, built by `python scripts/package.py`; sizes in `dist/MANIFEST.json`):
- One zip per crawled profile: `profile.json`, the JSONL files, `media_index.jsonl`, `run_report.json`, and `media/` when the disk allowed it.
- `raw/` is excluded from every zip, because Facebook's raw responses contain the demo account's own name and ID.
- Media is included only while at least 1 GB stays free. `digitalsophiaaa`'s 899 MB of media is therefore not in its zip, but is in `output/digitalsophiaaa/media/`.
- Every zip was scanned for the demo account's identity before being kept.

## Known limitations

The full, running list is in [docs/LIMITATIONS.md](docs/LIMITATIONS.md). The main ones:
- **Counts Facebook rounds:** followers, reel plays and reel shares are rounded strings ("453K"); reels give no reaction breakdown.
- **Friend count:** not present on the professional-mode profiles crawled so far.
- **Album (multi-photo) posts:** not extracted yet. One was captured (`digitalsophiaaa`, `StoryAttachmentAlbumStyleRenderer`, photos under `all_subattachments`), and its raw response is saved. For now it's stored as `{type: photo, unverified: true}` and shows as 1 missing file in that profile's media.
- **Unverified shapes:** link and shared posts, and photos-tab pagination, are unverified for lack of samples.
- **Photo posts:** only a feed-size image URL; the full size is used when the photos tab has the same photo.
- **Language:** guard markers and block detection are English-only.
- **Throughput:** a single IP means one account at a time.

## Scaling path (not built)

| Now | At scale |
|---|---|
| SQLite checkpoint per profile | Postgres or Redis job queue of `(profile, section)` jobs with leases |
| one process, one account | one worker per account plus a sticky proxy, across machines; a circuit breaker moves jobs to standby accounts |
| local `output/` | S3 for `raw/` and `media/`; Postgres for records |
| `rebuild` re-decodes all raw | per-page `Store.append` (already used during crawls); rebuild only on extractor changes |
| media downloads after each profile | a separate, horizontally scaled download pool fed by a queue |

The component boundaries stay the same, so these are backend swaps.
