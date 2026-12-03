# Known limitations

Running list, folded into the README in Phase 9.

- **Block detection is English-only phrase matching** (`worker.BLOCK_PHRASES`). An account set to another language, or new wording from Meta, would be missed. Checkpoint and login detection use the URL and cookies, so they don't depend on language.
- **Single IP, no proxies:** only one account crawls at a time. The others are standby, so throughput is one account's safe rate.
- **`--max-items` can overshoot by up to one page.** The cap is checked between pages, and a page arrives whole: up to 10 reels (`count=10`) or 3 posts (`count=3`) per request, and the first HTML page can carry 10 more. So a run stops at most one page past the cap. All captured items are kept, because raw responses are never trimmed.
- **Raw responses can contain the viewing demo account's own identity** (name, ID) inside Facebook's JSON. Request tokens (`fb_dtsg`, `lsd`, `__user`, `av`) are stripped from `*.meta.json`, but response bodies are saved untouched. They are to be scrubbed before delivery (Phase 9).
- **Guard markers are English-only** (`guard:` in config.yaml). If a marker is missing or Facebook changes the wording, the guard reports "unknown" and stops the crawl. This fails safe, but the run is lost.
- **Routing every request to block media disables Chrome's HTTP cache** for the crawl session.
- **Follower and following counts are rounded strings** ("453K followers"), and so are reel plays and shares (`play_count_reduced`, `share_count_reduced`). Facebook doesn't send exact numbers.
- **No friend count on professional-mode profiles.** They show only followers and following.
- **Reels give only a total reaction count.** The breakdown by type exists for timeline posts only.
- **Bio, cover photo, About details and contact** are verified on one rich profile (100046911284829). Photo, link and text posts, friend count and photos pagination are still unverified (SCHEMA.md §10).
- **Only video attachments are verified in posts.** Photo, link and shared-post attachments are stored as `{type, id, unverified: true}` until a sample exists (see SCHEMA.md §5).
- **A reel and its timeline post can report slightly different counts.** They come from responses captured at different times, and reels round shares and plays ("4.5K"). The post record is exact for shares.
- **`rebuild` re-decodes every raw file of a profile.** That's fast here (0.7 s for 49 files), but it grows with profile size. Phase 4 can append per page with `Store.append` instead.
- **Photos pagination is unverified.** The sample profile has 1 photo, so its pagination query is unknown. `photos` (and `about`) use the capped scroll loop instead of replay.
- **Waits between replays are mouse-only.** They contain no wheel or scroll events, so nothing we do can trigger the page's own feed loading (a wheel-based gesture was attributed a feed request live on 2026-12-03). The request pattern matches the page's own, but a reader would normally scroll too.
- **Responses with GraphQL errors stop the crawl** instead of entering the stall ladder (Phase 1 safety rule). The ladder handles timeouts, empty pages and pages that make no progress.
- **Gesture history across live runs** (from `logs/acct1.jsonl`; only runs with replays or gestures are listed):

  | Run | Profile / section | Waits between replays |
  |---|---|---|
  | `20261203T155526Z`, `20261203T155650Z` | alexnazarovfilm / reels (kill-and-resume, 9 replays) | plain sleep, no gesture (before gestures existed) |
  | `20261203T162143Z` | 100046911284829 / posts (2 replays) | **wheel** v1: scroll up, then partly back down; 2 gestures |
  | `20261203T163903Z` | 61596822062123 / posts (stopped, 0 replays) | **wheel** v2: wheel only when not at the top; scrollY not logged; 1 gesture |
  | `20261203T164927Z` | 61596822062123 / posts (stopped, 0 replays) | **wheel** v2 (scrollY 368→274); 1 gesture |
  | `20261203T170015Z` | 61596822062123 / posts (6 replays, end of feed) | **mouse-only**; 6 gestures, 0 GraphQL |

  All runs from `ea14974` onward use mouse-only gestures.
- **The yt-dlp fallback contacts facebook.com without cookies.** It runs only for a video whose CDN links (DASH and progressive) have all failed. It requests the public reel page from the same IP, but not as the account.
- **Photos and About ("scroll sections") are checkpointed only from commit `d878b52` (2026-12-03) onward.** Earlier runs show them in `run_report.json` as `not checkpointed`, with their raw-file counts; their items still come from the JSONL files. A rerun loads these sections again (no cursor to resume). That costs 1 page load each, because a section stops as soon as its first page says there is nothing more, or when a scroll adds no new items.
- **Photo posts only expose a feed-size image** (`photo_image`, ~526 px wide; SCHEMA.md §5b). When the same photo also appears in the photos tab, the full-size file is downloaded instead, and `media_index.jsonl` sets `low_res` per file to say which one is on disk.
- **Disk-space guard:** the crawl stops cleanly before any action, and media skips the remaining files, when free space drops below `caps.min_free_gb` (1 GB). A raw save that fails (for example, disk full) stops the crawl instead of being lost silently. The media size estimate covers DASH videos only; progressive-only videos have no size until downloaded.
- **Album (multi-photo) posts aren't extracted yet.** First sample: `digitalsophiaaa`, post `122119672869490732`, `raw/posts/0038.json.gz`. Its attachment style is `StoryAttachmentAlbumStyleRenderer`, its `media` holds only `{__typename: Photo, id}`, and the photos are under `styles.attachment.all_subattachments`. Until extraction is added, the record is `{type: photo, unverified: true}` and `media_index.jsonl` marks the file missing ("no downloadable source in the record"). Adding it needs no new requests: rerun `reextract` and `media`.
- **Crawl stopped early on 2026-12-03** with 1.4 GB of disk free. Three task profiles were never crawled (`TinyTrouble3`, `Alexander.Blake5p`, `61595419017309`), and none of the five crawled profiles is complete. See the README results table and each `run_report.json`.
