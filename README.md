# content-pipeline
Hermes plugin: Instagram + LinkedIn content calendar with a human approval gate. Shared across all profiles (`~/.hermes/content-pipeline/posts.db`).
Only the desktop UI can approve; any edit resets approval.
Install: `hermes plugins install Snoe0/content-pipeline` (server) and the desktop app via Settings → Capabilities → Plugins → Install from Git (check "Desktop").

## Publishing to Instagram (v0.5)
`content_publish_due` publishes approved, due, unedited posts through the **Executor MCP** (`mcp__executor__execute`), so it must run in a profile where Executor is connected (e.g. a cron job in `somed`). LinkedIn still reports `blocked`.

- **Account is explicit.** Instagram posts need `account: personal | business` (yurikorolevonline / muntin.studio) before they can be submitted. Posts without one are never published (`blocked`), so nothing is guessed. Setting or changing the account resets approval.
- **Order of a run:** claim the post (`approved → publishing`, atomic, so two runs can't both publish) → `getLimit` quota → `media.list` duplicate check (same caption already live → marked `published` with that permalink, nothing posted) → stage media → `createContainer` (carousel items in order, then the carousel / reel / image) → wait for `FINISHED` → `publish` **once** → `media.get` permalink.
- **`publish` is never retried.** If it errors, `media.list` decides: live → `published`; not live → `failed` with the error (a human re-submits).
- **Results:** `published`, `already_live`, `blocked` (stays approved and is tried next run: no account, quota, Executor not connected, no media host), `failed` (needs a human), `skipped`. A post stuck in `publishing` means a run died mid-publish: check Instagram, then `content_mark_published` or cancel it.
- **`dry_run`** only runs the read-only checks (quota, duplicates, account, media types).
- **`content_mark_published`** records a post that went live some other way, so it is never published again.
- **Reels:** a single `.mp4/.mov` posts as `REELS` (`options.share_to_feed`, default true). **Trial reels** (`options.trial_reel: manual | performance`) are blocked unless `CONTENT_PIPELINE_TRIAL_REELS=1`, because Executor's `createContainer` signature doesn't list `trialParams` and a dropped flag would show the reel to followers.

### Public media hosting
Instagram downloads media from public URLs. Media that are already `https://` URLs are used as is. Local files need a host, chosen with `CONTENT_PIPELINE_MEDIA_HOST`:

| Host | Settings | Notes |
|---|---|---|
| `none` (default) | none | Local files → `blocked`. |
| `r2` (recommended) | `R2_ACCOUNT_ID`, `R2_ACCESS_KEY_ID`, `R2_SECRET_ACCESS_KEY`, `R2_BUCKET` | Uploads to a **private** Cloudflare R2 bucket, gives Instagram 1-hour presigned HTTPS links, deletes the objects afterwards. No open ports. |
| `ephemeral` | `CONTENT_PIPELINE_PUBLIC_BASE` (e.g. `http://50.6.205.114:8765`), optional `CONTENT_PIPELINE_PUBLIC_PORT`, `CONTENT_PIPELINE_UFW=0` to skip ufw | Serves copies under a random path from this machine for one publish, `ufw allow` only while it runs, all closed/removed in `finally`. Plain HTTP on the VPS IP. |

## Tests
`cd tests && python -m unittest` (stdlib only; the Executor is faked, nothing reaches Instagram).
