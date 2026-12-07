# Auto-post with n8n (Instagram Reels + Facebook Reels)

Each brand has its **own three flows**, its **own Meta token** and its **own Sheet**. Nothing is shared between brands except the Supabase bucket that briefly hosts the video file.

| File | What it does |
|---|---|
| `<brand>/flow-<brand>-intake.json` | Webhook that tygflow calls. Signs a Supabase upload, then adds the reel to the brand Sheet tab **Post Queue** (status `queued`). |
| `<brand>/flow-<brand>-publisher.json` | Every 15 min: takes the oldest due `queued` row → Instagram Reel (container → wait → publish) → Facebook Reel (start → upload by `file_url` → publish) → marks the row `posted` (or `failed` with the reason). One post per run, so nothing double-posts. |
| `<brand>/flow-<brand>-errors.json` | Error handler for both flows: writes to the **Flow Errors** tab. |

Graph API version: **v27.0**. Checked end-to-end in n8n 2.49 against a mock Meta + Supabase (`scripts/n8n_live_test.py`), never against your real accounts.

## One-time setup (per brand, example SoleBlessing = `sb`)

1. **Sheet**: make one Google Sheet per brand, share it with the service account email (Editor), then on the Mac:
   ```bash
   export FLOW_GOOGLE_SA_JSON=~/keys/flow-sa.json      # outside the repo
   export FLOW_SHEET_ID_SB=<sheet id from the URL>
   python -m tygflow sheets-setup --brand sb           # adds Flow Log, Post Queue, Flow Errors + a test row
   ```
2. **Supabase** (once for all brands): create a **public** Storage bucket named `flow-reels`. Meta downloads the video from its public URL. The service-role key stays inside n8n only.
3. **n8n credentials** (Credentials → New). The names must match exactly:
   | Name | Type | Value |
   |---|---|---|
   | `Flow SB intake secret` | Header Auth | Name `X-Flow-Secret`, Value = a long random string |
   | `Meta SB page token` | Header Auth | Name `Authorization`, Value `OAuth <SB Page access token>` |
   | `Flow SB Google service account` | Google Service Account | the same service account JSON |
   | `Flow Supabase` | Supabase | your project URL + service-role key (shared) |

   The Page token needs `instagram_basic`, `instagram_content_publish`, `pages_read_engagement`, `pages_manage_posts`, `pages_show_list`. Use a long-lived Page token.
4. **Import** the three `sb` files (Workflows → Import from file). In each **Config** node replace:
   `CONFIG_SHEET_ID_SB`, `CONFIG_IG_USER_ID_SB` (Instagram business account id), `CONFIG_PAGE_ID_SB`, `CONFIG_SUPABASE_URL` (e.g. `https://xyz.supabase.co`).
   In Intake and Publisher → Settings → Error workflow, pick **Flow SB · Errors**.
5. **Activate** Intake and Publisher.
6. **On the Mac**, store the webhook URL + secret in the Keychain (never in a file):
   ```bash
   security add-generic-password -s tygflow -a FLOW_N8N_URL_SB    -w 'https://<you>.app.n8n.cloud/webhook/flow-sb-intake'
   security add-generic-password -s tygflow -a FLOW_N8N_SECRET_SB -w '<the same random string>'
   ```
   The dashboard then shows **Auto-post · ready** for that brand.

## Using it

- Dashboard: after a render, check the caption and click **Queue to post** (that click is your approval), or choose **Auto-post (queue)** before **Edit the video**.
- CLI: `python -m tygflow post --brand sb --run-id Flow_sb_20261207_1`
- Schedule: next free slot on the cadence (Mon product, Wed lifestyle, Fri promo, Sun community) at the brand's `post_time` in `brands/<id>/post.yaml`, max one post per brand per day.
- To hold a post, change its row in **Post Queue** from `queued` to anything else (for example `hold`).

TikTok, YouTube Shorts and Threads are not auto-posted yet. Their captions are in `post.txt` for each run.

## Re-generate after changes
```bash
python scripts/make_n8n.py
```
