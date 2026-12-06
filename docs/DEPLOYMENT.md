# Deployment and installation (DEPLOYMENT v1.0)

> Audience: people who install or deploy BotCabin.  
> Deep architecture and internal operations are maintainer-only and are not
> required for deployment.

## 1. Requirements

- **Current release:** Windows 10/11 x64.
- **Roadmap:** macOS and Linux clients are in development. The landing page
  detects the visitor's platform and recommends the available build.
- No administrator rights required for the normal per-user install.
- Online package: can install Python 3.12 automatically.
- Offline package: bundles Python 3.12.8; no system Python and no PATH changes.
- Desktop AI agents are optional at install time; they can be started and
  logged in later.

## 2. Install from a Windows release package

1. Download and unzip the release.
2. Double-click `install.bat`.
3. The installer:
   - copies files to `%USERPROFILE%\botcabin`;
   - verifies Python/websockets (or uses the bundled runtime);
   - redeems a package-injected pairing code if present;
   - creates desktop shortcuts;
   - registers the console/check-in autostart entry;
   - starts the console and opens Settings;
   - runs the install self-check.
4. Open `http://127.0.0.1:8877/console/#/settings`.
5. Run **Settings → Install self-check** once.

The installer does not start an executor, install plugins into third-party apps,
or create scheduled tasks.

## 3. First-run configuration

### 3.1 Choose an entry

- **Voice device:** Start voice entry → say “pair” to the device → enter the
  6-digit code in the local console.
- **No device:** use **New task** in the web console.
- **MCP:** copy the command from Settings and connect your MCP client to
  `scripts/mcp_server.py`.
- **Own backend:** paste a `ws(s)://` endpoint in Settings.

### 3.2 Prepare an executor

1. Open one of the current executor apps (WorkBuddy, Trae CN, CodeBuddy, Qoder,
   Doubao) — or another adapter you have added.
2. Sign in **inside that app** with the user's own account.
3. In BotCabin → **Agents**, refresh status; use **Plugins → Scan** to discover
   installed apps.
4. Send a small task, e.g. `Use WorkBuddy to calculate 7+5`.

### 3.3 Where data lives

| Path | Content |
|---|---|
| `%USERPROFILE%\botcabin\config.json` | pairing token / store endpoint (never publish) |
| `%USERPROFILE%\botcabin\data\` | queue, task state, logs, evidence |
| `%USERPROFILE%\botcabin\store.url` | deployer's store address (private, not in git) |
| `%USERPROFILE%\botcabin\data\store.backup` | optional backup store host (private) |

## 4. Run from source (deployers / developers)

```bash
pip install -r requirements.txt
python scripts/configure_token.py        # console + API + scheduler
python scripts/mcp_server.py             # optional MCP entry
```

Build the frontend:

```bash
cd console
npm ci
npm run build
```

## 5. Build release packages

```bash
python scripts/pack_release.py --public       # online skill package
python scripts/build_embedded.py --public     # offline package, requires build/runtime
```

- Version comes from `SKILL.md`; `pack_release.py` checks `console/package.json`.
- `--public` never embeds the deployer's real `store.url`; it ships
  `store.url.example` only. Use this mode for GitHub Release assets.
- A local build without `--public` may include the real `store.url` for a
  private deployment; do not upload that zip publicly.
- Attach both public zips and `SHA256SUMS-*.txt` to the release.

## 6. Deploy the landing page

The static site is `site/`; details are in `docs/LANDING-PAGE.md`.

### 6.1 Test deployment (no production domain)

Cloudflare Dashboard → Workers & Pages → Create → Pages → **Upload assets**.

- Project: `botcabin-staging`
- Upload: `BotCabin-Cloudflare-Staging-v1.0.0-beta.1.zip`
- Result: `https://botcabin-staging.pages.dev` (noindex staging build)

### 6.2 Production (after staging passes)

Connect GitHub `haruki3rd/botcabin`, branch `main`, build command empty,
output directory `site`. Then add a custom domain in Pages → Custom domains.

After the domain is bound:

1. replace `botcabin.pages.dev` in `site/index.html`, `site/en/index.html`,
   `sitemap.xml`, `robots.txt`, `llms.txt`;
2. update `site/config.js` with GitHub/Release URLs;
3. redeploy and submit the sitemap to Search Console/Bing.

## 7. Operations

- **Autostart:** console/check-in are registered at install; the voice relay is
  started by the user from Settings or the desktop shortcut.
- **Logs:** `data/bridge.log`, plus task/check-in ledgers under `data/`.
- **Network:** the control plane stays on this machine; no public inbound port is opened.
- **Uninstall:** double-click `uninstall.bat`; the install directory is renamed
  as a backup.
- **Upgrade:** run the new `install.bat`; `config.json` and `data/` are kept.

## 8. Common issues

| Symptom | Check |
|---|---|
| Console does not open | `127.0.0.1:8877` is in use; see `data/bridge.log` |
| Agent not found | App not running, not signed in, or integration disabled in Agents |
| Task fails with login/model/quota error | Sign in again in the app; check quota/model |
| Doubao check-in fails with 710010702 | Upstream server error; retry later, failure is honest |
| Voice entry does not connect | Pairing code expired; say “pair” again |
| SmartScreen warning | Unsigned beta build; verify SHA-256 |

## 9. Security boundaries

- Control plane binds to `127.0.0.1`; writes need local origin + custom header.
- Dangerous actions are rejected in code before dispatch.
- No account hand-off; tokens stay in `config.json` on the machine.
- Do not commit `config.json`, `store.url`, `data/`, or build outputs.
