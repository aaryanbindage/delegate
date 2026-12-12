---
name: delegate
description: Run slow or resource-hungry commands (test suites, builds, benchmarks, training runs) on the user's most powerful machine through Delegate instead of this device. Use when the user says to run something "on my desktop / big machine / server", when a command would be slow here, or when they ask about their Delegate queue or machines.
---

# Delegate: run heavy work on the user's strongest machine

Delegate syncs the project folder to the user's most powerful machine and runs commands there in a queue that all their devices share. Installed dependencies stay on that machine between runs, so only the first run is slow.

## When to use it
- Test suites, builds, benchmarks, data processing, model training: anything that takes more than about a minute here or makes this device hot or slow.
- The user says "run it on my desktop", "use the big machine", "delegate this", or asks what is in their queue.
- Don't use it for quick commands (git, ls, single small files) or commands that need this device's own hardware, display or local services.

## How
1. `delegate_run` with the command. The folder defaults to the current working directory. It waits and returns the exit code and the end of the output, so read it like a normal command result.
2. Long jobs: pass `wait: false`, carry on with other work, then use `delegate_wait` or `delegate_status`.
3. Need files the job produced (coverage reports, binaries, screenshots)? Pass `artifacts` globs such as `["coverage/**"]` to `delegate_run`, then call `delegate_pull`.
4. Dependencies broken on the server? Rerun with `fresh: true` to rebuild the workspace.
5. `delegate_machines` shows which machine is the server (★) and how the user's devices rank.

## Notes
- Only git-tracked files (plus untracked, non-ignored files) are sent. Secrets in `.env` files that are gitignored are not, so pass needed variables with `env`.
- If a tool says Delegate isn't connected, tell the user to open the Delegate app (or run `delegate setup`) on this device.
