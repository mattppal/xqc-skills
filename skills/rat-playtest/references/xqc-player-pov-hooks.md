# xQc Player-POV QA Hooks & Adversarial Testing Lessons (Dec 8-12, 2026)

Every quote below is verified from xQc's December 8-12, 2026 Roblox live coding streams (transcribed from Twitch archive VODs via local `faster-whisper small.en`, with YouTube auto-captions explicitly labeled where Twitch muted copyrighted background music). Each moment illustrates why static code reading fails and why `rat-playtest` tests from a hostile user's POV.

## 1. Ground-Level Player POV vs. "Far Up in the Sky"

- **Sources:**
  - [Twitch VOD `2954257006` at `05:32:55`](https://www.twitch.tv/videos/2954257006?t=5h32m55s) (Dec 9, 2026)
  - [Twitch VOD `2953199074` at `05:45:38`](https://www.twitch.tv/videos/2953199074?t=5h45m38s) (Dec 8, 2026)
- **Quotes:**
  > `[05:32:55]` "I shouldn't analyze the game from far up in the sky, but it still looks good from the top sky."
  >
  > `[05:45:38]` "Think of a player, I'm walking around, I have a gun... not some bullshit where the roof is directly above my head, I'm hitting my head. I want it to feel like a playable space. You can do better Claude, lock it in."
- **Testing Lesson:** Reviewing diffs or architecture diagrams from "top sky" hides geometry collisions, broken layouts, and unusable flows. A rat harness must enter through the exact public boundary a real user hits (`principle-test-behavior-not-implementation`).

## 2. Inspecting Every Angle ("Cardboard" / "Chocolate Bar" Titans)

- **Source:** [Twitch VOD `2956082200` at `05:36:13`](https://www.twitch.tv/videos/2956082200?t=5h36m13s) (Dec 11, 2026)
- **Quote:**
  > "It seems like the Titans are like cardboard, like they look cool from the front and you go to the side it's a big-ass fucking slab like he's wearing a chocolate bar. He's not a dynamic 3D being."
- **Testing Lesson:** Happy-path tests only look at the front of the facade. Seeded fuzzing walks around to the side: unexpected states, odd payloads, boundary inputs, and sequences the author never tried.

## 3. Specific Failure Diagnostics (The Play-Doh Cave Critique)

- **Source:** [YouTube `lPRVpqEhjsA`](https://www.youtube.com/watch?v=lPRVpqEhjsA) (YouTube auto-captions covering DMCA-muted Day 2 gaps in Twitch VOD `2954257006`)
- **Quote:**
  > "A cave isn't a hole in a mountain that looks like you pierced a crayon through some Play-Doh. I want it to go underground... No more like stupid big tube tunnel."
- **Testing Lesson:** Vague verdicts ("feels broken") cannot be automated. A rat harness must assert concrete invariants and print the exact failure reason to `stderr` so `rat_runner.py` can classify (`crash`, `nonzero_exit`, `timeout`) and deduplicate failure signatures cleanly.

## 4. Rejecting Fake "Fixed" Claims (Game Boy Pocket / Notification Boop)

- **Source:** [Twitch VOD `2956082200` at `06:12:11`](https://www.twitch.tv/videos/2956082200?t=6h12m11s) and [`06:15:05`](https://www.twitch.tv/videos/2956082200?t=6h15m5s) (Dec 11, 2026; clip: [`volume slider crashout`](https://www.twitch.tv/xqc/clip/ObliqueSpookyWaspImGlitch-iRVu1eCadjpxv98Y))
- **Quotes:**
  > `[06:12:11]` "When I was young, okay? We had something called a Game Boy Pocket... it used triple-A batteries, okay? But there was a volume slider on this piece of shit. A device from the 1900s, okay, had a volume slider! How come this trillion dollar company 30 years later can't add a goddamn slider for the notifications?"
  >
  > `[06:15:05]` "I received a notification which I asked you to mute, right? You said they were muted, right? And I told you, if you want to push one, do the boop. I heard the notification AND the boop later on, how does that make sense? That actually doesn't make any sense at all."
- **Testing Lesson:** Never accept an agent's word that a crash is fixed (`principle-prove-it-works`). `rat_runner.py replay` reruns every saved seed across multiple attempts (`--attempts 2` by default) and fails on both `FAIL` and `FLAKY` outcomes until 100% pass cleanly.

## 5. Isolated Parallel Test Instances

- **Source:** [Twitch VOD `2954257006` at `06:48:31`](https://www.twitch.tv/videos/2954257006?t=6h48m31s) (Dec 9, 2026)
- **Quote:**
  > "I have multiple instances because the AI is currently outsourcing the other guys, and they're all doing their own tests pretty much in their own instance of the game because otherwise they have to wait till one guy finishes before going to the next one."
- **Testing Lesson:** `rat_runner.py fuzz` runs seeds concurrently up to `--concurrency` while passing each process its own `RAT_SEED` so harnesses can isolate temp dirs, ports, or state per seed without saturating the host or corrupting shared files.
