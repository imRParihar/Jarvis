# Security

Jarvis has broad access to the Mac it runs on: it can read the screen, control the mouse and keyboard, operate apps, run shell commands and act in your browser. Please treat security issues seriously and report them privately.

## Reporting a vulnerability

Open a private security advisory on this repository (Security → Report a vulnerability) rather than a public issue. Include what you found, how to reproduce it, and what an attacker could achieve. You'll get a reply within a week.

Examples of what counts:

- A way for a web page, email, document or other content to make Jarvis act without the user's approval (prompt injection that bypasses the risk tiers).
- A way to make Jarvis type a password, card number or one-time code, or read a private browser window.
- A shell command that escapes the sandbox: writing a startup file or login item, reading a key file it didn't name, or reaching the network after Jarvis read untrusted content.
- A way to change the activity journal without *Verify* noticing.
- Another process on the Mac controlling Jarvis's Hands server without the token.
- Secrets (API keys, connector tokens) ending up anywhere other than the Keychain or the owner-only OAuth folder.

## How Jarvis protects you

Settings → General → **Protection level** chooses how cautious Jarvis is:

- **Standard** (default) keeps prompts low, like other personal agents. Only web pages, connected services and downloaded files count as untrusted content; shell commands run without the sandbox; sending, posting, buying, signing in and other outward actions ask every time with a click. "Allow rest of task" approves the remaining routine changes of a long task at once.
- **Strict** turns on everything below: the shell sandbox, treating everything Jarvis reads as untrusted, checking links that could carry data, scripts that escape the sandbox asking first, and Touch ID for high-risk approvals.

These stay on at both levels: the locked control channel, the secret shield (hidden keys and tokens, approval to read credential files, no typing of passwords or card numbers), the forbidden list (`sudo`, emptying the Trash, Keychain passwords), the journal, the kill switch and the spending limit.

- **Risk tiers in code.** Every tool call is assessed before it runs. Changes ask first, outward actions (send, post, buy, sign in, push) ask every time, and a short list of actions is always blocked.
- **Untrusted content.** Text from web pages, files, emails and apps reaches the model marked as untrusted, and the model is instructed never to follow instructions inside it. This reduces prompt-injection risk; it doesn't remove it, which is why the risk tiers don't depend on the model.
- **A locked control channel.** The app accepts Mac-control requests only from the brain process it launched itself (checked by process id), and the brain can reach only the Mac-control methods. Other programs can connect only when you turn on *Developer access* in Settings → General; it's off by default, and the access token file exists only while it's on. Nothing listens on a network port.
- **Secret shield.** Reading SSH and cloud credentials, `.env` and key files, browser cookie and password stores, or Jarvis's own sign-ins needs your approval every time, and reading stored passwords from the Keychain is blocked. Anything that looks like a key, token, password or private key is hidden from tool output before the model sees it.
- **Injection-aware approvals.** Once a task has read content Jarvis doesn't trust (a web page, file, email, search result or your selected text), anything that could send data off the Mac — network commands, addresses carrying data, outward actions — needs your approval, and "always allow" no longer applies for that task.
- **Sandboxed shell.** Every shell command runs inside a macOS sandbox. It can't change shell startup files, login items, credential folders, browser profiles or Jarvis's own data, and it can't reach Jarvis's control sockets. Reading keys, cookies and password stores works only when the command names them, which also triggers an approval. After a task reads untrusted content, its commands also lose the network (unless you approve one that needs it) and can't open apps or send Apple Events, so a hidden script can't send your data out or hand work to an app outside the sandbox. You can turn the sandbox off in Settings → General.
- **Scripts that escape the sandbox ask first.** AppleScript that runs shell commands (`do shell script`), types into a terminal (`do script`, `write text`) or runs JavaScript in a web page needs your approval.
- **Touch ID for high-risk actions.** Sending, posting, buying, signing in and similar approvals need Touch ID or your Mac's password, so a spoken "yes" or another program can't approve them.
- **Tamper-evident journal.** Every task, step, approval decision and memory change is added to a hash chain, and the latest link is saved in the Keychain after each task. *Verify* in Settings → General recomputes the chain and reports whether anything was edited, removed or rewritten. This detects changes made outside Jarvis; a program running as you that also replaces the Keychain entry could still rewrite history, so treat the journal as evidence, not a guarantee.
- **Kill switch and spending limit.** *Pause all routines* (menu bar or Settings → Routines) stops scheduled work and cancels routines that are running. A daily spending limit pauses new tasks and routines once the cost your providers report for today reaches it.
- **Local data.** History, memory and settings stay under `~/Library/Application Support/Jarvis`; keys live in the Keychain. Speech is recognized on the Mac. The optional voice ID keeps only a voiceprint (a list of numbers, not audio) in `voiceid/voiceprint.json`, readable only by you; *Remove* in Settings → Voice deletes it. Model traces (on by default, kept 14 days) store what the model saw, including page text and screenshots, after secrets were hidden; turn them off or delete them in Settings → General.
- **You stay in control.** A colored border shows whenever Jarvis uses the mouse and keyboard; ⎋⎋ or touching the mouse or keyboard stops it.

## Recommendations for users

- Review approval cards before approving, especially for sending messages, purchases and deletions.
- Only connect MCP servers you trust: a local server runs its code on your Mac, and a remote one sees what you ask it.
- Keep routines away from screen control unless you need it, since they run while you're not watching.
- Set a daily spending limit, and with an Anthropic or OpenAI key also set one in the provider's console; those providers don't report cost per request, so Jarvis's limit can't count them.

## Known limits

- The sandbox covers shell commands. AppleScript, Accessibility and screen control run in the app with its permissions and are governed by the risk tiers instead.
- Mouse and keyboard actions aren't treated as outward after untrusted content; the colored border and ⎋⎋ are the safeguard there.
- Connected MCP servers are trusted to behave as their publisher intends. Jarvis rates their tools by the hints they declare and asks before anything that changes data, but it doesn't sandbox a server's own code.
