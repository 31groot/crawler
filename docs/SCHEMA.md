# Schema (Phase 2): approved 2026-12-03

Evidence comes from `output/61596822062123/raw/{reels,posts,about,photos}`, captured 2026-12-03 by `acct1`. A second, richer profile was captured on 2026-12-03 (Phase 4): `output/100046911284829/raw/{posts,about,about_details,about_contact}`, 7 actions. It is verified, has a cover photo, a bio and About details. Rows that this capture confirmed are marked **(rich)**. You can reproduce any path with:
`uv run python -I scripts/keypaths.py output/61596822062123/raw/<section> --redact [--query NAME]`.
The samples are public values from the target profile. The viewing account's own ID and name only appear as `<VIEWER>`; they are found in `CurrentUserInitialData` and in `actor_provider.current_actor` / `viewer_actor` inside feedback.

## 1. Response formats
- **GraphQL** (`NNNN.json.gz`): one JSON object per line. Line 0 is the root `{data, extensions}`. The lines after it are:
  - `$defer$` chunks `{label, path, data}`: `data` is merged into the object at `path`
  - `$stream$` chunks: `data` fills the list slot `path[-1]` (new edges are appended)
- **HTML** (`NNNN.html.gz`): `<script type="application/json" data-sjs>` blocks. Data sits at `["RelayPrefetchedStreamCache","next",[],[queryKey,{"__bbox":{"result":{data,label?,path?}}}]]`. The query name is `queryKey` minus its `adp_` prefix and hash suffix. The same root, defer and stream rules apply.
- `scripts/keypaths.py` already has `merge()`, which handles both cases. A check on `posts/0010`: the merge gives 3 edges plus `page_info`.

## 2. Queries

| Content | Query | doc_id | Where |
|---|---|---|---|
| Profile header | `ProfileCometHeaderQuery` | — | HTML on every tab |
| Reels, page 1 | `ProfileCometTopAppSectionQuery` | — | HTML, `reels/0000` |
| Reels, page 2+ | `ProfileCometAppCollectionReelsRendererPaginationQuery` | `29316140094704767` | `reels/0010`–`0011` |
| Posts, page 1 | `ProfileCometTimelineFeedQuery` (+ `ProfileCometTimelineListViewRootQuery` for intro tiles) | — | HTML, `posts/0000` |
| Posts, page 2+ | `ProfileCometTimelineFeedRefetchQuery` | `28574340488905863` | `posts/0009`–`0015` |
| About (overview, details, contact) | `ProfileCometAboutAppSectionQuery` | — | HTML of `sk=about`, and of the sub-page URLs linked from the overview (`sk=directory_basic_info`, `sk=directory_contact_info` on both profiles) |
| Intro tiles | `ProfileCometTimelineListViewRootQuery` (HTML, first tiles) and `ProfileCometTilesFeedPaginationQuery` (`29300686212907213`, the rest) | — / `29300686212907213` | posts page; the page sends the pagination query itself on load. `page_info.end_cursor` is a tile name (e.g. `"contact_info"`) |
| Photos, page 1 | `ProfileCometTopAppSectionQuery` | — | HTML, `photos/0000` |
| Tab list (not content) | `ProfileCometAppSectionFeedRootQuery` / `…PaginationQuery` | `29303410245976720` / `29575575392059494` | lists the profile's tabs; `about/0004` also re-delivers the reels block |

**Noise** (ignore):
- `FBYRPTimeLimitsEnforcementQuery`
- `fetchMWChatVideoAutoplaySettingQuery`
- `CometNotificationsDropdownQuery`
- `CometSearchBootstrapKeywordsDataSourceQuery`
- `OhaiWebPublicKeyConfigQuery`
- `useMWEncryptedBackupsFetchBackupIdsV2Query`
- `RTWebCallBlockSettingHooksQuery`
- `usePseudoBlockedUserInterstitialF3Query`
- `MAWVerifyThreadCutover_ContactCapabilities2Query`
- `CometHovercardQueryRendererQuery`
- in the HTML: the messenger, `LSPlatform…`, settings, badge, logout and search preloaders

## 3. Profile
Base: `ProfileCometHeaderQuery` → `data.user.profile_header_renderer.user`, written `U` below.

| Field | Path | Sample |
|---|---|---|
| id / name / url | `U.id`, `U.name`, `U.url` | `61596822062123`, `Grand Nova Spring` |
| profile photo | `U.profilePicLarge.uri` (also `…Medium`, `…Small`); photo page `U.profilePhoto.url` | `https://scontent…fbcdn.net/v/t39.30808-1/927202453_…` |
| cover photo | `U.cover_photo` (null when absent) → `.photo.{id, url (photo page)}`, `.photo.image.{uri,width,height}`, `.focus.{x,y}`; `.photo.viewer_image` has width and height only (2048×1365) and no URI | **(rich)** `1317772393129791`, image 640×960 |
| bio | About overview: `profile_fields.nodes[]` with `field_type = "bio"` (section `directory_bio`), text in `title.text` | **(rich)** `"I create music, short films and comedy skits…"` |
| followers / following | `U.header_top_row.profile_user.profile_social_context.content[].text.text` | `"453K followers"`, `"0 following"`: **rounded strings** |
| category | `U.header_top_row.profile_user.profile_intro_card.context_items.edges[].node.short_title.text` | `"Personal blog"` |
| verified | `U.show_verified_badge_on_profile` | `false`; **(rich)** `true` |
| tabs | `U.profile_tabs.profile_user.timeline_nav_app_sections.edges[].node.{tab_key,name,url}` | about, mentions, reels_tab, photos, live_videos, friends (labelled "Followers"), map, reviews_given |
| About fields | `ProfileCometAboutAppSectionQuery` → `data.user.about_app_sections.nodes[0].activeCollections.nodes[].style_renderer.profile_field_sections[].profile_fields.nodes[].{field_type,title.text}` | `category` / `"Personal blog"` |
| About sub-pages | `…about_app_sections.nodes[0].all_collections.nodes[].{name,url}` | Category, Details (`sk=directory_basic_info`), Contact info (`sk=directory_contact_info`); **(rich)** Intro, Category, Details, Links, Contact info |
| About details / contact | same query and path on each sub-page; each page shows only its own fields | **(rich)** details: `ratings` "56% recommend (394 reviews)", `address` "Los Angeles, CA, United States", `business_hours` "Always open"; contact: `business_messenger` |
| links | intro tile with `profile_tile_sections.edges[].node.profile_tile_section_type = "LINKS"` → `…profile_tile_views.nodes[].view_style_renderer.view.profile_tile_items.nodes[].directory_tile_item_renderer.tile_item.extra_text_items[].key.ranges[].entity.external_url` (also `.web_link.url`; label in `.key.text`) | **(rich)** `https://hoo.be/johnnyvalentinee` ("hoo.be"), `https://staryo.com/johnnyvalentine/message` |
| intro tile types | `profile_tile_sections.edges[].node.profile_tile_section_type` | **(rich)** `BASIC_INFO`, `LINKS`, `COMMUNITY`, `CONTACT_INFO`, `PHOTOS`; sample: `CONTACT_INFO`, `PHOTOS`. **No tile carries a friend count** on either profile |
| Intro tiles | `ProfileCometTimelineListViewRootQuery` → `data.user.profile_tile_sections.edges[].node.profile_tile_section_type` | `CONTACT_INFO`, `PHOTOS` |

## 4. Reels
`E` = `…aggregated_fb_shorts.edges[i].profile_reel_node.node`, the Story. `M` = `E.attachments[0].media`, the Video.
- On page 1 (HTML), the prefix is `data.node.all_collections.nodes[0].style_renderer.collection`.
- On page 2+ it is `data.node`.

| Field | Path | Sample |
|---|---|---|
| post id | `E.post_id` | `122103704085560735` |
| video id | `M.id` | `1098622446534594` |
| text | `E.message.text` (links: `E.message.ranges[].entity.external_url`) | `"At three o'clock on the afternoon before my wedding…"` |
| timestamp | `E.creation_time` (`M.created_time` is the upload time) | `1795953577` |
| owner | `E.actors[0].{id,name,url}` (also `M.owner`) | `61596822062123` |
| url | `M.permalink_url` | `https://www.facebook.com/reel/1098622446534594/` |
| duration / size | `M.length_in_second`, `M.width`, `M.height` | `15.072`, `480×854` |
| thumbnail | `M.preferred_thumbnail.image.uri` | fbcdn URL |
| plays | `M.play_count_reduced` | `"28K"`: rounded string |
| audio | `M.track_title`, `M.soundtrack_info.{id,type}` | `"Grand Nova Spring · Original audio"` |
| reactions (total) | deferred `FBReelsFeedbackBar_feedback`: `E.fb_reel_react_button.story.feedback.unified_reactors.count` | `1148` |
| comments | deferred: `E.feedback.total_comment_count` | `18` |
| shares | deferred: `E.feedback.share_count_reduced` | `"5"`: rounded string |
| progressive video | `M.videoDeliveryResponseFragment.videoDeliveryResponseResult.progressive_urls[].{progressive_url, metadata.quality}` | `SD`, `HD`; the URLs expire (`oe=` parameter) |
| DASH video | `…videoDeliveryResponseResult.dash_manifests[0].manifest_xml` | inline MPD, about 10 KB, AV1 video and AAC audio |

- `dash_manifest_urls` only points to a debug MPD. HLS fails with `NotEligibleForHls`.
- Reels have **no reaction breakdown by type**, only totals.

## 5. Posts
`P` = `…timeline_list_feed_units.edges[i].node`, the Story.
- On page 1 (HTML) and page 2+ the prefix is `data.node` / `data.user`.
- Edges arrive as 1 root edge plus `$stream$` chunks.

Shorthands:
- `FB` = `P.comet_sections.feedback.story.story_ufi_container.story.feedback_context.feedback_target_with_context`
- `AR` = `FB.comet_ufi_summary_and_actions_renderer.feedback`

| Field | Path | Sample |
|---|---|---|
| post id | `P.post_id` | `122105762301560735` |
| timestamp | `P.creation_time` | `1796239769` |
| text | `P.comet_sections.content.story.message.text` | `"My husband threw me into the rain…"` (4046 chars) |
| owner | `P.comet_sections.content.story.actors[0].{id,name,url}` / `P.feedback.owning_profile` | `61596822062123` |
| url | `P.permalink_url` | `https://www.facebook.com/reel/1690331179154631/` |
| reactions (total) | `AR.adaptive_ufi_action_renderers[UFIStoryReactActionRenderer].feedback.reaction_count.count` | `38` |
| reactions by type | `AR.top_reactions.edges[].{node.localized_name, reaction_count}` | `Like 862, Angry 22, Love 18, …` |
| comments | `FB.comment_rendering_instance.comments.total_count` | `1` |
| shares | `AR.adaptive_ufi_action_renderers[XFBUFIAdaptiveShareActionRenderer].feedback.share_count.count` | `1` (also `i18n_share_count`) |
| media | `P.attachments[].styles.attachment.media`: same Video fields as `M` in §4 (id, permalink, length, thumbnail, progressive_urls, dash_manifests) | `Video 1690331179154631` |

- Pick the adaptive renderer by `__typename`, not by its position in the list.
- **All 21 posts are videos, and they are the same 21 IDs as the reels.** The paths for photo, text-only and shared posts are therefore **unverified**; they need a profile with such posts.

### 5b. Photo posts
Verified on `61596767847159` (2026-12-03, `posts/0013` and `posts/0014`, fixture `photo_post_0013.json.gz`). Attachment style `StoryAttachmentCoverPhotoStyleRenderer` (cover-photo updates). In `P.attachments[].styles.attachment.media` with `__typename = "Photo"`:

| Field | Path | Sample |
|---|---|---|
| id | `media.id` | `122103340245558928` |
| image URL (feed size) | `media.photo_image.{uri,width,height}` | 526×701 |
| full size (no URL) | `media.viewer_image.{width,height}` | 1086×1448 |
| photo page | `media.url` | `https://www.facebook.com/photo/?fbid=122103340245558928&set=a.…` |

The only image URL is the feed-size `photo_image`, so the record and `media_index.jsonl` mark it `low_res: true`. Multi-photo albums, link and shared posts are still unverified.

## 6. Photos
`ProfileCometTopAppSectionQuery` (photos tab) → `data.node.all_collections.nodes[0].style_renderer.collection.pageItems.edges[].node`:
- `node.id` (Photo) = `122098068897560735`
- `node.viewer_image.{uri,width,height}` = 1290×1290
- `node.accessibility_caption` = `"May be a doodle"`
- `url`: the photo page
- `pageItems.page_info.has_next_page` = `false` (1 photo, the profile picture)

### 6b. Intro-tile photos (posts page)
Tile `profile_tile_section_type = "PHOTOS"` → `…profile_tile_views.nodes[].view_style_renderer.view.profile_tile_items.nodes[].node`, with `__typename = "Photo"`:
- `id` = `1689867469253613`
- `viewer_image.{uri,width,height}` = 896×1200
- `owner.id`
- no photo-page URL in the tile; the extractor builds `https://www.facebook.com/photo/?fbid=<id>`

**(rich)** 9 photos (the tile shows a preview, not the whole album); sample: 1. These go into `photos.jsonl`, deduplicated with the photos-tab records.

## 7. Pagination and end of feed

| Feed | page_info location | Chain verified | End reached? |
|---|---|---|---|
| Reels | `aggregated_fb_shorts.page_info.{end_cursor,has_next_page}` | HTML → 0010 → 0011 | **yes**: `0011` has `has_next_page=false`, after scroll 1 (21 reels: 10+10+1). Scrolls 2 and 3 fetched nothing. |
| Posts | deferred `page_info` chunk at `node.timeline_list_feed_units` | HTML → 0009 → … → 0015 (full cursor strings) | **yes**: `0015` has `has_next_page=false` (21 posts: 1+2+3×6) |
| Photos | `pageItems.page_info` | — | yes, in the HTML |

## 8. Replaying a pagination request in-page
- **Variables:** only these change between pages:
  - reels: `cursor`; `count=10` stays the same
  - posts: `cursor` and `count` (2 on the first refetch, then 3)

  Everything else, including the `__relay_internal__pv__*` flags, is copied unchanged.
  - Reels `id` is the reels collection ID, read from the HTML at `ProfileCometTopAppSectionQuery → data.node.nav_collections.nodes[0].id` (also in the header tabs).
  - Posts `id` is the profile ID.
- **POST form field names** (`posts/*.meta.json → form_keys`; values are never saved): `__a __aaid __ccg __comet_req __crn __csr __dyn __hblp __hs __hsdp __hsi __req __rev __s __sjsp __spin_b __spin_r __spin_t __user av doc_id dpr fb_api_caller_class fb_api_req_friendly_name fb_dtsg jazoest lsd server_timestamps variables`.
- **Where tokens live in the HTML** (script with `__bbox.define[]`):
  - `fb_dtsg` ← `DTSGInitialData.token`
  - `lsd` ← `LSD.token`
  - `__spin_r/__spin_b/__spin_t`, `__hsi` ← `SiteData`
  - `__user`/`av` ← the viewer ID (`CurrentUserInitialData`)
  - `jazoest` appears only inside a URL string in the HTML
  - `__dyn __csr __hblp __hsdp __sjsp __req __s __ccg __crn __aaid` were **not found on disk**; Facebook's JavaScript generates them at runtime
- **Recommendation for Phase 4:** don't build the form. Keep the page's own most recent request for the query in memory (Playwright `request.post_data`), change only `variables.cursor` (and `count`), and send it with `fetch` from inside the page. The live request already carries fresh runtime tokens. To resume after a restart: load the section, let one natural scroll produce a template request, then replay from the saved cursor.

## 9. What `reels/0010` (6.7 MB) contains
- 5.96 MB (89%) is `extensions.all_video_dash_prefetch_representations`: one identical block, repeated on all 71 lines. It lists AV1 video at several bitrates plus AAC audio for the 10 videos, each with a `base_url` and byte-range `segments`.
- About 820 KB is the real data: 10 reels plus 70 deferred chunks.
- **Yes, video URLs are present**, three ways: `progressive_urls` (SD/HD MP4), `dash_manifests[].manifest_xml`, and the prefetch `base_url`s.

## 10. Verification status

**Verified on the rich profile (2026-12-03):** bio, cover photo, verified badge (`true`), and the About details and contact sub-pages (§3). Fixtures `tests/fixtures/rich_*.html.gz` and tests cover them.

**Still UNVERIFIED** (no captured sample yet):
- **Album (multi-photo) posts:** seen once (`digitalsophiaaa` `raw/posts/0038.json.gz`, style `StoryAttachmentAlbumStyleRenderer`, photos under `styles.attachment.all_subattachments`), but **not yet inspected or extracted**.
- **Link, shared and text-only posts.** Single-photo posts are verified (§5b, low-res only). Other attachment types are stored as `{type, id, unverified: true}`.
- **Friend count.** Both captured profiles are in professional mode and show only followers and following, as rounded strings. A personal profile's friends count is unseen.
- **Photos pagination** (§6). The sample has 1 photo, and the rich profile's photos tab wasn't captured.
- **Videos tab.** Neither profile has one.
- **The About "Links" sub-page** was not loaded, but its links come from the LINKS intro tile (§3).
- **Intro tiles:** inspected. Links and photos are extracted (§3, §6b). `BASIC_INFO`, `COMMUNITY` and `CONTACT_INFO` duplicate About fields and aren't extracted separately. No friend count is present.

**Not available from Facebook at all:**
- exact share and play counts for reels (rounded strings only)
- a reaction breakdown for reels (total only)
- exact follower counts (rounded strings such as "8M followers")
