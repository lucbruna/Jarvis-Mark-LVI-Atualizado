# Mark LVI — Plugins

Drop-in plugins live in `plugins/`. Each file defines `PLUGIN` and `run(parameters, player=None, session_memory=None)`.
No core edit is needed to add one — JARVIS discovers plugins at startup.

## Limits and trust

Every plugin file is checked before it is imported:

| Rule | Value | Where |
| --- | --- | --- |
| Largest file | 512 KB | `MAX_PLUGIN_BYTES` |
| Time in `run()` | 20 s, or `PLUGIN["timeout"]` (max 300) | `RUN_TIMEOUT_S` |
| New file | starts OFF until approved once | `config/plugin_trust.json` |
| Changed file | flagged; blocked only if `plugin_review_strict` is on | same |

`config/plugin_trust.json` records the sha256 of each file the user agreed to.
On the first start after this feature, every file already in `plugins/` is recorded as
approved, so an update never switches off what was working. A file that arrives later is
new: it loads, it shows in the plugin manager as REVIEW, and it cannot run until the user
clicks twice on that button.

After the limit, the caller stops waiting and the plugin's thread is left behind (daemon).
A plugin that must touch Qt widgets itself sets `PLUGIN["inline"] = True`; that call runs on
the UI thread and has no deadline.

`core/plugin_api.py` gives the three calls a plugin usually needs: `ask()` / `ask_json()`
(no key, has a deadline, never raises), `confirm_request()` (asks on screen before an
irreversible step) and `log(player, text)`.

## Credentials

Plugin credentials are stored under `plugin_config[<namespace>]` in `config/api_keys.json`.
Set them via the settings UI or `memory.config_manager.save_plugin_config`.

## Recently added

- slack_notify, discord_notify — webhook notifications
- obsidian_note, onenote_note, apple_notes, microsoft_todo — notes/tasks
- reddit_post, twitter_post, linkedin_post, instagram_post, twitch_open
- aws_cli, azure_cli, gcp_cli, gitlab_open, bitbucket_open, jenkins_trigger, terraform_run
- figma_open, canva_open, blender_render, davinci_open, audacity_open, handbrake_encode, ffmpeg_convert, plex_open
- quickbooks_open, xero_open, shopify_open, woocommerce_open, wordpress_open, google_analytics_open
- ifttt_trigger, zapier_trigger, hue_control, apple_music_open, netflix_open
