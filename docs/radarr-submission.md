# Manual Radarr submissions

Open `/radarr-submit` on Clonepage. You can add that URL as an editable shortcut (the Film icon fits) and pin it to Favorites.

## Setup

Add these optional settings to the ignored `.env` beside the NAS Compose file, then deploy normally:

```dotenv
RADARR_URL=https://radarr.example.com
RADARR_API_KEY=your-radarr-api-key
```

Use the address the API container can reach. HTTPS certificates are verified; redirects are not followed with credentials. The API key is used only by the backend and is never returned to the browser. Keep Clonepage inside your existing private network. Requests must come from `CLONEPAGE_ORIGIN`, which defaults to `https://clonepage.dledwith.com`. Loopback development also works when both the connection and Host are loopback addresses.

No additional container, qBittorrent credentials, or download-client connection is needed. Only the API container receives the Radarr settings. Back up the existing `data` directory as usual; submission receipts use the existing SQLite database.

## Use

1. Add the movie in Radarr with the quality profile, root folder, and monitoring settings you want.
2. Paste a BitTorrent v1 or hybrid magnet. Supply the complete release name if the magnet has no usable display name. Pure v2 magnets and torrent-file uploads are not supported.
3. Let Radarr match the release, or choose an existing library movie. Select the source indexer when it is configured in Radarr. Optionally supply the total torrent size in GiB.
4. Review the movie, existing profile, parsed quality, source, and warnings. Review does not start a download.
5. Choose **Send to Radarr**. Radarr evaluates and submits the release through `/api/v3/release/push` using its existing configuration.

Missing size is explicit: a magnet may contain `xl` (exact length); otherwise Radarr receives size zero and skips its usual file-size checks. Enter the release page's total torrent size to retain those checks. Release names provide quality information; as with other release submissions, misleading names cannot guarantee the actual downloaded quality.

Radarr decides whether to grab. This page does not force rejected releases, change profiles, add movies, rename files itself, or override hardlinking, import, category, or cleanup settings.

## Seeding and cleanup

Selecting an existing source indexer passes its ID and name, allowing Radarr to use that indexer's existing seeding rules. A source not configured in Radarr uses the download client's defaults. Unlimited seeding means the torrent can remain after import.

Automatic removal requires Radarr's completed-download handling and Remove Completed option, a successful import, and the supported seeding goal being reached with the torrent stopped. Category and post-import-category settings also affect tracking. This form cannot make an unlimited-seeding configuration automatically remove completed torrents while preserving that configuration.

The initial live verification used The General (1926), a public-domain Internet Archive release. Radarr successfully handed the magnet to qBittorrent and created its ordinary grabbed-history event. The test required a separately approved torrent-specific stop-at-completion limit because the download client's defaults allowed unlimited seeding. No global seeding, quality-profile, or import settings were changed. Radarr imported `/data/Movies/The General (1926)/The_General.mpeg`; qBittorrent then logged both torrent removal and torrent-content removal. The completed torrent disappeared from both Radarr’s queue and qBittorrent. The imported public-domain test movie remains in the library.

## Results and safe retries

A successful HTTP response or an approved decision alone is not proof of a download. **Download started** requires the matching torrent infohash in Radarr's grabbed history. **Check status** can subsequently confirm an imported-history event. Neither label claims that qBittorrent has removed its data; this tool deliberately has no qBittorrent connection.

An interrupted or ambiguous request remains **Awaiting confirmation**. Check status or open Radarr history. The form never automatically retries a submission. An explicit **Retry same request** reuses its request ID; stored receipts and infohash checks prevent duplicate pushes, including after restarting the API. A new request for a torrent with an unresolved/started/imported receipt returns that receipt instead of re-grabbing it. Rejected releases may be corrected and reviewed again. This conservative guard does not provide a force-redownload function.

The database stores request IDs, torrent hashes, a request digest, movie IDs, release names, and results. Magnets, tracker URLs/passkeys, and API keys are not saved. Drafts live only in page memory. Avoid navigating away before copying any draft you need to keep.

## Why use Clonepage?

Existing tools investigated included [arrctl](https://github.com/corinthian/arrctl) (a release-push CLI), [autobrr](https://autobrr.com/) (automated release filters and actions), and [Magnetarr](https://github.com/vche/magnetarr) (adding library movies from links). None provided the small, existing-movie magnet-paste web workflow requested here without a broader tool or different workflow. This implementation reuses Clonepage's current Docker deployment.

References: [Radarr API](https://radarr.video/docs/api/), [release-push implementation](https://github.com/Radarr/Radarr/blob/develop/src/Radarr.Api.V3/Indexers/ReleasePushController.cs), [Radarr completed-download settings](https://wiki.servarr.com/radarr/settings), [test film](https://archive.org/details/TheGeneral).
