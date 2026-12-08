#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "google-cloud-texttospeech>=2.16",
# ]
# ///
"""attention-alerts hook: Windows toast + spoken announcement from WSL.

Also a CLI for agents (the `speak` skill, via scripts/say):
    alert.py --say "Tests pass and the branch is pushed."
speaks "{project}. {message}" through the same voice, names and queue, and
returns immediately while playback continues in the background.

Reads a Claude Code hook payload (Stop / Notification) on stdin and:
  1. raises a Windows toast (scripts/toast.ps1), fire-and-forget;
  2. enqueues a spoken "{project} stopped" / "{project} waiting for response";
  3. drains the queue if no other process is already playing, so two
     sessions finishing together are announced one after the other.

Speech comes from Google Cloud TTS (credentials via GOOGLE_APPLICATION_CREDENTIALS),
cached as WAV per (voice, speed, text); on failure Windows SAPI speaks instead.

Never breaks the session: every failure path logs and exits 0.
"""

from __future__ import annotations

import argparse
import array
import fcntl
import hashlib
import io
import json
import os
import random
import shutil
import subprocess
import sys
import time
import wave
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent


def _data_dir() -> Path:
    """CLAUDE_PLUGIN_DATA when run as a hook. When an agent runs scripts/say from Bash,
    that variable isn't set, so derive the same directory from the install path
    (~/.claude/plugins/cache/<marketplace>/<plugin>/<version>/scripts ->
    ~/.claude/plugins/data/<plugin>-<marketplace>) to share config, cache and queue."""
    env = os.environ.get("CLAUDE_PLUGIN_DATA")
    if env:
        return Path(env)
    parts = SCRIPT_DIR.parts
    if "cache" in parts:
        i = len(parts) - 1 - parts[::-1].index("cache")
        if len(parts) > i + 3 and parts[i - 1] == "plugins":
            marketplace, plugin = parts[i + 1], parts[i + 2]
            return Path(*parts[:i]) / "data" / f"{plugin}-{marketplace}"
    return Path.home() / ".claude" / "plugins" / "data" / "attention-alerts-local-marketplace"


DATA_DIR = _data_dir()
CONFIG_PATH = DATA_DIR / "config.json"
CACHE_DIR = DATA_DIR / "cache"
QUEUE_DIR = DATA_DIR / "queue"
LOCK_PATH = DATA_DIR / "player.lock"
LOG_PATH = DATA_DIR / "alert.log"
MUTE_PATH = DATA_DIR / "muted"
BIN_DIR = DATA_DIR / "bin"
CSC = "/mnt/c/Windows/Microsoft.NET/Framework64/v4.0.30319/csc.exe"
LOG_MAX_BYTES = 512 * 1024

DEFAULT_CONFIG: dict = {
    "phrases": {
        "stop": "{project} stopped",
        "waiting": "{project} waiting for response",
        # Messages spoken by an agent through the `speak` skill.
        "say": "{project}. {message}",
    },
    # Longer --say messages are cut at the last sentence that fits.
    "say_max_chars": 1200,
    # Agent messages are one-off; their cached audio is pruned after this many hours.
    "say_cache_hours": 48,
    # Notification types that are announced as "waiting for response".
    "waiting_types": ["permission_prompt", "elicitation_dialog", "agent_needs_input"],
    # Notification types that raise a toast (matches the old notify-windows.sh).
    "toast_types": [
        "permission_prompt",
        "idle_prompt",
        "elicitation_dialog",
        "elicitation_complete",
        "elicitation_response",
        "agent_needs_input",
    ],
    "toast_on_stop": False,
    # Spoken-name overrides. Key by directory (covers everything under it, worktrees
    # included; "~" allowed) or by the generated name. Speech only; toasts keep the
    # real folder names. {"/home/aila/httpdocs": "A. La", "meckert personal": "personal"}
    "names": {},
    "queue_max_age_s": 60,
    "queue_dedupe": True,
    # Also skip a phrase the player finished within this many seconds.
    "dedupe_window_s": 10,
    "ding_wav": "C:\\Windows\\Media\\Windows Ding.wav",
    # Faint (inaudible) noise before each clip. Bluetooth earbuds sleep through
    # digital silence and drop the first ~1.5 s of real audio while waking up.
    # Set to 0 for wired speakers.
    "lead_in_ms": 750,
    # Silence appended to each clip so players don't clip the last syllable.
    "tail_ms": 300,
    # "auto" = ffplay (WSLg audio) if installed, else PowerShell MediaPlayer.
    "player": "auto",
    # Append raw hook payloads to alert.log (for diagnosing new event types).
    "debug_payloads": False,
    # Stay silent while any app holds an active microphone session (a call in Meet,
    # Teams, Slack, Zoom, ...). Toasts are unaffected.
    "mute_during_calls": True,
    # Process names (case-insensitive, without .exe) whose microphone use is NOT a
    # call, e.g. dictation tools: ["Wispr Flow"].
    "call_ignore_apps": [],
}

TOAST_TITLES = {
    "permission_prompt": "Claude Code - permission needed",
    "idle_prompt": "Claude Code - waiting for input",
    "agent_needs_input": "Claude Code - input needed",
}


# --------------------------------------------------------------------------- #
# Logging / config
# --------------------------------------------------------------------------- #
def log(msg: str) -> None:
    try:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > LOG_MAX_BYTES:
            LOG_PATH.replace(LOG_PATH.with_suffix(".log.1"))
        with LOG_PATH.open("a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{os.getpid()}] {msg}\n")
    except OSError:
        pass


def load_config() -> dict:
    """Merge config.json over the defaults; seed the file on first run."""
    cfg = json.loads(json.dumps(DEFAULT_CONFIG))
    try:
        if CONFIG_PATH.exists():
            user = json.loads(CONFIG_PATH.read_text())
            for key, value in user.items():
                if isinstance(value, dict) and isinstance(cfg.get(key), dict):
                    cfg[key].update(value)
                else:
                    cfg[key] = value
        else:
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            CONFIG_PATH.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n")
    except (OSError, ValueError) as e:
        log(f"config.json unreadable, using defaults: {e}")
    return cfg


def option(name: str, default):
    """Read a plugin userConfig value (CLAUDE_PLUGIN_OPTION_<NAME>)."""
    raw = os.environ.get(f"CLAUDE_PLUGIN_OPTION_{name.upper()}")
    if raw is None or raw == "":
        return default
    if isinstance(default, bool):
        return raw.strip().lower() in ("1", "true", "yes", "on")
    if isinstance(default, float):
        try:
            return float(raw)
        except ValueError:
            return default
    return raw


# --------------------------------------------------------------------------- #
# Project name
# --------------------------------------------------------------------------- #
def repo_root(cwd: str) -> Path:
    """Main repo root for cwd (worktree-aware), or cwd itself outside git."""
    root: Path | None = None
    if cwd and os.path.isdir(cwd):
        try:
            out = subprocess.run(
                ["git", "-C", cwd, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                capture_output=True, text=True, timeout=5,
            )
            if out.returncode == 0 and out.stdout.strip():
                # Common dir is <main-repo>/.git, even from inside a worktree.
                root = Path(out.stdout.strip()).parent
        except (OSError, subprocess.SubprocessError):
            pass
    return root or Path(cwd or os.getcwd())


def generated_name(root: Path) -> str:
    """Parent + repo directory, e.g. /home/duke/frontend -> "duke frontend"."""
    parts = [p for p in root.parts if p not in ("/", "")]
    name = " ".join(parts[-2:]) if parts else "Claude"
    return name.replace("-", " ").replace("_", " ").strip()


def spoken_name(cwd: str, root: Path, generated: str, names: dict) -> str:
    """Apply the `names` map: longest matching directory key wins, then a generated-name key."""
    best, best_len = None, -1
    for key, value in names.items():
        if not key.startswith(("/", "~")):
            continue
        base = os.path.normpath(os.path.expanduser(key))
        for path in (str(root), os.path.normpath(cwd) if cwd else ""):
            if path == base or path.startswith(base + os.sep):
                if len(base) > best_len:
                    best, best_len = value, len(base)
    if best is not None:
        return best
    return names.get(generated, generated)


# --------------------------------------------------------------------------- #
# Windows interop
# --------------------------------------------------------------------------- #
def powershell() -> str | None:
    ps = shutil.which("powershell.exe") or "/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"
    return ps if os.path.exists(ps) else None


def win_path(path: Path) -> str | None:
    try:
        out = subprocess.run(["wslpath", "-w", str(path)], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def show_toast(title: str, body: str) -> None:
    ps, script = powershell(), win_path(SCRIPT_DIR / "toast.ps1")
    if not ps or not script:
        return
    if len(body) > 140:
        body = body[:140] + "…"
    try:
        subprocess.Popen(
            [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script, "-Title", title, "-Body", body],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError as e:
        log(f"toast failed: {e}")


# --------------------------------------------------------------------------- #
# Call detection (active microphone sessions)
# --------------------------------------------------------------------------- #
def micusers_exe() -> Path | None:
    """Compile scripts/micusers.cs once per source version with the .NET Framework
    csc.exe that ships with Windows; the exe lives in the data dir."""
    src = SCRIPT_DIR / "micusers.cs"
    try:
        digest = hashlib.sha1(src.read_bytes()).hexdigest()[:12]
    except OSError:
        return None
    exe = BIN_DIR / f"micusers-{digest}.exe"
    if exe.exists():
        return exe
    if not os.path.exists(CSC):
        log("csc.exe not found; call detection disabled")
        return None
    src_win, out_win = win_path(src), win_path(exe.with_suffix(f".{os.getpid()}.tmp.exe"))
    if not src_win or not out_win:
        return None
    try:
        BIN_DIR.mkdir(parents=True, exist_ok=True)
        tmp = exe.with_suffix(f".{os.getpid()}.tmp.exe")
        out = subprocess.run(
            [CSC, "/nologo", "/optimize", "/target:exe", f"/out:{out_win}", src_win],
            capture_output=True, text=True, timeout=60,
        )
        if out.returncode != 0 or not tmp.exists():
            log(f"micusers build failed: {out.stdout.strip()[:300]}")
            tmp.unlink(missing_ok=True)
            return None
        tmp.chmod(0o755)
        tmp.replace(exe)
        for old in BIN_DIR.glob("micusers-*.exe"):
            if old != exe:
                old.unlink(missing_ok=True)
        log(f"built {exe.name}")
        return exe
    except (OSError, subprocess.SubprocessError) as e:
        log(f"micusers build failed: {e}")
        return None


def mic_users() -> list[str] | None:
    """Names of processes holding an active microphone session, or None if unknown."""
    exe = micusers_exe()
    if not exe:
        return None
    try:
        out = subprocess.run([str(exe)], capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        log(f"micusers failed: {e}")
        return None
    if out.stderr.strip():
        log(f"micusers: {out.stderr.strip()[:300]}")
    names = []
    for line in out.stdout.splitlines():
        _, _, name = line.strip().partition("\t")
        if name:
            names.append(name)
    return names


def on_call(cfg: dict) -> str | None:
    """The app that has the microphone open (so the user is on a call), else None.
    Fails open: if detection doesn't work, speech goes ahead."""
    if not cfg.get("mute_during_calls", True):
        return None
    users = mic_users()
    if not users:
        return None
    ignore = {str(a).lower().removesuffix(".exe") for a in cfg.get("call_ignore_apps") or []}
    for name in users:
        if name.lower() not in ignore:
            return name
    return None


# --------------------------------------------------------------------------- #
# Speech synthesis (Google Cloud TTS, cached)
# --------------------------------------------------------------------------- #
def pad(wav_bytes: bytes, lead_in_ms: int, tail_ms: int) -> bytes:
    """Prefix faint noise (wakes Bluetooth output) and append silence (no clipped ending)."""
    if lead_in_ms <= 0 and tail_ms <= 0:
        return wav_bytes
    try:
        with wave.open(io.BytesIO(wav_bytes)) as r:
            params, frames = r.getparams(), r.readframes(r.getnframes())
        if params.sampwidth != 2:
            return wav_bytes
        rng = random.Random(0)
        lead = array.array("h", (rng.randint(-40, 40) for _ in range(
            int(params.framerate * max(lead_in_ms, 0) / 1000) * params.nchannels))).tobytes()
        silence = b"\0" * (int(params.framerate * max(tail_ms, 0) / 1000) * params.sampwidth * params.nchannels)
        out = io.BytesIO()
        with wave.open(out, "wb") as w:
            w.setparams(params)
            w.writeframes(lead + frames + silence)
        return out.getvalue()
    except (wave.Error, EOFError):
        return wav_bytes


def synthesize(text: str, voice: str, speed: float, lead_in_ms: int = 750, tail_ms: int = 300,
               prefix: str = "") -> Path | None:
    # A closing period makes the voice finish the last word ("stopped", not "stop").
    if text and text[-1] not in ".!?":
        text += "."
    key = hashlib.sha1(f"{voice}|{speed:.2f}|{lead_in_ms}|{tail_ms}|{text}".encode()).hexdigest()
    wav = CACHE_DIR / f"{prefix}{key}.wav"
    if wav.exists() and wav.stat().st_size > 0:
        log(f"cache hit: {text!r}")
        return wav

    creds = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS", "")
    if not creds or not os.path.isfile(creds):
        log("GOOGLE_APPLICATION_CREDENTIALS not set or missing; using SAPI fallback")
        return None
    try:
        from google.cloud import texttospeech  # imported only on a cache miss

        client = texttospeech.TextToSpeechClient()
        lang = "-".join(voice.split("-")[:2]) if voice.count("-") >= 2 else "en-US"
        response = client.synthesize_speech(
            input=texttospeech.SynthesisInput(text=text),
            voice=texttospeech.VoiceSelectionParams(language_code=lang, name=voice),
            audio_config=texttospeech.AudioConfig(
                audio_encoding=texttospeech.AudioEncoding.LINEAR16,
                speaking_rate=speed,
            ),
            timeout=15,
        )
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = wav.with_suffix(f".{os.getpid()}.tmp")
        tmp.write_bytes(pad(response.audio_content, lead_in_ms, tail_ms))
        tmp.replace(wav)
        log(f"synthesized: {text!r} ({voice} @ {speed})")
        return wav
    except Exception as e:  # noqa: BLE001 - any API/auth/network failure -> fallback
        log(f"Google TTS failed, using SAPI fallback: {type(e).__name__}: {e}")
        return None


# --------------------------------------------------------------------------- #
# Queue
# --------------------------------------------------------------------------- #
def enqueue(entry: dict) -> None:
    QUEUE_DIR.mkdir(parents=True, exist_ok=True)
    name = f"{time.time_ns():020d}-{os.getpid()}"
    tmp = QUEUE_DIR / f"{name}.tmp"
    tmp.write_text(json.dumps(entry))
    tmp.replace(QUEUE_DIR / f"{name}.json")


def pending() -> list[Path]:
    try:
        return sorted(QUEUE_DIR.glob("*.json"))
    except OSError:
        return []


def ffplay(path: str) -> bool:
    exe = shutil.which("ffplay")
    if not exe:
        return False
    try:
        out = subprocess.run(
            [exe, "-nodisp", "-autoexit", "-loglevel", "error", path],
            stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=30,
        )
        if out.returncode != 0:
            log(f"ffplay exit {out.returncode}: {out.stderr.strip()[:300]}")
        return out.returncode == 0
    except (OSError, subprocess.SubprocessError) as e:
        log(f"ffplay failed: {e}")
        return False


def linux_path(win: str) -> str | None:
    try:
        out = subprocess.run(["wslpath", "-u", win], capture_output=True, text=True, timeout=5)
        return out.stdout.strip() or None
    except (OSError, subprocess.SubprocessError):
        return None


def padded_ding(win: str, lead_in_ms: int) -> str | None:
    """Cached copy of the ding with the same wake-up lead-in as speech clips."""
    src = linux_path(win)
    if not src or not os.path.exists(src):
        return None
    dst = CACHE_DIR / f"ding-{hashlib.sha1(f'{src}|{lead_in_ms}'.encode()).hexdigest()[:12]}.wav"
    if not dst.exists():
        try:
            CACHE_DIR.mkdir(parents=True, exist_ok=True)
            dst.write_bytes(pad(Path(src).read_bytes(), lead_in_ms, 0))
        except OSError:
            return src
    return str(dst)


def play(entry: dict, player: str = "auto") -> None:
    wav = entry.get("wav")
    if player in ("auto", "ffplay") and wav and os.path.exists(wav) and shutil.which("ffplay"):
        ding = padded_ding(entry["ding"], int(entry.get("lead_in_ms", 0))) if entry.get("ding") else None
        if ding:
            ffplay(ding)
        if ffplay(wav):
            return
        log("ffplay failed; falling back to PowerShell")
        entry = {**entry, "ding": None}
    play_powershell(entry)


def play_powershell(entry: dict) -> None:
    ps, script = powershell(), win_path(SCRIPT_DIR / "play.ps1")
    if not ps or not script:
        log("powershell.exe or play.ps1 unavailable; skipping playback")
        return
    cmd = [ps, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", script]
    if entry.get("ding"):
        cmd += ["-Ding", entry["ding"]]
    wav = entry.get("wav")
    wav_win = win_path(Path(wav)) if wav and os.path.exists(wav) else None
    if wav_win:
        cmd += ["-Wav", wav_win]
    else:
        cmd += ["-Text", entry["text"], "-Rate", str(entry.get("sapi_rate", 0))]
    try:
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if out.returncode != 0:
            log(f"play.ps1 exit {out.returncode}: {out.stderr.strip()[:300]}")
    except (OSError, subprocess.SubprocessError) as e:
        log(f"playback failed: {e}")


def drain(cfg: dict) -> None:
    """Play queued entries oldest-first. Only one process drains at a time."""
    max_age = float(cfg.get("queue_max_age_s", 60))
    dedupe = bool(cfg.get("queue_dedupe", True))
    window = float(cfg.get("dedupe_window_s", 10))
    recent: dict[str, float] = {}  # text -> time its playback finished
    LOCK_PATH.parent.mkdir(parents=True, exist_ok=True)
    while True:
        with LOCK_PATH.open("w") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return  # Another process is the player; it will play our entry.
            while True:
                queue = pending()
                if not queue:
                    break
                head = queue[0]
                try:
                    entry = json.loads(head.read_text())
                except (OSError, ValueError):
                    head.unlink(missing_ok=True)
                    continue
                head.unlink(missing_ok=True)
                age = time.time() - float(entry.get("t", 0))
                if age > max_age:
                    log(f"dropped stale ({age:.0f}s): {entry.get('text')!r}")
                    continue
                text = entry.get("text")
                if dedupe and time.time() - recent.get(text, -1e9) < window:
                    log(f"deduped (just played): {text!r}")
                    continue
                if dedupe:
                    for other in queue[1:]:
                        try:
                            if json.loads(other.read_text()).get("text") == entry.get("text"):
                                other.unlink(missing_ok=True)
                                log(f"deduped: {entry.get('text')!r}")
                        except (OSError, ValueError):
                            pass
                app = on_call(cfg)
                if app:
                    log(f"skipped, on a call ({app}): {text!r}")
                    continue
                log(f"playing: {entry.get('text')!r}")
                play(entry, str(cfg.get("player", "auto")))
                recent[text] = time.time()
            fcntl.flock(lock, fcntl.LOCK_UN)
        # An entry enqueued while we were releasing would otherwise be stranded.
        if not pending():
            return


# --------------------------------------------------------------------------- #
# Agent speech (--say)
# --------------------------------------------------------------------------- #
def speech_muted() -> bool:
    return (
        not option("speech_enabled", True)
        or MUTE_PATH.exists()
        or os.environ.get("CLAUDE_TTS_MUTE") == "1"
    )


def clip_message(message: str, limit: int) -> str:
    message = " ".join(message.split())
    if len(message) <= limit:
        return message
    cut = message[:limit]
    end = max(cut.rfind(". "), cut.rfind("! "), cut.rfind("? "))
    return cut[: end + 1] if end > limit // 3 else cut.rsplit(" ", 1)[0] + "."


def prune_say_cache(hours: float) -> None:
    cutoff = time.time() - hours * 3600
    try:
        for f in CACHE_DIR.glob("say-*.wav"):
            if f.stat().st_mtime < cutoff:
                f.unlink(missing_ok=True)
    except OSError:
        pass


def detach_and_drain(cfg: dict) -> None:
    """Return to the caller now; keep draining the queue in a background child."""
    sys.stdout.flush()
    try:
        if os.fork() > 0:
            return
    except OSError:
        drain(cfg)
        return
    os.setsid()
    devnull = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(devnull, fd)
    try:
        drain(cfg)
    except Exception as e:  # noqa: BLE001
        log(f"background drain failed: {type(e).__name__}: {e}")
    os._exit(0)


def say(message: str, cwd: str, cfg: dict) -> None:
    message = clip_message(message, int(cfg.get("say_max_chars", 1200)))
    if not message:
        print("Nothing to say.")
        return
    if speech_muted():
        print("Speech is muted; nothing was spoken.")
        return
    app = on_call(cfg)
    if app:
        log(f"say skipped, on a call ({app}): {message!r}")
        print("The user is on a call; nothing was spoken.")
        return
    root = repo_root(cwd)
    project = generated_name(root)
    names = {**(cfg.get("aliases") or {}), **(cfg.get("names") or {})}
    spoken = spoken_name(cwd, root, project, names)
    text = cfg["phrases"].get("say", "{project}. {message}").format(project=spoken, message=message)

    voice = option("voice", "en-US-Chirp3-HD-Leda")
    speed = min(2.0, max(0.25, option("speed", 1.35)))
    lead_in = int(cfg.get("lead_in_ms", 750))
    wav = synthesize(text, voice, speed, lead_in, int(cfg.get("tail_ms", 300)), prefix="say-")
    prune_say_cache(float(cfg.get("say_cache_hours", 48)))
    enqueue({
        "t": time.time(),
        "text": text,
        "wav": str(wav) if wav else None,
        "ding": None,
        "sapi_rate": max(-10, min(10, round((speed - 1.0) * 10))),
        "lead_in_ms": lead_in,
    })
    log(f"say queued: {text!r}")
    print(f"Queued for speech: {text}" + ("" if wav else " (Windows fallback voice)"))
    detach_and_drain(cfg)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--waiting", action="store_true", help="Force a 'waiting' announcement (PreToolUse use)")
    parser.add_argument("--say", action="store_true", help="Speak MESSAGE (agent use); returns immediately")
    parser.add_argument("message", nargs="*", help="Text to speak with --say")
    parser.add_argument("--cwd", default=None, help="Project directory for --say (default: current directory)")
    args = parser.parse_args()

    if args.say:
        say(" ".join(args.message), args.cwd or os.getcwd(), load_config())
        return

    raw = sys.stdin.read() if not sys.stdin.isatty() else "{}"
    try:
        payload = json.loads(raw or "{}")
    except ValueError:
        payload = {}

    cfg = load_config()
    if cfg.get("debug_payloads"):
        log(f"payload: {raw.strip()[:2000]}")

    event = payload.get("hook_event_name", "")
    ntype = payload.get("notification_type", "")
    message = payload.get("message", "")

    if args.waiting:
        kind = "waiting"
    elif event == "Stop":
        kind = "stop"
    elif event == "Notification" and ntype in cfg["waiting_types"]:
        kind = "waiting"
    else:
        kind = None

    want_toast = option("toast_enabled", True) and (
        (event == "Notification" and ntype in cfg["toast_types"])
        or (event == "Stop" and cfg.get("toast_on_stop"))
    )
    if not kind and not want_toast:
        return

    cwd = payload.get("cwd", "")
    root = repo_root(cwd)
    project = generated_name(root)

    if want_toast:
        if event == "Stop":
            title, body = "Claude Code - finished", "Task complete - back to you."
        else:
            title = TOAST_TITLES.get(ntype, "Claude Code - input needed")
            body = message or "Claude Code needs your attention."
        show_toast(f"{title} ({project})", body)

    if not kind or speech_muted():
        return
    app = on_call(cfg)
    if app:
        log(f"skipped, on a call ({app}): {kind}")
        return

    voice = option("voice", "en-US-Chirp3-HD-Leda")
    speed = min(2.0, max(0.25, option("speed", 1.35)))
    names = {**(cfg.get("aliases") or {}), **(cfg.get("names") or {})}  # "aliases" = old key
    spoken = spoken_name(cwd, root, project, names)
    text = cfg["phrases"].get(kind, "{project}").format(project=spoken)

    wav = synthesize(text, voice, speed, int(cfg.get("lead_in_ms", 750)), int(cfg.get("tail_ms", 300)))
    enqueue({
        "t": time.time(),
        "text": text,
        "wav": str(wav) if wav else None,
        "ding": cfg.get("ding_wav") if option("stop_ding", False) else None,
        "sapi_rate": max(-10, min(10, round((speed - 1.0) * 10))),
        "lead_in_ms": int(cfg.get("lead_in_ms", 750)),
    })
    drain(cfg)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - a hook must never break the session
        log(f"unhandled: {type(e).__name__}: {e}")
    sys.exit(0)
