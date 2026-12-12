# The xQc Volume Slider Crashout & Lauren Tan's Rosetta Stone

Every quote below is verified from xQc's December 11, 2026 Twitch archive (`VOD 2956082200`, transcribed locally via `faster-whisper small.en` with exact VOD-clock timestamps) and Lauren Tan's (`@poteto`) December 12, 2026 X post replying to `@xQc`.

## 1. The Live Verification Failure (Dec 11, 2026)

During Day 4 of building his Roblox game live with Claude Code and Codex voice mode, xQc tried to get his agent to mute or lower loud notification sounds. The agent repeatedly claimed the fix was complete while audio kept firing live on stream.

### "I can see what you're doing in real time"
- **Source:** [Twitch VOD `2956082200` @ `06:07:35`](https://www.twitch.tv/videos/2956082200?t=6h7m35s)
- **Quote:**
  > "By the way, I don't know if you know this or if your owner has told you about this: I can see what you're doing in real time. You're yapping about some bullshit to Claude and it's making me angry because I can still hear the notifications. You're still yapping, you're not fixing the notification."
- **Lesson:** Narration and tool chatter are not verification. When observable behavior has not changed, the fix has not happened.

### "You can't fix my volume" & Ten Unverified Retries
- **Source:** [Twitch VOD `2956082200` @ `06:08:40`](https://www.twitch.tv/videos/2956082200?t=6h8m40s) and [`06:10:26`](https://www.twitch.tv/videos/2956082200?t=6h10m26s)
- **Quotes:**
  > `[06:08:40]` "They said AI was the future and you could build a new civilization in a few clicks, in a few lines of code. You can't fix my volume. This can't be real."
  > `[06:10:26]` "How could that be true if I asked you ten times and it's still not lowered?"
- **Lesson:** Repeating edits without a failing behavioral check produces confident false positives. A test that never fails on the broken state cannot prove the fixed state.

### The Game Boy Pocket Rule
- **Source:** [Twitch VOD `2956082200` @ `06:12:11`](https://www.twitch.tv/videos/2956082200?t=6h12m11s) ([clip: volume slider crashout](https://www.twitch.tv/xqc/clip/ObliqueSpookyWaspImGlitch-iRVu1eCadjpxv98Y))
- **Quote:**
  > "When I was young, okay? We had something called a Game Boy Pocket... it used triple-A batteries, okay? But there was a volume slider on this piece of shit. A device from the 1900s, okay, had a volume slider! How come this trillion dollar company 30 years later can't add a goddamn slider for the notifications? Explain in a few words how does that seem possible."
- **Lesson:** A physical slider gives instant, unmistakable physical feedback: slide it to zero and the speaker goes silent. Software verification needs the same direct observability against the real output path, not an indirect proxy.

### "I heard the notification AND the boop"
- **Source:** [Twitch VOD `2956082200` @ `06:15:05`](https://www.twitch.tv/videos/2956082200?t=6h15m5s)
- **Quote:**
  > "I received a notification which I asked you to mute, right? You said they were muted, right? And I told you, if you want to push one, do the boop. I heard the notification AND the boop later on, how does that make sense? That actually doesn't make any sense at all."
- **Lesson:** Adding a new code path (the boop) without verifying the old behavior actually stopped (the notification) leaves broken behavior alive alongside the new feature. Negative assertions (`expect_stdout_not_contains`, `not_contains` on artifacts) are as critical as positive assertions.

## 2. Lauren Tan's Dec 12 Rosetta Stone Line

The next day, December 12, 2026, Lauren Tan (`@poteto`) published her viral `"rageprompt like a super overlord"` guide directly for `@xQc`:

- **Primary post:** [x.com/poteto/status/2131783153215766591](https://x.com/poteto/status/2131783153215766591)
- **Direct reply to `@xQc`:** [x.com/poteto/status/2131783551976636550](https://x.com/poteto/status/2131783551976636550)
- **Verbatim line:**
  > "stop telling me 'it works.' i buy tokens for you to know what the problem is. boot the game, verify it empirically..."

This single sentence bridges xQc's live stream frustration directly into `pstack`'s core verification rule (`principle-prove-it-works` and `/create-verification-skill`): the agent's job is to run the real system, inspect real outputs, and surface failures itself before claiming success.

## 3. How Each Stream Failure Maps to `scripts/verify_receipt.py`

| Stream Failure | Engineering Failure Mode | Mechanical Gate in `scripts/verify_receipt.py` |
| :--- | :--- | :--- |
| "You said they were muted" while audio still played | Agent self-report or proxy ("it compiles") substituted for runtime check | Rejects compile/lint-only proxies (`proxy_only_rejected` on `run`, `proxy_only` on `check`). |
| "I heard the notification AND the boop" | Positive check only, no assertion that unwanted behavior stopped | Supports `expect_stdout_not_contains`, `expect_stderr_not_contains`, and artifact `not_contains` / `json_equals`. |
| "Wrong version of the game" (VOD `2956082200` @ `05:57:57`) | Stale verification from an earlier commit or dirty edit | Binds `receipt.json` to exact git `HEAD` SHA and `worktree_fingerprint`; `check` exits `1` on `stale_sha`, `dirty_receipt`, `dirty_worktree`, or `dirty_mismatch`. |
| Output changed or disappeared after verification | Missing or overwritten artifact after a passing run | Records SHA-256 and byte size for every declared artifact; `check` exits `1` on `missing_artifact` or `artifact_modified`. |
| "Asked you ten times" with vague excuses | Silent fallbacks or ignored config errors hiding broken checks | Fails loudly with exit code `2` on invalid config, no-op commands, bad regexes, or missing files. |
