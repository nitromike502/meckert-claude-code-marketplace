# attention-alerts

Windows toast notifications plus spoken announcements for Claude Code sessions running in WSL, so you know *which* session needs you without looking at the screen.

- **"duke frontend stopped"** when a session finishes its turn
- **"A. La waiting for response"** when a session needs a permission, a plan approval, or an answer to a question
- **Silence while you're on a call**: no speech while Meet, Teams, Slack, Zoom or any other app has your microphone open

## Contents

- [What gets announced](#what-gets-announced)
- [Spoken names](#spoken-names)
- [Agent speech: the `speak` skill](#agent-speech-the-speak-skill)
- [Settings](#settings)
- [Muting](#muting)
- [Call detection](#call-detection)
- [Requirements](#requirements)
- [How it works](#how-it-works)
- [Files and locations](#files-and-locations)
- [Troubleshooting](#troubleshooting)

## What gets announced

| Claude Code event | Spoken | Toast |
|---|---|---|
| `Stop`: the session finished its turn | "{project} stopped" | No (set `toast_on_stop` to enable) |
| `Notification` / `permission_prompt`: a tool permission, a plan approval, or an `AskUserQuestion` question | "{project} waiting for response" | Yes |
| `Notification` / `elicitation_dialog`: an MCP server asks for input | "{project} waiting for response" | Yes |
| `Notification` / `agent_needs_input`: a background agent needs input | "{project} waiting for response" | Yes |
| `Notification` / `idle_prompt`: the generic "Claude is waiting for your input", about a minute after a stop | Not spoken (it would repeat "stopped") | Yes |
| Anything else (`auth_success`, `agent_completed`, …) | No | No |

Both columns can be changed: see `waiting_types`, `toast_types` and `toast_on_stop` under [Settings](#settings).

## Spoken names

By default `{project}` is built from the session's directory. The plugin finds the main repo root, then takes the repo directory and its parent:

| Session directory | Spoken as |
|---|---|
| `/home/duke/frontend` | "duke frontend" |
| `/home/duke/frontend/apps/web` (a subdirectory) | "duke frontend" |
| `/home/duke/frontend/.claude/worktrees/x` (a git worktree) | "duke frontend" |
| `/home/duke/dev-machine` | "duke dev machine" (`-` and `_` are read as spaces) |
| `/tmp/scratch/notes` (not a git repo) | "scratch notes" (the last two parts of the path) |

### Renaming projects with `names`

Some names don't read well aloud: "aila httpdocs" comes out as "A I L A H T T P docs". Add a `names` map to `config.json` (see [Files and locations](#files-and-locations)) to say something else:

```json
{
  "names": {
    "/home/aila/httpdocs": "A. La",
    "/home/duke/httpdocs": "Duke API",
    "~/personal": "personal"
  }
}
```

That gives "A. La stopped" and "Duke API waiting for response".

How keys are matched:

- **A directory key** (starts with `/` or `~`) applies to that directory and everything under it, including subdirectories and git worktrees of that repo. When several keys match, the longest (most specific) one wins, so `/home/duke` can set a fallback and `/home/duke/httpdocs` can override it.
- **A name key** (anything else) matches the generated name exactly, e.g. `"duke dev machine": "dev box"`. Directory keys are checked first.
- **No match:** directories not in the map keep their generated name.

Tips:

- **Spell names the way they should sound.** The value is spoken, not displayed, so phonetic spellings and punctuation work: `"A. La"` says the letter A, a short pause, then "la". If a word comes out wrong, try splitting it, adding a period for a pause, spacing out letters (`"A P I"`), or a phonetic spelling.
- **Toasts are unchanged.** Names change speech only. Toast titles keep the real folder names ("aila httpdocs") so they stay accurate on screen.
- **Changes apply on the next announcement.** `config.json` is read on every event. The first time a new phrase is spoken it's synthesized once (one Google API call), then cached.
- **The older `aliases` key still works.** It's an earlier name for the same map, keyed by generated name; `names` wins if both list the same key.

## Agent speech: the `speak` skill

The plugin also includes a `speak` skill, which lets the agent talk back when you ask it to, for example "tell me when done" or "tell me a summary". It stays silent otherwise.

### Triggers

| You say | What happens |
|---|---|
| "tell me when done", "tell me when you're finished", "let me know out loud", "announce when finished" | When this task ends, the agent says it's done and the outcome in one sentence |
| "tell me a summary", "read me the summary" | When this task ends, the agent speaks a 1–2 sentence summary |
| "read me the full summary", "give me the details out loud" | A longer spoken summary, up to a short paragraph |
| "from now on, tell me when you're done", "always tell me a summary" | Sticky: the agent speaks at the end of every task for the rest of the session, until you say "stop talking" or similar |

Spoken messages start with the project's spoken name ("Duke API. Done. All tests pass."). They use the same voice, speed and `names` map as the announcements, go through the same queue (so they never overlap other sessions), and respect every mute setting. The usual "{project} stopped" still follows when the turn ends.

The agent writes for the ear: no code, file paths, or symbols. The full detail stays in the chat reply as usual.

### The `say` command

The skill runs `scripts/say`, which you can also use yourself:

```bash
~/.claude/plugins/cache/local-marketplace/attention-alerts/<version>/scripts/say "Deploy finished."
```

- It speaks "{project}. {message}", where the project comes from the current directory. Use `--cwd <dir>` to choose another.
- It returns as soon as the audio is ready (synthesis takes about 1–2 s) and plays in the background.
- Messages longer than `say_max_chars` are cut at the last full sentence that fits.
- Their audio is cached as `cache/say-*.wav` and pruned after `say_cache_hours`.

### Permission rule

So that the agent can speak without a permission prompt (which would itself trigger "waiting for response"), allow the script in `~/.claude/settings.json`:

```json
{
  "permissions": {
    "allow": [
      "Bash(/home/<you>/.claude/plugins/cache/local-marketplace/attention-alerts/*/scripts/say *)"
    ]
  }
}
```

The `*` in the version position keeps the rule working across plugin updates.

## Settings

### Plugin options (`/plugin`)

The common settings are plugin options. Change them through `/plugin`, select attention-alerts, then configure.

| Option | Default | What it does |
|---|---|---|
| `speech_enabled` | `true` | Speak announcements |
| `toast_enabled` | `true` | Show Windows toasts |
| `stop_ding` | `false` | Play the Windows Ding before each spoken announcement |
| `voice` | `en-US-Chirp3-HD-Leda` | Google Cloud TTS voice. Other Chirp 3 HD voices include `Kore`, `Aoede`, `Sulafat` (female) and `Charon`, `Puck`, `Fenrir` (male): swap the last part of the name |
| `speed` | `1.35` | Speaking rate, 0.25–2.0 (1.0 is normal) |

Changing the voice or speed regenerates the audio automatically: the cache is keyed by voice, speed and text.

### Advanced settings (`config.json`)

Everything else lives in `config.json` in the plugin's data directory (see [Files and locations](#files-and-locations)). The file is created with these defaults on the first announcement. You only need to keep the keys you change; missing keys fall back to the defaults.

```json
{
  "phrases": { "stop": "{project} stopped", "waiting": "{project} waiting for response", "say": "{project}. {message}" },
  "say_max_chars": 1200,
  "say_cache_hours": 48,
  "names": {},
  "waiting_types": ["permission_prompt", "elicitation_dialog", "agent_needs_input"],
  "toast_types": ["permission_prompt", "idle_prompt", "elicitation_dialog", "elicitation_complete", "elicitation_response", "agent_needs_input"],
  "toast_on_stop": false,
  "queue_max_age_s": 60,
  "queue_dedupe": true,
  "dedupe_window_s": 10,
  "ding_wav": "C:\\Windows\\Media\\Windows Ding.wav",
  "lead_in_ms": 750,
  "tail_ms": 300,
  "player": "auto",
  "debug_payloads": false,
  "mute_during_calls": true,
  "call_ignore_apps": []
}
```

| Key | What it does |
|---|---|
| `phrases` | The spoken templates: `stop`, `waiting`, and `say` (agent messages, `{project}. {message}`). `{project}` is replaced by the spoken name. A closing period is added automatically so the voice finishes the last word |
| `say_max_chars` | Maximum length of an agent message (default 1200). Longer ones are cut at the last full sentence |
| `say_cache_hours` | Hours to keep cached agent-message audio (default 48) |
| `names` | Spoken-name overrides; see [Spoken names](#spoken-names) |
| `waiting_types` | Notification types spoken as "waiting for response" |
| `toast_types` | Notification types that raise a toast |
| `toast_on_stop` | Also toast on `Stop` ("Claude Code - finished") |
| `queue_max_age_s` | Drop announcements that waited longer than this in the queue, rather than announcing something old |
| `queue_dedupe` | Play a phrase once if it is queued twice, or queued again within `dedupe_window_s` of playing |
| `dedupe_window_s` | Seconds after playing during which the same phrase is skipped |
| `ding_wav` | Windows path of the sound used by `stop_ding` |
| `lead_in_ms` | Faint, inaudible noise before each clip and the ding. Bluetooth earbuds sleep through silence and drop about the first second of real audio while waking, which can swallow a short phrase entirely. Use `0` for wired speakers |
| `tail_ms` | Silence after each clip so the final syllable isn't cut off |
| `player` | `auto` uses `ffplay` (WSL audio) when installed, otherwise PowerShell `MediaPlayer`. `powershell` forces PowerShell |
| `debug_payloads` | Log every raw hook payload to `alert.log`, useful for finding new notification types |
| `mute_during_calls` | Stay silent while any app has the microphone open; see [Call detection](#call-detection) |
| `call_ignore_apps` | Process names (without `.exe`, any case) whose microphone use isn't a call, e.g. `["Wispr Flow"]` for a dictation tool |

Changing `phrases`, `lead_in_ms` or `tail_ms` also regenerates the cached audio.

## Muting

Any of these silences speech. Toasts still follow `toast_enabled`.

| Method | Scope |
|---|---|
| Set `speech_enabled` to `false` in `/plugin` | Everywhere, until switched back |
| `touch <data-dir>/muted` (delete the file to unmute) | Everywhere, instantly; handy for meetings |
| `CLAUDE_TTS_MUTE=1` in the environment Claude Code starts with | Only those sessions, e.g. headless or agent-team runs |
| Being on a call | Automatic while any app has the microphone open; see [Call detection](#call-detection) |

## Call detection

Speech is skipped while you're on a call. Toasts still appear.

**How it's detected.** Windows Core Audio is asked which processes hold an *active capture session* on any input device. Any app with the microphone open counts, so Google Meet and Teams in a browser, the Slack desktop app (huddles), Zoom and others are all covered without per-app rules. Verified with Teams in Chrome: the session stays active while you're muted and is released within seconds of hanging up. The check takes about 0.1 s and runs twice: before an announcement is queued, and again just before it plays, so a phrase queued a moment before a call starts is dropped too. Skipped phrases are not replayed after the call; `alert.log` records each one as `skipped, on a call (<app>)`.

**Why not the registry?** The usual approach reads `CapabilityAccessManager\ConsentStore\microphone` (`LastUsedTimeStop = 0` means "in use"). Recent Windows 11 builds store that history in a protected database instead (the keys show `PersistedInDatabase = 1`), so the registry values stop updating. The Core Audio query reads live state directly.

**The helper.** `scripts/micusers.cs` is a small C# program. On first use it's compiled with the .NET Framework `csc.exe` that ships with Windows, into `bin/` in the data directory, and rebuilt automatically when the source changes. You can run it yourself to see what's holding the microphone:

```bash
~/.claude/plugins/data/attention-alerts-local-marketplace/bin/micusers-*.exe
```

**False positives.** Anything else that keeps the microphone open also silences speech: dictation tools, voice-activated assistants, a browser tab that's still recording. Add the process name to `call_ignore_apps`. A browser counts as one process, so a non-call tab using the microphone in Chrome can't be told apart from a Meet tab.

**Failure.** If the helper can't be built or run, detection is skipped and speech goes ahead as before (logged in `alert.log`). Set `mute_during_calls` to `false` to turn detection off.

## Requirements

- **WSL with Windows interop:** `powershell.exe` and `wslpath`, for toasts and the backup player.
- **[`uv`](https://docs.astral.sh/uv/) on `PATH`.** The hook runs `alert.py` with `uv run --script`, which installs `google-cloud-texttospeech` automatically on first use.
- **Recommended: `ffplay`** (`sudo apt install ffmpeg`). It plays through WSLg audio, which is faster and more reliable than PowerShell (no ~1 s startup per clip).
- **For Google voices: `GOOGLE_APPLICATION_CREDENTIALS`.** It must point at a service-account key with the Cloud Text-to-Speech API enabled, for example in `~/.bashrc`:
  ```bash
  export GOOGLE_APPLICATION_CREDENTIALS="$HOME/.config/gcloud-tts/tts-service.json"
  ```
  Hooks inherit Claude Code's environment, so the variable must be set where Claude Code is launched. A WSL terminal that reads `.bashrc` works; the desktop app or an IDE may not have it. Sessions started before the variable was set or changed keep the old value until restarted. Without working credentials, Windows' built-in voice (SAPI) speaks instead.

Cost: Chirp 3 HD is billed per character, and each distinct phrase is synthesized only once, so ongoing cost is effectively zero.

## How it works

1. **Hook.** `hooks/hooks.json` runs `scripts/alert.py` on `Stop` and `Notification`. The hooks are `async`, so the session never waits on audio.
2. **Filter.** The event and notification type decide whether to speak, toast, both, or neither (see [What gets announced](#what-gets-announced)).
3. **Toast.** `scripts/toast.ps1` is launched without waiting (BurntToast if installed, the WinRT toast API otherwise).
4. **Name.** The repo root comes from `git rev-parse --git-common-dir` (worktree-aware); the generated name and the `names` map then produce the spoken name.
5. **Audio.** The phrase is looked up in the cache. On a miss it's synthesized by Google Cloud TTS as WAV, padded with the lead-in and tail, and cached. If Google fails, the entry carries text only and is spoken by Windows SAPI.
6. **Queue.** The entry is written atomically to `queue/`. The process then tries a non-blocking lock on `player.lock`:
   - If another process holds the lock, this one exits; the holder will play its entry.
   - If it gets the lock, it plays entries oldest-first until the queue is empty, then checks once more after releasing the lock so nothing is stranded.

   Announcements therefore never overlap, even when several sessions stop at the same moment.
7. **Play.** Playback uses `ffplay`, or `scripts/play.ps1` (Windows `MediaPlayer`, or SAPI for text-only entries).

Every failure path logs to `alert.log` and exits 0, so a broken alert can never interrupt a Claude Code session.

## Files and locations

**Plugin files** (replaced on every plugin update; don't edit them for configuration):

| File | Purpose |
|---|---|
| `.claude-plugin/plugin.json` | Manifest and the `/plugin` options |
| `hooks/hooks.json` | `Stop` and `Notification` hooks |
| `scripts/alert.py` | Everything described in [How it works](#how-it-works) |
| `scripts/toast.ps1` | Windows toast |
| `scripts/play.ps1` | Backup player and SAPI fallback |
| `scripts/say` | Speak a message (used by the `speak` skill) |
| `scripts/micusers.cs` | Lists processes with the microphone open (call detection) |
| `skills/speak/SKILL.md` | When and how the agent speaks |

**Data directory**, kept across plugin updates: `~/.claude/plugins/data/<plugin-id>/`. To find it, run `ls -d ~/.claude/plugins/data/*attention*`.

| Path | Purpose |
|---|---|
| `config.json` | Advanced settings, including `names` |
| `bin/` | The compiled call-detection helper. Safe to delete; it's rebuilt on demand |
| `cache/` | Synthesized WAVs, one per voice, speed, padding and phrase. Safe to delete; they're rebuilt on demand |
| `queue/` | Pending announcements (normally empty) |
| `player.lock` | Ensures a single player at a time |
| `alert.log` | Activity and errors (rotated at 512 KB) |
| `muted` | Present = speech muted |

## Troubleshooting

| Symptom | Check |
|---|---|
| Nothing is spoken | `alert.log` in the data directory. No entries at all means the hook isn't running: is the plugin enabled? Is `uv` on `PATH`? |
| The Windows voice speaks instead of the Google voice | `alert.log` shows `GOOGLE_APPLICATION_CREDENTIALS not set` or `Google TTS failed`. Check the variable in the environment Claude Code started from, then restart the session |
| The start of a phrase is cut off, or a short phrase disappears (Bluetooth) | Raise `lead_in_ms`, e.g. to 1000–1500 |
| The last word is clipped | Raise `tail_ms` |
| Wrong project name | Add an entry to `names` |
| Silent when not on a call | `alert.log` shows `skipped, on a call (<app>)`. Run the helper (see [Call detection](#call-detection)) to see what holds the microphone, then add it to `call_ignore_apps` |
| Speaks during a call | Run the helper during the call. If the call app isn't listed, it doesn't keep the microphone open (e.g. a listen-only webinar). Use the `muted` file for those |
| The agent doesn't speak when asked | Ask with one of the trigger phrases. If you get a permission prompt instead, add the [permission rule](#permission-rule) |
| A notification type isn't announced | Set `debug_payloads: true`, trigger it, find its `notification_type` in `alert.log`, and add it to `waiting_types` |

**Manual test**, from the plugin directory:

```bash
echo '{"hook_event_name":"Stop","cwd":"/home/duke/frontend"}' | uv run --script scripts/alert.py
```

To test against a throwaway data directory, prefix the command with `CLAUDE_PLUGIN_DATA=/tmp/aa-test`.
