# BotCabin

<p align="center">
  <img src="assets/mark-128.png" width="132" alt="BotCabin">
</p>

<p align="center"><strong>Your local AI plugboard. One crew, one cabin.</strong><br>
Turn the desktop AI apps you already use into one coordinated team.</p>

<p align="center">
  <a href="README.zh-CN.md">中文说明</a> ·
  <a href="https://botcabin.si/">Website</a> ·
  <a href="docs/PLUGBOARD.md">How it works</a> ·
  <a href="docs/DEPLOYMENT.md">Deployment</a> ·
  <a href="docs/DEVELOPMENT.md">Development</a> ·
  <a href="LICENSE">MIT</a>
</p>

> **Status: v1.0.0-beta.1 (public test build).** Not a stable release yet.
> BotCabin is an unofficial community project.

## What BotCabin is

BotCabin（机器人舱）is a **local-first AI plugboard for Windows**. It connects
the AI apps already installed and signed in on your computer — WorkBuddy,
Trae CN, CodeBuddy, Qoder, Doubao and others — into one team that you can
direct from voice, a web console, MCP, or a schedule.

It is not another chat app, not a hosted SaaS, and not a hardware product.
Your task content, files and accounts stay on your machine: BotCabin does not
log in for you or upload chat content to its servers.

Windows 10/11 x64 is available first; macOS and Linux are in development.

## Why a plugboard

- **Entries are plural.** A voice device is optional. A web page, an MCP client,
  a schedule, or a webhook can start a task.
- **Executors are plural.** BotCabin does not assume one vendor. Desktop AI
  apps, CLIs, OpenAI-compatible endpoints and plugins can sit on the same board.
- **One task chain.** Every entry passes the same safety gate, router, queue and
  local record. No entry talks to an executor around the gate.
- **Local-first.** Task text, results, files and account sessions stay on your
  computer. BotCabin only sends aggregate usage and error summaries.

## Entry points

| Entry | Status |
|---|---|
| Voice device (optional; ESP32 is one hardware option) | Available |
| Local web console | Available |
| MCP client (Claude Desktop, IDEs, other agents) | Available |
| Schedules and recurring tasks | Available |
| Webhook, mobile, hotkey | Planned |

No voice hardware is required. The web console and MCP are full entries on
their own.

## Executors

WorkBuddy, Trae CN, CodeBuddy, Qoder, Doubao Desktop, Doubao CLI, Douyin CLI,
OpenAI-compatible endpoints, and plugins.

The exact list available on a machine is shown in the local console after
installation. BotCabin does not bundle or redistribute third-party apps; you
install and sign in to them yourself.

## How a task moves

1. An entry sends a request and its source is recorded.
2. The safety gate accepts, rejects, or asks for confirmation.
3. The router picks an available executor; busy executors queue.
4. The executor receives the task; the result is collected.
5. The result returns to the task center and the original entry.

The core stays small: safety, routing, queueing, state and local evidence are
shared, so adding an entry or executor does not require a rewrite.

## Quick start (Windows)

1. Download the Windows installer from
   **[botcabin.si/#download](https://botcabin.si/#download)**.
   The installer is about 3 KB.
2. Run it. It checks for Python:
   - Python present → downloads the ~0.5 MB online package;
   - no Python → points you to the offline package with a bundled runtime.
   SHA256 is verified before install; no administrator rights are required.
3. Open the local console.
4. Choose an entry:
   - voice device: start the voice entry and pair with the 6-digit code;
   - no device: use the console, an MCP client, or a schedule.
5. Sign in to the desktop AI app you want to use, then send a first task such
   as `Use WorkBuddy to calculate 7+5`.

The offline package is on
**[GitHub Releases](https://github.com/haruki3rd/botcabin/releases)**.

## Build from source

```bash
pip install -r requirements.txt
python scripts/configure_token.py     # local console + scheduler
python scripts/mcp_server.py          # optional MCP entry

python scripts/pack_release.py --public   # online package
python scripts/build_embedded.py --public # offline package with runtime
```

Deployment, packaging, Cloudflare Pages and troubleshooting:
**[docs/DEPLOYMENT.md](docs/DEPLOYMENT.md)**.

The landing page is static in [`site/`](site/) (Chinese `/`, English `/en/`).

## Security and privacy

- BotCabin runs locally by default; tasks, results, files and account sessions
  stay on your computer.
- Dangerous operations are rejected or require confirmation before dispatch.
- Pairing tokens, task queues and logs stay local.
- Telemetry contains version, counts and aggregate usage — never task text.
- BotCabin uses the accounts you already signed in to; it does not take over
  accounts, store third-party passwords, or inject plugins into third-party
  apps.

## Known limitations

- **Doubao check-in** depends on the vendor server; upstream `710010702` is
  reported honestly as a failure.
- **Trae / Qoder** may be unavailable when account quota or model access changes.
- **Unsigned beta build:** Windows SmartScreen may warn; verify SHA-256 first.
- **Store address is private to the deployer:** the public repo ships only
  `store.url.example`; self-hosted pairing needs your own store endpoint.
- **Only Windows is available today.** macOS and Linux are on the roadmap.

## Documentation

- [The plugboard model](docs/PLUGBOARD.md)
- [Deployment and installation](docs/DEPLOYMENT.md)
- [Development and testing](docs/DEVELOPMENT.md)
- [Brand guide](docs/BRAND-GUIDE.md)
- [Landing page / Cloudflare](docs/LANDING-PAGE.md)
- [Async GitHub / Cloudflare auth](docs/ASYNC-AUTH.md)
- [Public scope and license](docs/PUBLIC-SCOPE.md)
- [Release notes](docs/RELEASE-NOTES-v1.0.0-beta.1.md)

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md), [GOVERNANCE.md](GOVERNANCE.md), and
[CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md). Security reports: [SECURITY.md](SECURITY.md).

## License

MIT. Third-party notices: [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md).
BotCabin is not affiliated with the vendors named above; their trademarks belong
to their owners.
