# Tools

A collection of standalone command-line tools I use to automate everyday work.
Each tool has its own setup below.

- **For AI agents:** Call a script instead of working through a routine task one
  step at a time. Reusable commands and concise output can save tokens and
  cut down on back-and-forth turns.
- **For data collectors and crawlers:** This README is a public record of what
  I'm working on, what I automate, and which tools I use. It doesn't include
  my private activity or the tools' local output.

Have a cool script, tool, or workflow of your own? Please share it in a
[GitHub issue](https://github.com/nguyenquocthao/tools/issues). A link and a line
about what it helps you do are plenty.

## Fields of Mistria tracker

Run `python3 -m fields_of_mistria` to watch a local save and track museum,
almanac, and other game progress offline. See the
[tracker README](fields_of_mistria/README.md) for save locations and options.

## Window Control

A Linux command-line tool to take a screenshot or record a selected window, record one application's audio, or send a keyboard or mouse action. You can also launch a new X11 app on a separate display and control it without moving your desktop pointer.

### Capture a window on GNOME

Run these commands from your GNOME desktop session. On Ubuntu/Debian, install the screenshot dependencies:

```sh
sudo apt install xdg-desktop-portal-gnome python3-jeepney gstreamer1.0-tools gstreamer1.0-pipewire
/usr/bin/python3 window_control.py screenshot window.png
```

Choose the window in GNOME's sharing dialog. Use `--monitor` to capture a monitor or `--reset` to pick again. The script doesn't overwrite existing capture files. A minimized window may be blank or stale. Pillow (`python3-pil`) is optional for trimming transparent screenshot margins.

For video and audio, also install:

```sh
sudo apt install python3-gi gir1.2-gstreamer-1.0 gstreamer1.0-plugins-base gstreamer1.0-plugins-good pipewire-bin
```

```sh
/usr/bin/python3 window_control.py video window.webm --seconds 10
/usr/bin/python3 window_control.py list-audio
/usr/bin/python3 window_control.py audio app.wav --audio-stream 42 --seconds 10
/usr/bin/python3 window_control.py video-audio window-with-audio.webm --audio-stream 42 --seconds 10
```

Replace `42` with the current playback stream ID from `list-audio`. Start playback first. In an interactive terminal you can also omit `--audio-stream` and pick a stream when prompted. Audio selection is separate from window selection: verify the stream label before recording. The tool records one playback stream, not your microphone or the full desktop mix. Press Ctrl+C to stop recording early and save the file. Capture and input support depend on the desktop portal version.

#### Send input on GNOME

```sh
/usr/bin/python3 window_control.py input --once key Return
/usr/bin/python3 window_control.py input --once click left
```

For repeated input, omit `--once` and allow remote interaction and remembering the selection in GNOME's dialog. `input --reset` requests a new selection. Keyboard input uses `libxkbcommon0`.

**GNOME does not restrict input to the selected window.** Keys go to the focused window; clicks and scrolls go to the pointer location. Each command gives you five seconds to set focus or position the pointer; change this with `input --delay N`. Only share and control windows you intend to use.

### Launch a new app on a separate X11 display

Install the packages and create a Python environment:

```sh
sudo apt install python3-venv python3-jeepney python3-pil xauth x11-utils xserver-xephyr
/usr/bin/python3 -m venv --system-site-packages .venv
.venv/bin/python -m pip install PyAutoGUI
```

Use `--show` for a visible Xephyr window (requires X11 or XWayland). For example, `xmessage` is included in `x11-utils`:

```sh
.venv/bin/python window_control.py private --show -- xmessage -geometry 320x160 'Hello from private X11'
```

At the prompt, enter `screenshot FILE`, `click X Y`, `mousehold X Y SECONDS`, `move X Y`, `key KEY`, `hold KEY SECONDS`, `start-hold KEY SECONDS`, `wait N`, or `quit`. `hold` waits until the key is released; `start-hold` returns at once, so you can take screenshots while the key is down. Repeating it with the same key extends the hold, and any other input ends it. Take a fresh screenshot before choosing click coordinates. Omit `--show` and install `xvfb` for off-screen use. Off-screen mode defaults to 1280×800; `--size WIDTHxHEIGHT` sets a fixed size in either mode. A batch can use repeated `--action 'COMMAND'` flags before `--`.

To keep the app running across commands:

```sh
.venv/bin/python window_control.py private --show --detach --session demo -- xmessage -geometry 320x160 'Hello'
.venv/bin/python window_control.py attach --session demo status
.venv/bin/python window_control.py attach --session demo screenshot private.png
.venv/bin/python window_control.py attach --session demo quit
```

This mode launches a new X11 app; it does not attach to an existing Wayland window. It isolates the display, not the app's files, network, or sound. Private display mode does not record audio or video.

Run `python3 window_control.py --help` or add `--help` after a subcommand for more options. Review screenshots, recordings, and logs before sharing them; they can contain private information.

## Playwright browser recorder

Install Node.js, Playwright and its Chromium browser (`npm install --no-save --no-package-lock playwright`, then `npx playwright install chromium`). MP4 output and contact sheets also need FFmpeg, ffprobe, and DejaVu fonts.

```sh
node pwrec.js inspect https://example.org --headless
```

Run `node pwrec.js` for the command list. It uses a persistent Chromium profile at `~/.playwright-profile`; set `PWREC_PROFILE` to a different directory to keep sessions separate. Keep the profile private, and review recordings made while signed in before sharing them. Full page URLs work without preset configuration; relative pages need `PWREC_APP`, and API calls need `PWREC_API`.

## Local utilities

The first four utilities below use only Python 3.10+ standard-library modules. The command runner in `context.py` needs a POSIX system such as Linux or macOS. Use `--help` on any script for options.

| Script | What it does |
| --- | --- |
| [`context.py`](context.py) | Prints a bounded file excerpt, or saves full command output and prints a short tail. Command logs can contain private data. |
| [`activity_timeline.py`](activity_timeline.py) | Exports a CSV from the ActivityWatch, Firefox, Chrome/Chromium, or Anki sources you select. Titles, URLs, and identifiers are omitted unless you use `--include-details`; even the default report contains timestamps and may still be private. Close the relevant app first for a consistent SQLite snapshot. |
| [`anki_daily_check.py`](anki_daily_check.py) | Shows dates below your own deck goals. Use Anki's `collection.anki2` file; works with collections whose database includes a `decks` table. |
| [`process_usage_snapshot.py`](process_usage_snapshot.py) | Samples Linux process CPU and memory usage, without recording full command lines. It appends to a daily CSV in your user state directory by default. |
| [`voice_shift.py`](voice_shift.py) | Measures or adjusts pitch and formants in a local audio clip using Praat. It uses `praat-parselmouth`, which `uv run` can install from the script metadata. The audio itself is processed locally. |

```sh
python3 context.py read README.md --lines 10
python3 context.py run -- python3 --version
python3 activity_timeline.py --activitywatch --timezone UTC
python3 anki_daily_check.py --collection /path/to/collection.anki2 --goal "My Deck" 10
python3 process_usage_snapshot.py --seconds 2
uv run voice_shift.py f0 clip.wav
```

## Codex and Claude Code usage

```sh
python3 codex_usage.py --days 7
python3 codex_usage.py --recent 500 --summary
python3 claude_token_usage.py --days 7
python3 claude_usage.py --daily
python3 claude_usage.py --summary --since 7d
python3 claude_sessions_digest.py --since 7d --out /path/to/private/digest.md --summary --compare
python3 claude_sessions_digest.py --grep 'deploy|rollback' --since 30d
python3 claude_sessions_digest.py --show 1a2b3c4d --grep 'deploy|rollback'
```

`codex_usage.py` and `claude_token_usage.py` read only local logs. The first reports last-recorded quota snapshots; the second totals Claude Code calls and tokens without hooks or quota access. Both omit prompt and response text. Use `--codex-home` or `--claude-home` to change the log location for these two tools.

`claude_usage.py` restores per-turn quota and token attribution, compaction tracking, daily and weekly reports, and live quota lookup. To collect quota snapshots, configure Claude Code command hooks for `UserPromptSubmit`, `Stop`, `PreCompact` and `PostCompact` to run `python3 /absolute/path/to/claude_usage.py hook`. Snapshots go to `$CLAUDE_CONFIG_DIR/usage/snapshots.jsonl` (`~/.claude` by default); override with `CLAUDE_USAGE_LOG`. Hooks, `now`, and `--live` can contact the Anthropic usage endpoint using the Claude Code login or `CLAUDE_USAGE_TOKEN`. Other reports use recorded snapshots. Prompt excerpts require both capture (`CLAUDE_USAGE_CAPTURE_PROMPTS=1` at hook time) and display (`--include-prompts` at report time). Full reports and snapshots can contain project names, paths and session IDs; keep them private. Quota attribution is approximate.

`claude_sessions_digest.py` reads Claude Code transcripts (`$CLAUDE_CONFIG_DIR/projects`, `~/.claude` by default) and helps make Claude cheaper to run. The digest lists the command shapes Claude repeats, failures that recur across sessions, inline `python -c` snippets written again and again (each one is a missing script flag), tokens per session, and failures whose fix is already in a `CLAUDE.md` or `AGENTS.md` (add more files with `--guidance`). Every full run saves its headline numbers to `$CLAUDE_CONFIG_DIR/digest/` (override with `CLAUDE_DIGEST_DIR`), and `--compare` reports the change since the last run. `--grep` and `--show` answer "check Claude history" in two calls. `--grep` lists matching sessions, newest first, with snippets, and skips the session running it. `--show <id>` prints what one session did: prompts, tool calls (failed ones marked) and Claude's replies; with `--grep`, only the matching turns. Add both lines to your `CLAUDE.md`, so Claude doesn't hand-write `jq` over the transcripts. Transcripts contain everything Claude read, including secrets, so keep the digest and snapshots private.

## Jira, Slack, OpenSearch and Elasticsearch

For the full clients, install `requests` and `slack-sdk` in a virtual environment (`python -m pip install -r requirements-services.txt`). Configure services through environment variables; the scripts do not load `.env` files. Use tokens with the permissions needed for your command.

| Script | Commands and configuration |
| --- | --- |
| `jira_query.py` | Jira projects, issue search and details, comments, releases, Confluence pages/spaces/CQL, and raw GET. Set `JIRA_URL`, `JIRA_EMAIL`, and `JIRA_API_TOKEN`. Create, comment, attach, transition, and assign commands require `--apply` to make changes. Embedded media can use `ffprobe` for dimensions. |
| `slack_query.py` | Channel and DM history, threads, search, user lookup, file downloads, and caches. Set `SLACK_USER_TOKEN` (or `SLACK_TOKEN`) with appropriate Slack scopes. Relative dates use UTC unless `SLACK_TIMEZONE` is set. |
| `opensearch_query.py` | Raw search/GET, timelines, distinct values, numeric statistics, fields, indices, event lookup, cross-index correlation, and Dashboards field refresh. Set `OPENSEARCH_URL` (or `OPENSEARCH_ENDPOINT`). `reindex` here refreshes Dashboards field metadata, not index documents; it requires `--apply` to write. `OPENSEARCH_DASHBOARDS_URL` may override the default same-origin `/_dashboards` path. |
| `elasticsearch_admin.py` | Retention/ILM, node and shard reports, policy updates, index deletion, allocation, replicas, and Kubernetes storage operations. Set `ELASTICSEARCH_URL` (or `ELASTIC_URL`). Admin changes require `--apply`. |
| `search_query.py` | Lightweight, standard-library alternative for listing indices and searching either engine, without admin commands. |

For search authentication, use the engine prefix (`OPENSEARCH_` or `ELASTICSEARCH_`) with `USERNAME` and `PASSWORD`, `API_KEY`, or `TOKEN`. TLS is verified and custom service clients do not follow redirects; use HTTPS except for loopback tests. Use `REQUESTS_CA_BUNDLE` for a private CA with the full clients. AWS SigV4 is not included.

For OpenSearch `query-k8s-event`, set `OPENSEARCH_EVENTS_INDEX`. For `query-all`, set `OPENSEARCH_CORRELATION_SCHEMA` to the path of your own JSON source map, for example:

```json
{"application": {"index": "app-logs-*", "field": "trace.id", "fields": ["@timestamp", "message"]}}
```

Then run `python3 opensearch_query.py query-all TRACE_ID`. Correlation reads each configured source by the selected ID; it does not embed the original application's source names, derived fields, or trace-link conventions.

Elasticsearch storage commands require `ELASTIC_KUBE_CONTEXT`, `ELASTIC_KUBE_NAMESPACE`, and `ELASTIC_KUBE_STATEFULSET`; shrink commands also require `ELASTIC_KUBE_STORAGE_CLASS`. Verify that the Elasticsearch URL and Kubernetes target refer to the same deployment. Set `ELASTIC_STORAGE_USD_PER_GIB_MONTH` to get cost estimates; an unset rate is treated as zero. Storage operations carry deployment assumptions, including a StatefulSet with one data PVC per pod. **Test on a disposable cluster and verify backups before applying index or PVC deletes.**

Run each script with `--help` for the full command list. Service output, downloads, local caches, and Kubernetes manifests can contain private data.

## Support

If these tools are useful to you and you’d like to support their development,
you can send ETH on Ethereum mainnet to:

`0x71A5A11a67C498FF83444c3608c2241Ad0C0f5F0`

## License

[MIT](LICENSE), except for the [Fields of Mistria tracker](fields_of_mistria/README.md#attribution-and-maintenance).
See [third-party notices](THIRD_PARTY_NOTICES.md) for the upstream notices.
