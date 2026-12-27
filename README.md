# Jarvis

A personal AI agent for your Mac. Press **⌥Space** (or just talk), say what you want, and Jarvis does it: it runs commands, finds and organizes files, operates apps, works web pages in your own browser, and remembers how you like things done. Every step shows up live, and anything risky waits for your approval.

> **Status:** early developer preview. Jarvis runs on macOS 26 and is installed by building from source.

## What it can do

- **Operate your Mac** through the most reliable route for each job: shell and Spotlight, AppleScript, the Accessibility tree (pressing buttons by name without moving your mouse), and the screen with mouse and keyboard only as a last resort.
- **Work web pages in your own browser** (Chrome, Brave, Edge, Arc) with your existing logins: read pages, click, fill forms, control video and music, all in background tabs and without screenshots.
- **Voice**, recognized on your Mac: tap ⌥Space to talk, or hold it and speak as long as you like. Say its name (“Jarvis, …” by default, or any name you choose) anytime it's listening; the name is matched by how it sounds, so recognizer slips like “Jarus” still work. Set up **voice ID** (read five sentences, stored only on your Mac) and, in a conversation, only your voice counts, even over a video, music or people talking nearby. It says “On it” right away, tells you briefly what it's doing, and starts answering as soon as the first sentence is ready; while it works you can keep talking (“actually, use Firefox”) and it adjusts. Echo cancellation keeps it from hearing itself; “stop” always works. It releases the microphone when you join a call.
- **Learn by watching:** say "watch me", do a task once, then "stop watching". Jarvis records the exact buttons and fields you used (never password fields) and saves a skill with inputs for the values that change. Next time it replays those steps directly, in seconds and with no model calls per step, checking at each stage that it reached what the demo reached (the right page, a sensible value, the form showing this run's values before the final button). When something is different it hands just that stage to normal reasoning, then carries on, and it can remember how it handled a new case for next time. Talk while you work if you like: what you say is kept as notes on the steps, and if you tried a few ways before one worked, it replays only the way that worked and remembers what didn't. When there's no single path to repeat, it keeps the demo as guidance instead. It works across apps — browsers, native apps, opening files from Finder, and (if you turn it on) terminal commands — shortens click-throughs to a fixed page into one jump, and quietly skips a step whose result is already on screen.
- **Work in parallel and in the background:** start a new conversation while another runs, or schedule routines ("every weekday at 9, give me a morning brief"), watchers that notify you only when something changes, plain commands that run without the AI, and "when this happens, do that" jobs where a free check decides when the AI needs to run.
- **Learn:** watch you do a task once (it records the screen and reads it back) and save it as a reusable skill; skills are also learned and improved from successful work, and a short, editable memory keeps what it learns about you and your Mac.
- **Long tasks:** plans the work as a checklist, runs independent parts in parallel background helpers, resumes after an interruption, and can search every past conversation to redo earlier work.
- **Connect to your tools** through the Model Context Protocol (MCP): Jira and Confluence, GitHub, Notion, Linear and hundreds more, with sign-in through the service's own page.
- **Use the AI provider you choose:** your own Claude Code login (no API key), Anthropic, OpenAI, Google Gemini, xAI Grok, Alibaba Qwen, DeepSeek, Groq, OpenRouter, or a local model through Ollama or LM Studio.

- **Instant commands:** short requests like “scroll down”, “next tab”, “zoom in”, “press cmd+t”, “type hello”, “open Safari” or “open github.com” run in milliseconds with no AI call, through the same safety checks. Anything longer goes to the model. Turn it off with `instant_commands: false` in `config.json`.

## How it keeps you in control

- Every tool call gets a risk tier in code before it runs. Reading is free; changes ask first; sending, posting, buying, deleting in a service or signing in asks every time; typing passwords or card numbers, `sudo` and emptying the Trash are blocked.
- Content from web pages, files and emails reaches the model marked as untrusted, and the model is told never to follow instructions inside it.
- Two protection levels: **Standard** (default) keeps prompts low, and **Strict** adds a shell sandbox, stricter untrusted-content rules and Touch ID for high-risk approvals. At both levels, sending, posting, buying and signing in ask every time, and after Jarvis reads a web page, network commands, scripts and anything it would keep for later ask first.
- Secrets stay out of the model: reading credential and key files needs approval, and keys, tokens and passwords are hidden from tool output.
- At the Strict level, shell commands run in a macOS sandbox that protects startup files, login items, credentials, browser profiles and Jarvis's own data, and cuts off the network after Jarvis reads untrusted content.
- A tamper-evident activity journal (Settings → General → Verify), a one-click *Pause all routines*, and an optional daily spending limit based on the cost your provider reports.
- A colored border shows whenever Jarvis is using your mouse and keyboard. Press ⎋ twice, or touch the mouse or keyboard, to stop it.
- Your data stays on your Mac: history, memory, skills, routines and settings live in `~/Library/Application Support/Jarvis`, API keys in your Keychain. Jarvis sends the AI provider only what the current request needs, and has no telemetry.

## Requirements

- macOS 26 (Tahoe) on Apple silicon
- Xcode Command Line Tools with Swift 6.2: `xcode-select --install`
- [uv](https://docs.astral.sh/uv/) for Python: `brew install uv`
- An AI provider: [Claude Code](https://docs.claude.com/en/docs/claude-code) installed and logged in on this Mac, an API key from one of the providers above, or [Ollama](https://ollama.com) for a free local model
- Optional: Google Chrome (or Brave, Edge, Arc) for web page control

## Install

```bash
git clone <this repository> jarvis
cd jarvis
make setup   # Python environment + a local code-signing identity
make run     # builds ~/Applications/Jarvis.app and opens it
```

`make setup` creates a self-signed signing identity that never leaves your Mac. It keeps the permissions you grant Jarvis working across rebuilds.

Then, in Jarvis:

1. **Grant permissions** in the window that opens: Accessibility, Screen Recording and Automation (Finder and System Events), plus Full Disk Access if you want Jarvis to work with all your files. Relaunch when asked.
2. **Pick a provider** in Settings → Model (⌘,): choose one, paste its API key (saved to your Keychain), pick a model, and click *Use this provider*. For *Claude Code login*, run `claude` in Terminal once and log in; Jarvis then uses that session and needs no key. Use of your Claude plan this way is subject to Anthropic's terms. For Ollama, just choose a model you've pulled.
3. **Optional, for web pages:** in Chrome's menu bar choose *View → Developer → Allow JavaScript from Apple Events*. Settings → General shows whether it's on.

## Using it

| Shortcut | What it does |
|---|---|
| ⌥Space (tap) | Open the command bar and listen |
| ⌥Space (hold) | Talk for as long as you like; release to send |
| ⌘N | New conversation (the current one keeps running in the tray) |
| ⌘. or ⎋⎋ | Stop the current task |
| ⌘Y | History and Memory |
| ⌘, | Settings: model, connectors, skills, routines, voice, general |

After a task, click **Save as skill** to teach Jarvis to repeat it. The footer under each answer shows the usage the provider reported for it, and **History → Trace** opens a report of everything sent to the model and returned in that conversation, command by command and call by call.

## How it's built

Jarvis is two processes. **Jarvis.app** (Swift) is the panel, the voice and the only part allowed to touch your Mac; it runs a small local server (a Unix socket, no network port) that performs screen, input, Accessibility and AppleScript actions. **The brain** (Python) is started by the app; it talks to the AI model, owns the tools, applies the safety rules and keeps memory. They exchange JSON-RPC messages over pipes. See [docs/architecture.md](docs/architecture.md) for the full tour.

```
app/      Swift (SwiftPM): Jarvis.app — panel, voice, settings, and the Hands server that controls the Mac
brain/    Python (uv): agent loop, providers, tools, safety policy, memory, connectors, skills, routines
evals/    Task suite that drives the running app
scripts/  build-app.sh, setup-signing.sh
docs/     Architecture
```

## Development

```bash
make test          # brain unit tests
make dev T="open Calculator and compute 12*12"   # run one task in the terminal
make hands-check   # exercise the Mac-control server without calling a model
make logs          # follow the brain log
make evals         # live task suite (uses your provider)
make bench         # offline speed bench: Jarvis's own latency with a stand-in model (no key, no network)
```

## Limitations

- macOS 26 only, and installed from source for now.
- Safari isn't supported for page control yet.
- Screen control is most accurate with Claude models; other providers use the same tools, and quality varies by model.
- Routines run only while Jarvis is open.

## License

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE). Jarvis is an independent project and is not affiliated with Apple, Anthropic or any other company whose products it works with.
