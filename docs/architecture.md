# Jarvis architecture

Jarvis is three things working together: **Jarvis.app** (Swift), which is the only part allowed to touch the Mac; **the brain** (Python), which decides what to do and enforces the rules; and **an AI model**, which only ever proposes actions.

```
You ──⌥Space / voice──▶ Jarvis.app (Swift)
                         ├─ Face: panel, timeline, voice, Settings, History
                         └─ Hands: screen, mouse, keys, Accessibility, AppleScript
                                ▲  hands.sock (Unix socket, JSON-RPC)
                         stdin/stdout pipes (JSON-RPC)
                                ▼
                        Brain (Python child process)
                         ├─ Agent: conversation and tool loop
                         ├─ Policy: risk tiers and approvals
                         ├─ Tools: shell, files, apps, browser, ui, applescript, screen, …
                         └─ Memory: SQLite, memory files, notes
                                │ HTTPS
                                ▼
                        AI provider (Anthropic, OpenAI-compatible, local)
```

## Design principles

- **A Mac app, not a CLI.** It's summoned from anywhere, sees what you're looking at, and shows every step live.
- **Face and Hands in Swift, thinking in Python.** macOS grants Accessibility, Screen Recording, Automation and Microphone access to a signed app. Swift reaches those APIs directly; Python is where the AI SDKs, MCP and fast iteration live. The brain can restart without losing permissions, and Hands exposes a fixed list of methods rather than open access.
- **The action ladder.** Use the most structured channel that can do the job: shell or files, then AppleScript, then Accessibility, then page control in the browser, and the screen with mouse and keyboard last.
- **Safety in code.** Every tool call passes one pipeline that assigns a risk tier and blocks or asks for approval. The model is told the rules too, but enforcement doesn't depend on it.
- **The model is swappable.** Tools, rules, memory and the UI belong to Jarvis; a backend is only the loop that talks to a model.
- **Everything visible and local.** Each step appears in the timeline with a method tag and is journaled. Data stays in `~/Library/Application Support/Jarvis` and the Keychain.

## How the processes talk

There are no network ports. When the app starts, `BrainProcess` launches `brain/.venv/bin/python -m jarvis.server` and connects three pipes:

- **stdin:** the app's requests (`task.run`, `task.cancel`, `providers.*`, `connectors.*`, `routines.*`, `skills.*`, `memory.*`, `sessions.*`, `settings.*`, `audit.verify`) and its answers to the brain's questions.
- **stdout:** the brain's events (`task.event` with `narration`, `step.start`, `step.end`, `answer`, `done`), status updates, and its own requests that wait for you (`ui.approve`, `ui.ask`). The brain keeps a private copy of this pipe and sends ordinary prints to the log.
- **stderr:** the brain log, saved to `logs/brain.log`.

For Mac control the brain connects to `hands.sock`, a Unix socket in the app's support folder (owner-only permissions). The app checks the connecting process: only the brain it launched is accepted, and the brain may call only the Mac-control methods (`screen.*`, `input.*`, `ax.*`, `apps.*`, `script.*`, `clipboard.*`, `context.*`). Other programs (the dev CLI, evals) are accepted only while *Developer access* is on in Settings → General, which also writes the token to `hands.token`. Each connection sends `hello` with the token first; the brain receives its token through its environment and removes it immediately, so commands it runs can't inherit it.

Both channels use JSON-RPC 2.0, one message per line: a request has an `id`, a `method` and `params`; the reply carries the same `id` with `result` or `error`; a notification has no `id`. Ids let many requests be in flight at once.

```text
brain → app  {"id":2,"method":"hello","params":{"token":"…"}}
app → brain  {"id":2,"result":{"ok":true,"methods":[…]}}
brain → app  {"id":4,"method":"script.run","params":{"language":"applescript","source":"tell application \"Finder\" to return name of startup disk"}}
app → brain  {"id":4,"result":{"status":0,"stdout":"Macintosh HD","stderr":""}}
brain → app  {"id":6,"method":"screen.capture","params":{"width":640,"format":"jpeg"}}
app → brain  {"id":6,"result":{"width":640,"height":416,"media_type":"image/jpeg","data":"/9j/…"}}
```

## Life of one request

1. **⌥Space.** The app captures context itself: an instant pass through Accessibility (front app, window title, selected text) and a background pass through AppleScript (browser URL, Finder folder and selection).
2. **`task.run`.** The panel sends your text, the context and the conversation id.
3. **The prompt.** The system prompt holds the instructions, action ladder, safety rules, the two memory files, saved skills and connected services. The user turn holds a recap of the conversation's last six commands, its progress note, the context and your words.
4. **The model loop.** The model replies with text and tool calls.
5. **`execute_one`.** Every tool call passes one pipeline: the tool's `prepare()` gives a title and a risk tier; forbidden calls are blocked, risky ones wait for an approval card, and screen-using ones wait for the screen lease.
6. **The tool runs.** Shell and files run in the brain; anything needing macOS permissions goes to Hands.
7. **Results go back to the model**, marked untrusted when they come from pages, files or apps, until it answers without a tool call or a budget stops it.
8. **Journal.** The task, each step with its method and your decisions, and the provider-reported usage are stored.

## Backends

| | Anthropic API | OpenAI-compatible |
|---|---|---|
| Providers | Anthropic | OpenAI, Gemini, Grok, Qwen, DeepSeek, Groq, OpenRouter, Ollama, LM Studio, custom |
| Loop | `agent.py` | `backends/openai_compat.py` |
| Screen tool | Anthropic's native computer-use toolset | a `computer` function with an `action` field |
| Web search | server-side web search and fetch | none (shell or browser) |
| Extras | prompt caching (1-hour cache for the fixed system prompt and tools, 5-minute for the conversation), context editing, refusal fallbacks, quick mode on Haiku | history converted to the chat format each call; Ollama gets a 32k-context model variant |

Keys are stored in the Keychain as `jarvis-<provider>-api-key`. The backend registry in `providers.py` makes adding a provider a few lines.

## Tools and how they reach the Mac

| Tool | Who writes it | Who runs it | Mechanism | Permission |
|---|---|---|---|---|
| `shell`, `files` | the model; the brain checks it | the brain | zsh, Spotlight | your user |
| `apps` | the model | Hands | NSWorkspace | — |
| `applescript`, `system` | the model writes the script; the brain checks it | Hands starts `osascript` | Apple Events to the target app | Automation |
| `ui` | the model picks an element id from the window's view (or a label) | Hands | Accessibility tree: view, read, find, press, act | Accessibility |
| `browser` | the brain writes the script; the model picks the action | Hands starts `osascript` | Apple Event `execute javascript`; Chrome runs `page.js` in the tab | Automation, Chrome's Apple Events setting |
| `computer` | the model picks coordinates or keys | Hands | ScreenCaptureKit; CGEvent | Screen Recording, Accessibility |
| connectors | the model | the brain's MCP hub | stdio, HTTP or SSE MCP servers | the service's own sign-in |
| `memory`, `skill`, `routine` | the model | the brain | local files and SQLite | — |
| `system` record/video | the model picks start, stop or read | the brain starts `screencapture -v`; Hands reads the video (AVFoundation frames + Vision text) | macOS screen recording | Screen Recording |

Scripts run inside the app so macOS attributes the Automation permission to Jarvis.app, whoever started the brain.

**Accessibility.** macOS keeps a live tree of every app's interface for VoiceOver. The `ui` tool works like page control in the browser: look, then act by id, then see what changed. `ax.view` returns what the front window offers right now as numbered lines — only what's visible in the window and its scroll areas; unnamed rows and cells named from their own text on one line; wrapper groups that repeat their child's name and any text that repeats the line above it left out; "(focused)" only on the one focused element; and a budget (about 80 lines) shared across the window: when lists would crowd out the rest, every list is shortened to its first 25, 12, 6 or 3 items with "… and N more — ui view root=<id>" so the other parts of the window stay visible. Switching to an app with `apps` returns it once the window has settled (browsers and terminals excepted), and every action — `ui` press, act and menu commands, and also mouse clicks, typing, keys, scrolling and drags through the screen tool — takes an unnumbered look before and, once the window stops changing (no change between looks and no busy indicator, up to 2.5 s), a numbered look after, and reports only what's new or gone, so the model picks ids instead of guessing labels or taking screenshots (web pages are left to the browser tool's own page reports). If the window is still changing after that, the result says it may still be loading. `ax.read` likewise waits until the text stops changing. `ax.read` returns the window's text in reading order (chats, documents, dialogs) instead of a screenshot. Name matching (`ax.find`, `ax.press_labels`) ignores case, word order and filler words, tolerates small misspellings (“Jordon” finds “Jordan Lee”; a typo can't make a word shorter, so “Send” doesn't match “Sen”), maps a matching text to the row or button holding it, and ranks real controls above windows and long message text; `press` needs a close match, and a miss returns the closest controls plus the window's view. Element ids remember their kind, name and position, so an element the app redrew is found again; if it can't be, the result is the window's current view rather than a bare error. Pressing a control that's disabled (an app still starting, a form still loading) waits up to 3 s for it to become available. Asking `find` for a kind of control ("text area", "table") lists the controls of that kind. `ax.act` performs an action such as press without moving the mouse; when an app ignores it (nothing visible changes), `ui` clicks the element's known position with the real mouse — except controls whose names send, pay or delete, which go back to the model. Electron apps build their tree only when asked, so Hands turns it on.

**Browser page control.** `page.js` runs inside the tab (in an isolated world), turns the visible page into lines such as `[12] button "Skip Ad"`, and acts by those refs. After an action it returns only what changed. When a page ignores scripted clicks and the tab is in front, Jarvis clicks the element with the real mouse. Private windows are never touched, and password, card and one-time-code fields are never typed into.

## Safety tiers

| Tier | Behaviour | Examples |
|---|---|---|
| 0 Read | runs | `ls`, reading a page |
| 1 Reversible | runs | opening an app, moving to Trash, pausing a video |
| 2 Destructive | approval (can be allowed for the conversation) | overwriting a file, editing an issue |
| 3 External | approval every time | send, post, buy, `git push`, signing in |
| 4 Forbidden | blocked | typing passwords, `sudo`, reading Keychain passwords, emptying the Trash, quitting Jarvis |

On top of the tiers:

- **Secrets:** credential and key locations need approval every time, and tool output is scanned for keys, tokens, passwords and private keys, which are replaced with `[hidden by Jarvis]` before the model sees them.
- **Untrusted content:** once a task has read a web page, file, email, search result, a routine's check output or the user's selection, network commands, programs and scripts (`policy.runs_code`), URLs that carry data and other outward actions need approval, and at the Strict level "always allow" stops applying for that task. Memory, skill, routine and `teach start` changes get `ask_each`, so "Allow rest of task" never covers them. Helpers inherit the parent's taint, and `untrusted()` neutralises its own closing tag inside the content.
- **Shell names:** a command word that is computed at run time (`$(…)`, a variable, a backtick, a wildcard) is destructive, wrapper commands (`env`, `nice`, `timeout`, `caffeinate`…) are looked through, `defaults write ai.jarvis.app` and edits of Jarvis's preferences file are forbidden, and "always allow" keys are given only to a single simple command. Replay quotes the values it fills into shell steps (`replay.shell_fill`) and re-assesses the filled command (`Replayer.vet`).
- **Confirm:** an approved `confirm` lets only the next gated `computer`, `ui` or `browser` action through.
- **Touch ID:** external-tier approvals need Touch ID or the Mac's password; developer tools can deny but never approve them.
- **Protection level:** `config.security_level` is `standard` (default) or `strict`. Tools read it through `ToolContext.strict`. Standard taints a task only on output marked `external` (browser pages, connectors, files carrying the macOS quarantine flag), skips the link heuristics, keeps "always allow" after taint (for a single simple command only), judges AppleScript by the shell commands it runs, and never asks for Touch ID. Strict enables every rule below. Approvals can return `task`, which auto-approves the remaining destructive-tier steps of that task (not in a tainted Strict task). The app queues approval cards per task and ignores Approve for 0.8 s after a card appears.
- **Sandboxed shell** (Strict, or the separate toggle): `sandbox.py` builds a Seatbelt profile for each command and runs it through `/usr/bin/sandbox-exec`. Writes to startup files, login items, Git settings, `~/.local/bin`, credential folders, browser profiles and Jarvis's data and preferences are always denied, as are connections to `hands.sock` and `bridge.sock`. Reads of keys, cookies and password stores are allowed only when the command names them or uses a credential CLI such as `git` or `gh`. In a tainted task the profile also denies IP connections, DNS (the `mDNSResponder` socket), Apple Events and app launches; the model can pass `network=true`, which makes the command an approval.
- **Journal chain:** `memory.audit()` appends every task, step and memory change to an `audit` table where each row stores the hash of the previous one; the newest hash goes to the Keychain (`jarvis-audit-anchor`) after each task, and `audit.verify` walks the chain and looks for the anchor.
- **Limits:** `routines.pause_all` stops the scheduler and cancels running routines; `daily_spend_limit_usd` is checked before every task and routine against today's provider-reported cost.

## Memory

- **Recap:** each command starts a fresh model request carrying a compact recap of the conversation's last six commands, so context doesn't grow without bound.
- **Long-term memory:** `memory/about-you.md` (2,000 characters) and `memory/your-mac.md` (2,500 characters) are read before every request. About two minutes after a conversation ends, a small model pass proposes lines to add, update or remove, never secrets and never anything taken from web pages, emails or documents. Every change is logged and editable in History → Memory.
- **Notes:** daily notes in `memory/notes/`, searchable with `memory recall`; per-conversation progress notes for long tasks.

## Model traces

`trace.py` records every model call while *Model traces* is on (Settings → General): the system prompt, tool definitions, every message, tool output and screenshot, the response, and the provider's token counts for that call. Text over a few hundred characters, tool lists and messages are stored once per command and referenced afterwards, and images are saved as files, so a trace grows with new content rather than with the number of calls. In Claude-login mode the calls are rebuilt from Claude Code's event stream; Claude Code's own instructions and built-in tool definitions aren't visible there. `trace_report.py` turns all the traces of one conversation into a single HTML timeline (History → Trace): each turn you typed, what it carried over from earlier turns (the recap), then each model call with the provider's token numbers (from cache, to cache, uncached, output) and its reply, the tool results sent back, and the answer. The fixed part sent with every call (system prompt and tool definitions) is shown once at the top. Nothing is served; the app opens the file. Sizes are characters, not tokens; token numbers come only from the provider.

## Long tasks and learning

- **Plan:** the `plan` tool keeps a checklist per conversation (`memory/work/<id>.plan.json`), shown in the panel and included in the recap, so "continue" resumes from it.
- **Helpers:** `subtask` starts up to three background helpers (`longtask.py`), each a normal task in its own `sub-…` session without the screen. Their approvals appear in the main conversation, and `wait` collects their answers and saved files. Stopping or finishing the main task stops them.
- **Interruptions:** at start-up the brain marks tasks left running as `interrupted` and posts an alert, so the conversation can be continued.
- **History:** every finished task is indexed with what was asked, what was done (sites, commands, files, apps) and the answer (`history_fts`); the `history` tool searches it and reopens a past conversation step by step.
- **Teach mode:** "watch me" starts `Watcher` in the app (`Hands/Watcher.swift`): an event tap sees each click before the app does (so the element is looked up on the page it was clicked on, not the next one), key monitors and app-switch notifications record each click with the element under the pointer (role, name, identifier, ancestor path, window, page URL in browsers, a cropped screenshot), the final value of each field typed into (read through Accessibility when focus leaves it; password fields are never read), shortcuts and Return/Tab/Escape. Raw keystrokes aren't logged, Jarvis's own windows and input are ignored, and the menu-bar icon turns red while it watches. `teach.py` turns the events into steps (menus become menu paths, the address bar becomes "go to URL", clicks into a field that is then typed into are folded away) Clipboard changes are noted (password-manager copies are skipped) and the element showing the copied text is found on the page (preferring what's on screen and closest to the last click, so background lists don't win), so copying — by selecting, by a row click and ⌘C, or by a Copy icon — becomes a **read step** ("read the value next to ‘Private IP address’") whose value flows into later steps as `{private_ip_address}` instead of becoming an input. Each element also records the text beside it (`near`, e.g. a build form's BRANCH label), focus-only clicks into fields and clicks on empty areas are dropped, and `teach save` writes a skill folder with `SKILL.md`, `replay.json` (steps with `{inputs}` and read values) and the step pictures, then deletes the raw recording (abandoned recordings are cleared after a day).
- **What the user says while watched:** unaddressed speech in the user's voice (voice ID, or no other audio playing) becomes a `say` event with its start and end time (`Watcher.note`; `teach note` adds typed notes). `build_steps` places each one before the first step after the middle of what was said, `render_steps` shows them as “you said” lines at stop, and save keeps them as `notes` on the kept steps; remarks on dropped steps go to `knowledge.also_said`. Save also takes `notes`, `tried` (other ways tried and what happened), `lessons`, and `replay=false` to keep a demo with no single repeatable path as guidance (SKILL.md only, no replay.json). The replay's hand-off shows the stage's notes and the demo's lessons and tries.
- **Replay:** `skill run` (`replay.py`) executes a recorded skill without the model: it finds each control again with `ax.locate` (role + name/identifier/text, scored, waiting up to 10 s for it to appear), presses or fills it through Accessibility, falls back to a real mouse click when an app ignores the press, and checks the screen changed. `ax.locate` can also find an element by the label beside it, anchoring on that label when the element's own text changes. Each recorded element carries the page it belongs to (the web area's own URL, read at click time), so a page change that no recorded click explains becomes a "Go to" step. Items whose labels are counters, times or dates (a build "#2903 9:17 AM") are picked by their place in the list; other changing labels fall back to it. During replay, the exact kind of control is preferred (a link with the same name only counts after a short wait), elements scrolled out of view count and are scrolled into view before acting, an element that isn't there is searched for by scrolling where it was in the demo (pages that render lazily), a replaced element is found again, and after each action replay waits for the screen to settle. In browsers a press is never repeated with the mouse (a slow form submit would otherwise be sent twice); in other apps the mouse is tried only after about 2.5 s with no visible change. Each replayed step reports its duration. `end_at` runs part of a skill so the agent can make a change the recording doesn't cover before continuing. While watching, voice stays asleep so "Jarvis, mark this" (`teach mark`) works hands-free; it records the control under the pointer as a step without pressing it — the way to include a final Rebuild/Deploy/Submit without triggering it in the demo; a skill ending in a marked step asks once before running (with always-allow per skill). Clicks on containers (table cells, rows, plain areas) replay as a real mouse click at the same offset inside the element; controls use the accessibility press. At the first step it can't do, it stops and returns what was done, what's left and the recorded picture of that step; the agent does that step with its normal tools and continues the replay with `skill run` `start_at` the next step, passing any value it read.
- **Inputs from demo values (`teach.py` `substitute`/`spots`):** a value named as an input (or a value read from the screen) becomes `{name}` only where it stands on its own: a whole field or label, or bounded by spaces or punctuation (`origin/main`, `#2903 9:17 AM`, `{vm_name}-vm` — joins with `-`, `.`, `_` are allowed but reported). Values that look like identifiers (letters with digits, or punctuation, like `dev-2`) also count as standing alone where letters meet digits (`x9dev-2` → `x9{vm_filter}`, but not `x9dev-25`). It is never swapped inside a longer word (“Domain” keeps `main`), values of one or two characters only fill a whole field or a web-address segment, existing `{inputs}` are never touched, and only places a value can flow into are searched (typed text, URLs, names/text/identifiers of controls, the text beside them, window titles, menu paths, captured form values — never roles, positions, keys). `teach save` reports where each input went, what was joined to other text and — under “Needs a decision” — anything left as recorded, phrased as “step N always clicks …” when it's the name of a clicked item; the recording is kept for a day so a save can be redone with different inputs.
- **Recording cleanup and the submitting step:** the recorder captures the form (`AX.formFields`, 0.25 s budget) on every button press as well as on “mark this”, so form checks exist even when the user really pressed the final button. If nothing was marked, the last button press whose form held an input or read value becomes the **commit** step: it gets the same before-checks as a marked step and asks before pressing (always-allow per skill). Clicks on bare page regions (large containers with no identifier — a breadcrumb bar, a panel — that didn't navigate and weren't followed by a key) are dropped from recordings.
- **Picking from lists and resuming:** an item picked by its place in a list (a build “#2931 9:44 AM”) is only ever found by place — never by the demo's own label, which is that run's data — and items count as the same kind when their first two words match in shape (so a running build “#2936 10:23 AM” still counts). Replay waits 1.5 s after typing into a field on that page and takes the item only when two looks 0.8 s apart agree, so a list still refreshing after a filter isn't used. A “Go to” step whose page check fails is opened once more before handing over (sites sometimes redirect once, e.g. a sign-in re-check). Form fields with long or multi-line values aren't checked. A run the user approved, resumed with the same inputs in the same task, doesn't ask again, and hand-offs tell the agent not to press the submitting step itself but to resume the replay so its checks run. The background learner never writes a second skill beside a recorded one or rewrites it; it adds a learned case (`learn`) instead, and never creates a skill whose name nearly matches an existing one.
- **General capture, shortcuts, testing, self-healing:** the recorder works the same in any app (event tap + Accessibility); in addition: a double-click on a file in Finder records the file's path (`file`, from the item's AXURL) and becomes an **open file** step; terminal commands are captured by an opt-in zsh hook (`terminal.py`, `teach terminal setting=on` — the user approves one line added to `~/.zshrc`; the hook only writes while `teach/.watching` exists) as **shell** steps with folder and exit code (bare `cd`, `ls`, `clear`… and commands that failed are left out; `ssh`, editors, `sudo`, REPLs are interactive and handed to the agent), replayed through the normal shell tool and required to succeed; keystrokes in terminal apps are no longer captured as typing. Near-miss clicks (a cell or row clicked just before the link inside it) are dropped. At save, click-throughs that start from a fixed address and only follow fixed links collapse into one **direct jump** to the page they reached (never across a step that depends on an input, a value read, typing or a pick by position, and never to an address carrying tokens). `skill test` replays a new skill with the demo's own values up to the first step that changes something (the submitting step, a risky button, a command that writes, Return after typing) and runs that step's before-checks without doing it, only when the user asks for a test; after saving, the agent just tells the user what was learned. During any run, a navigation click whose result is already on screen (its page check already passes, or — only when the demo shows both steps on the same page — the next step's control is already there) is skipped and marked `optional` in `replay.json`, so later runs don't wait for it; buttons are never skipped. Each skill keeps its source recording (`source/`) so `teach save edit=true` can apply corrections given in words later (drop by the skill's own step numbers via each step's `src`, new inputs, stage names, description).
- **Procedure, checkpoints, variations (`procedure.py`):** a recorded skill is a procedure, not a click script. `teach save` splits the steps into **stages** (where a new page is opened, after a value is read, before a marked step; the agent names each by what it achieves, e.g. "Find the server's address") and adds **checkpoints** that `replay.py` verifies without the model: the kind of page a navigation lands on in a browser (URL template — host and route words kept, ids/numbers/dashed names wildcarded, inputs filled in; read via `context.capture`), the window a shortcut, menu or click in any other app leads to (the title's words without counts or state like “Edited”, inputs filled in), the shape of each value read (an IP stays digits-and-dots), a typed value the field visibly rejected, and — from the form captured when "mark this" is said (`AX.formFields`) — that every field showing an input or read value shows this run's value, checked right before the marked step and, for values the form already showed rather than ones the user typed, as soon as the form opens (so opening the wrong record is caught in that stage). Recorded clicks are only shortcuts that stay in use while checkpoints pass. When a step or checkpoint fails, replay stops before going further and hands the agent that stage's goal, what was done, the values read, the later stages and the known variations; the agent reaches the goal its own way and resumes at the next stage (or the next step). `skill learn` (when, do, stage) saves how a new case was handled into `replay.json` and the skill's "Variations learned" section; the skills index lists known cases so a matching request reads the skill first. Successful runs report stages, values read, checks passed and what's showing at the end, instead of every step. Older recordings get automatic stages and checkpoints when they run.
- **Skills that learn:** the same background pass that maintains memory may create a skill from a successful procedure of four or more steps, or improve a skill that was used, with guards in code (minimum steps, only skills used in that conversation, no secrets).
- **Checked clicks:** before and after each click or Accessibility press, Hands returns a 192×120 grey thumbnail of the screen without the pointer (`screen.signature`). Areas already moving before the action (video, camera preview, animation) are masked out; clicks are judged around the click point and presses on the whole screen, and the model is told whether anything changed. A press an app ignored comes back with the element's position so the model can click it with the mouse instead.

## Voice

- **Recognition** runs on the Mac (`SpeechAnalyzer`) on echo-cancelled microphone audio, so Jarvis doesn't hear its own voice.
- **Its name** is set in Settings → Voice (default “Jarvis”) and found in the transcript by how it sounds, not by a list of spellings (`Voice/NameMatch.swift`). Words become sound keys (vowels merged, `ph`→`f`, soft `c`→`s`, …) and are compared with an edit distance where similar sounds (j/d/g, b/p, f/v, m/n, l/r) cost half, and the first sound must be close. So “Jarus”, “Darius” or “jar is” count as “Jarvis”, while “Paris” or “service” don't. The name counts at the start (after “hey”/“ok”) or at the end after a comma.
- **Voice ID** (opt-in, Settings → Voice): you read five sentences and Jarvis keeps a voiceprint. A separate process (`jarvis/voiceid.py`) receives the same 16 kHz audio with sample positions, keeps the last two minutes in memory, and answers “was this span you?” in about 15 ms. It uses the CAM++ speaker model from 3D-Speaker (Apache-2.0, ~28 MB, downloaded with a checksum check when you first set it up) on onnxruntime. The voiceprint is an averaged embedding plus a threshold set from your own recordings, saved as `Jarvis/voiceid/voiceprint.json` (readable only by you); audio is never saved or sent anywhere. Under a second of speech can confirm it's you but never rejects you; longer stretches that mix other speech are also checked in two-second windows. Checks start where the name was said when there is one, so a video talking just before you doesn't count against you.
- **Who it listens to:** echo cancellation stops Jarvis hearing itself.
  - In a conversation (panel open, follow-ups, approvals, questions): with voice ID only your voice counts, even over videos, music or people nearby, and no name is needed; without it, while other audio plays, start with the name.
  - While a task runs: “stop” works; anything else needs the name and is queued for after the task.
  - Asleep (standby while other audio plays, while watching, or with *Always listen*): the name wakes it, and with voice ID only in your voice.
  - Holding ⌥Space always counts. With voice ID, other voices can't interrupt Jarvis while it speaks.
  - While other audio plays, a command ends at the recognizer's first sentence break, so later speech doesn't run into it.
- **Two speeds:** a spoken request gets a short “On it.” about a second in, so you know it heard; the model's own one-line remarks before tool calls (“Checking your calendar.”) are spoken as progress, at most every six seconds; and the answer's first sentence is spoken as soon as it's written, the rest when the task ends. Jarvis never starts speaking while you are, and a result that's ready while you talk waits for the pause. While a task runs, what you say in your own voice (voice ID) or after its name goes to that task (`task.interject`): the brain adds it to the next tool result as “the user said this while you worked”, so the model can change course, add it, or ignore side talk; anything said after its last step comes back with `done` and runs next. “Stop” still cancels. Tasks you started by voice that finish in the background are mentioned at the next pause.
- **Ducking:** while you hold ⌥Space or right after the name wakes it, other apps' audio is turned down through the voice-processing unit, and restored once the command is captured.

## Background work

- Parallel conversations move to a tray and notify you when they finish. A 20-second screen lease means only one task drives the mouse at a time.
- Routines run in their own conversations on a schedule (daily, repeating, once). A routine is either an AI instruction or a plain shell command that runs with no AI (notify on change, every time, or on failure). AI routines can have a check command that Jarvis writes for "when something happens" requests: the check runs on the schedule for free, and the AI runs only when its output changed, seeing the previous and new output. Watchers alert only when something changed. The Mac is kept awake while a routine runs. Routines run only while Jarvis is open.

## Where things live

| Path | Contents |
|---|---|
| `jarvis.db` | tasks, steps, sessions, memory change log, journal hash chain, full-text search |
| `memory/` | the two memory files, daily notes, progress notes |
| `journal/` | one readable line per task, one file per day |
| `traces/` | full model traces: every request and response per call, screenshots, HTML reports (kept 14 days by default) |
| `config.json` | provider, model, budgets, settings (protection level, screenshot size, traces) |
| `connectors.json`, `oauth/` | connected services and sign-ins |
| `routines.json`, `skills/` | scheduled jobs and saved skills (SKILL.md format) |
| `logs/` | app and brain logs |
| Keychain | provider keys and connector tokens |

All paths are under `~/Library/Application Support/Jarvis`.
