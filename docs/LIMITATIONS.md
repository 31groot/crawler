# Known limitations

Running list, folded into the README in Phase 9.

- **Block detection is English-only phrase matching** (`worker.BLOCK_PHRASES`). An account set to another language, or new wording from Meta, would be missed. Checkpoint and login detection use the URL and cookies, so they don't depend on language.
- **Single IP, no proxies:** only one account crawls at a time. The others are standby, so throughput is one account's safe rate.
