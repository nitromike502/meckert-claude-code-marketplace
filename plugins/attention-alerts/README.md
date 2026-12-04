# attention-alerts

Windows toast notifications plus spoken announcements for Claude Code sessions running in WSL, so you know *which* session needs you without looking:

- **"duke frontend stopped"** when a session finishes its turn (`Stop`)
- **"aila httpdocs waiting for response"** when a session needs permission, plan approval, or input (`Notification`)

## How it works

| Piece | What it does |
|---|---|
| `hooks/hooks.json` | Runs `scripts/alert.py` on `Stop` and `Notification` (async, so the session never waits on audio) |
| `scripts/alert.py` | Filters the event, raises the toast, builds the phrase, synthesizes or loads the cached audio, queues it, and drains the queue |
| `scripts/toast.ps1` | Windows toast (BurntToast if installed, WinRT otherwise) |
| `scripts/play.ps1` | Plays the optional ding and then the speech WAV, or speaks the text with Windows SAPI |

**Project name.** The project name is the main repo root (resolved through `git rev-parse --git-common-dir`, so worktrees say the same name) plus its parent directory. `/home/duke/frontend/.claude/worktrees/x` → "duke frontend". `-` and `_` are read as spaces. Outside a git repo, the last two parts of `cwd` are used.

**Audio.** Audio comes from Google Cloud Text-to-Speech, cached as one WAV per voice, speed and phrase. Each phrase costs one API call ever. If Google fails (no credentials, network, auth), Windows SAPI speaks the phrase instead.

**Queue.** Announcements go into a spool directory and a single player process plays them oldest-first, so sessions that stop together are announced one after another, never on top of each other. Stale entries (older than 60 s by default) are dropped. A phrase that is already queued, or was played within the last 10 s, plays only once.

## Requirements

- WSL with `powershell.exe` interop and `wslpath`
- [`uv`](https://docs.astral.sh/uv/) on `PATH`. It installs `google-cloud-texttospeech` automatically on first run.
- For Google voices: `GOOGLE_APPLICATION_CREDENTIALS` exported in your shell, pointing at a service-account key with the Cloud Text-to-Speech API enabled. For example, in `~/.bashrc`:
  ```bash
  export GOOGLE_APPLICATION_CREDENTIALS="$HOME/.config/gcloud-tts/tts-service.json"
  ```
  Hooks inherit Claude Code's environment, so the variable must be set where Claude Code is launched. A WSL terminal that reads `.bashrc` works; the desktop app or an IDE may not have it. Without it, SAPI is used.

## Configuration

**Common settings** are edited through `/plugin` (plugin options):

| Option | Default | Notes |
|---|---|---|
| `speech_enabled` | `true` | Spoken announcements on or off |
| `toast_enabled` | `true` | Windows toasts on or off |
| `stop_ding` | `false` | Play the Windows Ding before each announcement |
| `voice` | `en-US-Chirp3-HD-Leda` | Any Google TTS voice name |
| `speed` | `1.35` | 0.25–2.0. Changing the voice or speed regenerates the audio automatically |

**Advanced settings** live in `~/.claude/plugins/data/<plugin-id>/config.json`, which is created with defaults on the first run and kept across plugin updates:

```json
{
  "phrases": { "stop": "{project} stopped", "waiting": "{project} waiting for response" },
  "waiting_types": ["permission_prompt", "elicitation_dialog", "agent_needs_input"],
  "toast_types": ["permission_prompt", "idle_prompt", "elicitation_dialog", "elicitation_complete", "elicitation_response", "agent_needs_input"],
  "toast_on_stop": false,
  "aliases": { "meckert personal": "personal" },
  "queue_max_age_s": 60,
  "queue_dedupe": true,
  "dedupe_window_s": 10,
  "ding_wav": "C:\\Windows\\Media\\Windows Ding.wav",
  "debug_payloads": false
}
```

`idle_prompt` (the generic "Claude is waiting for your input" a minute after a stop) is toasted but not spoken, because it would repeat "stopped".

## Muting

Any of these silences speech; toasts still follow `toast_enabled`:

- Set `speech_enabled` to `false` in `/plugin`
- `touch ~/.claude/plugins/data/<plugin-id>/muted` (remove the file to unmute)
- `CLAUDE_TTS_MUTE=1` in the environment Claude Code runs with (useful for headless or agent-team runs)

## Troubleshooting

- **Log:** `~/.claude/plugins/data/<plugin-id>/alert.log` records cache hits, synthesis, fallbacks, queue drops and playback errors.
- **Unknown event types:** set `"debug_payloads": true` to log raw hook payloads.
- **Manual test** (from the plugin directory):
  ```bash
  echo '{"hook_event_name":"Stop","cwd":"'"$PWD"'"}' | uv run --script scripts/alert.py
  ```
- **Clear the cache** by removing `cache/` in the data directory.
