<p align="center"><img src="https://raw.githubusercontent.com/aaryanbindage/delegate/main/icon.png" width="96" alt="Delegate"></p>

# delegate

<!-- mcp-name: io.github.aaryanbindage/delegate -->

[![build](https://github.com/aaryanbindage/delegate/actions/workflows/build.yml/badge.svg)](https://github.com/aaryanbindage/delegate/actions/workflows/build.yml)
[![Release](https://img.shields.io/github/v/release/aaryanbindage/delegate)](https://github.com/aaryanbindage/delegate/releases/latest)
[![PyPI](https://img.shields.io/pypi/v/delegate-queue)](https://pypi.org/project/delegate-queue/)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Platforms](https://img.shields.io/badge/platforms-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey)

[**Website**](https://aaryanbindage.github.io/delegate/) · [**Download**](https://github.com/aaryanbindage/delegate/releases/latest) · [Use it from Claude](#use-it-from-claude-codex-and-other-agents-mcp) · [Delegate Live](#delegate-live-remote-desktop)

Run heavy work (test suites, builds, benchmarks) on your **most powerful machine** from **any of your devices**, without switching devices or setting anything up again.

```
laptop$  delegate run -- npm test
packed 214 files (380 KB) from ~/code/app
queued job 3fa91c
[delegate] synced 214 files (0 removed) into ~/.delegate/server/projects/app
[delegate] running on desktop: npm test
 ✓ 412 tests passed
● job 3fa91c succeeded
```

Your current folder goes to the big machine, the command runs there, and the output streams back. The exit code matches the remote one, so `delegate run -- make test && git push` works.

## Desktop app (Windows, macOS, Linux)

Download from [**Releases**](https://github.com/aaryanbindage/delegate/releases/latest), or use a package manager:

```bash
brew install --cask aaryanbindage/tap/delegate     # macOS (Homebrew)
winget install aaryanbindage.Delegate              # Windows (winget)
scoop bucket add delegate https://github.com/aaryanbindage/scoop-delegate && scoop install delegate   # Windows (Scoop)
```

| | |
|---|---|
| **macOS** (Apple Silicon) | `Delegate-…-macos-arm64.dmg`: drag to Applications |
| **Windows** | `Delegate-…-windows-x64-setup.exe` (or the portable `.zip`) |
| **Linux** | `Delegate-…-linux-x86_64.AppImage` (`chmod +x` and run), or the `.tar.gz` with `install.sh` |

On first launch, the app installs Tailscale if needed and asks whether this machine is the **server** or a **device**. After that:

- **Run**: choose a project folder, type a command, and the output streams back.
- **Queue**: every job from every device, with live logs, stop, and downloading result files.
- **Machines**: benchmark ranking of all your devices, with a hint if a faster one should be the server.
- **Settings**: the token for adding devices, *keep the server running in the background and start it at login* (launchd / systemd / the Windows Run key), and installing the `delegate` command.

The app is also the CLI: `Delegate run -- npm test` works, and **Settings → Install `delegate` command** puts it on your PATH.

> The builds aren't code-signed yet. **macOS:** right-click Delegate.app → Open the first time, or run `xattr -dr com.apple.quarantine /Applications/Delegate.app`. **Windows:** SmartScreen → More info → Run anyway.

To build locally: `pip install pyinstaller pillow pywebview` (add `[qt]` on Linux), then `python packaging/build.py`. CI builds all three on every push. Tagging `v*` publishes a GitHub release (apps, `delegate.mcpb`), the PyPI package, and the MCP Registry entry.

## Install the CLI only

Run this on every device (macOS or Linux):

```bash
curl -fsSL https://raw.githubusercontent.com/aaryanbindage/delegate/main/install.sh | sh
```

It installs Delegate, then installs **Tailscale** if it's missing and signs you in. It then asks whether this machine is your **server** (the powerful one) or a **device**. Devices find the server on your tailnet by themselves; you only paste the token once.

On Windows, or for a manual install: `pipx install delegate-queue` (or `uv tool install delegate-queue`, or `pip install delegate-queue`) and then `delegate setup`. The package is called `delegate-queue` on PyPI; the command is `delegate`. You need Python 3.8+, and Delegate has no other dependencies.

## Use it from Claude, Codex and other agents (MCP)

Delegate includes an MCP server, so your coding agent can run the test suite on your most powerful machine and read the result, instead of grinding your laptop.

**Claude Code** (plugin, runs straight from the repo with your system `python3`):

```
/plugin marketplace add aaryanbindage/delegate
/plugin install delegate@delegate
```

**Codex:** `codex plugin marketplace add aaryanbindage/delegate`

**Claude Desktop:** download `delegate.mcpb` from the [latest release](https://github.com/aaryanbindage/delegate/releases/latest) and double-click it.

**Any MCP client** (Cursor, Windsurf, VS Code, ...):

```json
{ "mcpServers": { "delegate": { "command": "uvx", "args": ["--from", "delegate-queue", "delegate", "mcp"] } } }
```

The MCP server uses this device's Delegate connection (set it up with the app or `delegate setup` first). Its tools:

| Tool | What it does |
|---|---|
| `delegate_run` | Sync the folder to the server, run a command there, and return the exit code and output (or `wait: false` to return at once) |
| `delegate_wait`, `delegate_status` | Wait for a job, or check on it |
| `delegate_jobs`, `delegate_cancel` | Show the queue; dequeue or stop a job |
| `delegate_pull` | Download a finished job's result files |
| `delegate_machines` | Your machines ranked by benchmark, and which is the server |

Delegate is also listed in the [official MCP Registry](https://registry.modelcontextprotocol.io/) as `io.github.aaryanbindage/delegate`.

## Choosing the server

**1. Pick the most powerful machine.** Run `delegate bench` on each device, or connect them all and run `delegate machines` to see a ranking (the numbers below are an example):

```
  DEVICE           CPU                          CORES     RAM  1-CORE    MULTI  GPU
★ desktop          AMD Ryzen 9 7950X               32   64.0G   29811   702114  NVIDIA RTX 4090, 24564 MiB
  MacBook-Pro      Apple M5 Pro                    18   64.0G   31280   414981  Apple M5 Pro (integrated)
```

**2. On that machine:** `delegate serve` (add `--slots 2` to run jobs for different projects in parallel). It prints a `delegate connect ...` line with a token.

**3. On every other device:** paste that line once. Each device benchmarks itself and reports to the server.

## Everyday use

| | |
|---|---|
| `delegate run -- pytest -x` | ship this folder, run, stream output |
| `delegate run -d -- cargo bench` | queue it and return immediately |
| `delegate run -a 'coverage/**' -- npm run cov` | then `delegate pull <id>` to get files back |
| `delegate run --priority 5 -- ...` | jump the queue |
| `delegate run -t 600 -e CI=1 -- ...` | timeout in seconds, env vars |
| `delegate run --fresh -- ...` | wipe the server workspace first |
| `delegate run --no-upload -- ...` | rerun without re-sending files |
| `delegate ls` / `status <id>` / `logs -f <id>` / `cancel <id>` | manage the queue |

Ctrl-C while following only **detaches**. The job keeps running, so you can close your laptop.

**Phones and tablets:** open `http://<server>:7979/` and paste the token. The dashboard shows the queue, live logs and your machines, and you can queue a command against any project already synced.

## Tailscale (built in)

`delegate setup` installs Tailscale and signs you in: Homebrew on macOS (or the download page if Homebrew isn't installed), the official install script on Linux, and winget on Windows. After that:

```bash
delegate serve --tailscale    # server: listen ONLY on your tailnet (setup does this by default)
delegate connect <token>      # device: finds the server on your tailnet by itself
delegate discover             # list every delegate server on your tailnet
```

- Nothing is exposed to your LAN or the internet, and it works from anywhere your devices have internet access.
- Devices save the server's MagicDNS name, not its IP, so the connection survives IP changes.
- Phone: install the Tailscale app, then open `http://<machine>.<tailnet>.ts.net:7979/`.
- Without Tailscale (`setup --no-tailscale`, or `serve` with no flag), Delegate also works on a plain LAN.
- The `tailscale` CLI is found on `PATH` or in `/Applications/Tailscale.app`. Set `DELEGATE_TAILSCALE` to override.

## Delegate Live (remote desktop)

The **Live** tab in the app lets you see and control any of your machines: check a long build on the desktop from your laptop, click through a failing UI test, or use your big machine from the couch.

1. On the machine you want to reach, open Delegate → **Live** → turn on **Allow Delegate Live on this machine**. Tick **View only** if you only want to watch.
2. On any other device, open **Live** and click **Connect** next to that machine.

Inside the viewer, your mouse, scroll wheel and keyboard control the remote machine. The toolbar has a quality setting (Fast, Balanced or Sharp), a box for typing text onto the remote machine (handy for pasting long strings), full screen, and Disconnect. When one machine is a Mac and the other isn't, ⌘ and Ctrl are swapped, so ⌘C on a Mac viewer becomes Ctrl+C on Windows or Linux.

**Safety.** Live is off on every machine until you turn it on there. It listens only on the machine's Tailscale address, so the connection is encrypted by WireGuard and never exposed to your LAN or the internet. Connecting needs your Delegate token, which is exchanged for a one-time session ticket. While anyone is connected, the shared machine shows a red banner naming the viewer, plus a system notification, and has a **Disconnect** button.

**Permissions.** On macOS, allow Delegate under System Settings → Privacy & Security → **Screen Recording** (to be seen) and **Accessibility** (to be controlled). The Live tab has buttons that take you there. Because the app is ad-hoc signed, macOS may ask again after you update Delegate. Windows needs nothing extra. Linux needs an X11 (Xorg) session; Wayland-only desktops aren't supported yet.

**Headless machines.** If the server runs in the background without the app open, share its screen from a terminal:

```bash
delegate live               # share this screen until Ctrl-C (add --view-only to block input)
delegate live --list        # machines sharing right now
```

Live shows the main display only, runs at up to 60 fps (about 50 fps on a Retina Mac in Balanced), and sends nothing while the screen is still. Windows can't stream the lock screen or UAC prompts (Windows blocks that for every remote tool other than RDP).

## How it works

- **Persistent workspaces, so you don't download the test suite every time.** Each project (named after its folder, or set with `-p`) has its own workspace on the server. Each run sends only what git would track (or a filtered walk if the folder isn't a git repo). Files you deleted locally are deleted remotely, but anything the job created (`node_modules`, `.venv`, `target/`, caches) stays, so installs happen once. Use `.delegateignore` (fnmatch patterns) to skip more files.
- **The queue** is SQLite on the server. Jobs run by priority, then oldest first. Two jobs for the same project never run at once.
- **Auth** is a bearer token stored in `~/.delegate/server/token`. Anyone with the token can run commands on the server, so keep it private. To use it away from home, use Tailscale (above) or another VPN rather than exposing the port to the internet.
- Everything lives in `~/.delegate` (override with `DELEGATE_HOME`). `DELEGATE_SERVER` and `DELEGATE_TOKEN` env vars override the client config.

## Tests

```bash
python -m unittest -v tests/test_e2e.py tests/test_live.py tests/test_mcp.py   # Live tests need: pip install pillow
```
