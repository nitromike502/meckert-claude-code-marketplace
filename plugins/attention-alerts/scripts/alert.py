#!/usr/bin/env -S uv run --quiet --script
# /// script
# requires-python = ">=3.10"
# dependencies = [
#     "google-cloud-texttospeech>=2.16",
# ]
# ///
"""attention-alerts hook: Windows toast + spoken announcement from WSL.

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
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(
    os.environ.get("CLAUDE_PLUGIN_DATA")
    or Path.home() / ".claude" / "plugins" / "data" / "attention-alerts"
)
CONFIG_PATH = DATA_DIR / "config.json"
CACHE_DIR = DATA_DIR / "cache"
QUEUE_DIR = DATA_DIR / "queue"
LOCK_PATH = DATA_DIR / "player.lock"
LOG_PATH = DATA_DIR / "alert.log"
MUTE_PATH = DATA_DIR / "muted"
LOG_MAX_BYTES = 512 * 1024

DEFAULT_CONFIG: dict = {
    "phrases": {
        "stop": "{project} stopped",
        "waiting": "{project} waiting for response",
    },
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
    # Spoken-name overrides, keyed by the generated name: {"meckert personal": "personal"}
    "aliases": {},
    "queue_max_age_s": 60,
    "queue_dedupe": True,
    # Also skip a phrase the player finished within this many seconds.
    "dedupe_window_s": 10,
    "ding_wav": "C:\\Windows\\Media\\Windows Ding.wav",
    # Append raw hook payloads to alert.log (for diagnosing new event types).
    "debug_payloads": False,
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
def project_name(cwd: str, aliases: dict) -> str:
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
    path = root or Path(cwd or os.getcwd())
    parts = [p for p in path.parts if p not in ("/", "")]
    name = " ".join(parts[-2:]) if parts else "Claude"
    name = name.replace("-", " ").replace("_", " ").strip()
    return aliases.get(name, name)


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
# Speech synthesis (Google Cloud TTS, cached)
# --------------------------------------------------------------------------- #
def synthesize(text: str, voice: str, speed: float) -> Path | None:
    key = hashlib.sha1(f"{voice}|{speed:.2f}|{text}".encode()).hexdigest()
    wav = CACHE_DIR / f"{key}.wav"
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
        tmp.write_bytes(response.audio_content)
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


def play(entry: dict) -> None:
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
                log(f"playing: {entry.get('text')!r}")
                play(entry)
                recent[text] = time.time()
            fcntl.flock(lock, fcntl.LOCK_UN)
        # An entry enqueued while we were releasing would otherwise be stranded.
        if not pending():
            return


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--waiting", action="store_true", help="Force a 'waiting' announcement (PreToolUse use)")
    args = parser.parse_args()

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

    project = project_name(payload.get("cwd", ""), cfg.get("aliases") or {})

    if want_toast:
        if event == "Stop":
            title, body = "Claude Code - finished", "Task complete - back to you."
        else:
            title = TOAST_TITLES.get(ntype, "Claude Code - input needed")
            body = message or "Claude Code needs your attention."
        show_toast(f"{title} ({project})", body)

    if not kind:
        return
    if (
        not option("speech_enabled", True)
        or MUTE_PATH.exists()
        or os.environ.get("CLAUDE_TTS_MUTE") == "1"
    ):
        return

    voice = option("voice", "en-US-Chirp3-HD-Leda")
    speed = min(2.0, max(0.25, option("speed", 1.35)))
    text = cfg["phrases"].get(kind, "{project}").format(project=project)

    wav = synthesize(text, voice, speed)
    enqueue({
        "t": time.time(),
        "text": text,
        "wav": str(wav) if wav else None,
        "ding": cfg.get("ding_wav") if option("stop_ding", False) else None,
        "sapi_rate": max(-10, min(10, round((speed - 1.0) * 10))),
    })
    drain(cfg)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001 - a hook must never break the session
        log(f"unhandled: {type(e).__name__}: {e}")
    sys.exit(0)
