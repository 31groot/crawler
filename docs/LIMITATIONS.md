# Known limitations

Running list, folded into the README in Phase 9.

- **Block detection is English-only phrase matching** (`worker.BLOCK_PHRASES`). An account set to another language, or new wording from Meta, would be missed. Checkpoint and login detection use the URL and cookies, so they don't depend on language.
- **Single IP, no proxies:** only one account crawls at a time. The others are standby, so throughput is one account's safe rate.
- **`--max-items` is enforced only from Phase 3.** Phase 1 caps by scroll pages only, because nothing counts items before the extractors exist.
- **Raw responses can contain the viewing demo account's own identity** (name, ID) inside Facebook's JSON. Request tokens (`fb_dtsg`, `lsd`, `__user`, `av`) are stripped from `*.meta.json`, but response bodies are saved untouched. They are to be scrubbed before delivery (Phase 9).
- **Guard markers are English-only** (`guard:` in config.yaml). If a marker is missing or Facebook changes the wording, the guard reports "unknown" and stops the crawl. This fails safe, but the run is lost.
- **Routing every request to block media disables Chrome's HTTP cache** for the crawl session.
- **Follower and following counts are rounded strings** ("453K followers"), and so are reel plays and shares (`play_count_reduced`, `share_count_reduced`). Facebook doesn't send exact numbers.
- **No friend count on professional-mode profiles.** They show only followers and following.
- **Reels give only a total reaction count.** The breakdown by type exists for timeline posts only.
- **Bio, About details and contact info** are unverified: the Phase 2 sample profile has none, or they sit on About sub-pages that haven't been captured yet.
