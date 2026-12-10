# delegate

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

## Setup

Python 3.8+ only. There are no dependencies.

```bash
pip install ./delegate          # or: pipx install ./delegate
```

**1. Pick the most powerful machine.** Run `delegate bench` on each device, or connect them all and run `delegate machines` to see a ranking:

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

## Tailscale (use it from anywhere)

If your devices are on [Tailscale](https://tailscale.com), Delegate works from anywhere without opening any ports:

```bash
# on the powerful machine: listen ONLY on the tailnet (not your LAN, not the internet)
delegate serve --tailscale

# on any other device on your tailnet: finds the server by itself
delegate connect auto <token>

# list every delegate server on your tailnet
delegate discover
```

- `serve` always prints a Tailscale connect line (MagicDNS name and `100.x` IP) when Tailscale is running. `--tailscale` also limits listening to the Tailscale interface.
- `connect auto` reads `tailscale status --json`, checks every online peer and finds the server. The connection is saved under its MagicDNS name, so it keeps working if the IP changes.
- Phone: install the Tailscale app, then open `http://<machine>.<tailnet>.ts.net:7979/`.
- The `tailscale` CLI is found on `PATH` or inside `/Applications/Tailscale.app` on macOS. Set `DELEGATE_TAILSCALE=/path/to/tailscale` to override.

## How it works

- **Persistent workspaces, so you don't download the test suite every time.** Each project (named after its folder, or set with `-p`) has its own workspace on the server. Each run sends only what git would track (or a filtered walk if the folder isn't a git repo). Files you deleted locally are deleted remotely, but anything the job created (`node_modules`, `.venv`, `target/`, caches) stays, so installs happen once. Use `.delegateignore` (fnmatch patterns) to skip more files.
- **The queue** is SQLite on the server. Jobs run by priority, then oldest first. Two jobs for the same project never run at once.
- **Auth** is a bearer token stored in `~/.delegate/server/token`. Anyone with the token can run commands on the server, so keep it private. To use it away from home, use Tailscale (above) or another VPN rather than exposing the port to the internet.
- Everything lives in `~/.delegate` (override with `DELEGATE_HOME`). `DELEGATE_SERVER` and `DELEGATE_TOKEN` env vars override the client config.

## Tests

```bash
python -m unittest -v tests/test_e2e.py
```
