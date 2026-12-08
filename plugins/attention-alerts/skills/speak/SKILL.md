---
name: speak
description: Speak a short message aloud to the user through Windows text-to-speech. Use ONLY when the user explicitly asks to be told something out loud, with phrases like "tell me when done", "tell me when you're finished", "tell me a summary", "read me the summary", "let me know out loud", "say it out loud", "announce when finished", or a sticky version like "from now on, tell me when you're done". Do not use it otherwise, even at the end of long tasks.
---

# Speak

Speaks a message aloud on the user's Windows machine (from WSL) through the attention-alerts plugin. It uses the same voice, spoken project names, and playback queue as the plugin's "{project} stopped" announcements, so it never talks over another session.

## When to speak

Speak **only** when the user asked for it. Two modes:

| The user says | Scope |
|---|---|
| "tell me when done", "tell me a summary", "read me the summary", "let me know out loud", … | **This request only.** Speak once, when that task is finished. |
| "from now on, tell me when you're done", "always tell me a summary", "keep telling me out loud", … | **Sticky for the rest of the session.** Speak at the end of every task until the user says to stop ("stop talking", "no more announcements"). |

Never speak without one of these triggers. Never speak from a subagent or background agent: only the main agent the user is talking to speaks.

## What to say

- **"Tell me when done"**: say that the task is done and the outcome in one sentence, e.g. "Done. All 42 tests pass and the branch is pushed." If it failed or is blocked, say so: "Stopped. The build fails on a missing environment variable."
- **"Tell me a summary"**: 1–2 short sentences by default, covering the outcome and anything the user must act on.
- **Longer only on request**: if the user asks for more ("read me the full summary", "give me the details out loud"), up to a short paragraph of about 4–6 sentences.

Write for the ear:

- Plain sentences. No markdown, bullet characters, emojis, code, file paths, URLs, commit hashes, or long numbers.
- Say things the way a person would: "the auth middleware", not `app/Http/Middleware/Authenticate.php`; "about three hundred lines", not "312 lines".
- Spell out symbols: "and", "percent", "version two point one".
- Do not start with the project name. The script adds it ("Duke API. Done. …").

## How to speak

Run the script with the message as **one double-quoted argument**, as the **last step of the task**, just before the final reply:

```bash
${CLAUDE_PLUGIN_ROOT}/scripts/say "Done. All 42 tests pass and the branch is pushed."
```

- Write the script path unquoted, exactly as shown, so the user's permission rule matches it.
- It queues the message and returns immediately; playback continues in the background. Don't wait or sleep for it.
- Keep the message free of double quotes, backticks, and dollar signs. Apostrophes are fine.
- Run it from the session's working directory (the default), so the right project name is spoken.
- The output `Queued for speech: …` means success. `Speech is muted` means the user has muted it, and `The user is on a call` means they're in a meeting: in both cases don't retry, just continue.
- Then write the normal final reply in the chat as usual. The spoken message is in addition to it, not a replacement.

The plugin's own "{project} stopped" announcement still plays after the message when the turn ends; that's expected.
