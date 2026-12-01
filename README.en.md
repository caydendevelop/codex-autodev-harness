# Codex AutoDev Harness

[繁體中文](README.md) | English

An outer harness that drives the official **Codex CLI** through fully automated development. You write a spec (`docs/SPEC.md`) and a phased task list (`TASKS.md`); the harness then plans, builds, tests, reviews and promotes one phase after another until everything is done. It is language-agnostic: Python, Go, TypeScript, Swift and Rust all work, as long as each phase's tests run with a single command.

**Design principle: cheap models do most of the work; the strongest model only makes decisions.**

| Role | Default model | What it does |
| --- | --- | --- |
| `coordinator` | `gpt-6-luna` low | Investigates the repository and writes background notes (never the plan) |
| `planner` | `gpt-6.2-sol` medium | Writes the implementation plan for the phase |
| `builder` | `gpt-6.2-sol` medium | Writes code and tests — **the only role allowed to change files** |
| `reviewer` | `gpt-6.2-sol` high | Reviews each phase's result |
| `advisor_*` | `gpt-6.2-astra` | Never writes code; appears at exactly three moments: **gating the plan before it closes**, **triaging repeated failures**, and **a final review before the run completes** |

The orchestrator triggers these three moments itself; it does not rely on a model deciding when to ask for help.

Other safeguards:

- **The harness verifies tests itself**: every candidate runs all accumulated test suites in an isolated temporary checkout. A model saying "tests pass" is never taken at its word.
- **Gate files are protected**: if `harness.json`, `.auto_dev/` or `.codex/` changes, the run pauses, so the builder cannot pass by rewriting the test command.
- **Bounded spending**: each phase has caps on CLI calls and repair attempts; reaching one pauses the run for you to decide.
- **Interrupt and resume at any time**: state lives outside the repository, so `Ctrl+C`, crashes and reboots are all recoverable, and finished steps are never paid for twice.

## Requirements

- macOS or Linux, Python 3.9+, Git
- The official [Codex CLI](https://github.com/openai/codex), signed in with a ChatGPT subscription

> Validated setup: Linux in a UTM VM on macOS, Codex CLI v0.172.0, running the bundled two-phase sample project to completion. Not yet validated on large projects or directly on a macOS host; see [Validation status](#validation-status).

## Quick start

### 1. Create your project

```bash
git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/codex-autodev-harness
mkdir -p ~/src/my-project && git -C ~/tmp/codex-autodev-harness archive HEAD | tar -xf - -C ~/src/my-project
cd ~/src/my-project && git init -b master
```

Only the harness and three template files (`docs/SPEC.md`, `TASKS.md`, `harness.json`) are exported; the READMEs and harness documentation stay out of your project. Keep `.auto_dev/LICENSE` (required by the MIT License).

### 2. Write the spec, task list and config

- **`docs/SPEC.md`**: what to build and how it will be accepted.
- **`TASKS.md`**: split the work with `## Phase 1`, `## Phase 2`, …, each phase listing 2–4 concrete, testable checkboxes (`- [ ]`). Don't tick them yourself — the harness ticks a phase's boxes once its tests pass.
- **`harness.json`**: in the template, change at least the project name and each phase's test command (only the fields to change are shown):

```json
{
  "project_name": "my-project",
  "phases": [
    {"id": 1, "name": "Phase 1 — Core", "test_cmd": "python3 -m unittest discover -s tests/phase_01 -v", "test_paths": ["tests/phase_01"]},
    {"id": 2, "name": "Phase 2 — Features", "test_cmd": "python3 -m unittest discover -s tests/phase_02 -v", "test_paths": ["tests/phase_02"]}
  ]
}
```

Keep the template defaults for everything else (models, budgets, timeouts). `test_paths` is where a phase's tests live: once the phase is promoted they are treated as frozen, and later phases that change them are flagged.

### 3. Commit a baseline and create the development branch

```bash
git add -A && git commit -m "Bootstrap with codex-autodev-harness"
git checkout -b feat/auto-dev
```

Settle `harness.json` before the first run: the first run pins it, together with `.auto_dev/` and `.codex/`, as the protected baseline. Changing it later requires the `pin` command (see [Commands](#commands)).

### 4. Sign in to Codex and trust the Stop Hook

```bash
unset OPENAI_API_KEY CODEX_API_KEY
codex -c 'forced_login_method="chatgpt"' login
```

```bash
codex -c 'forced_login_method="chatgpt"'
```

Inside Codex, trust the working directory, run `/hooks` to trust `.codex/hooks.json`, then `/exit`. When the builder tries to finish, the Stop Hook runs the phase's tests first and asks it to keep fixing if they fail.

### 5. Start

```bash
python3 -I .auto_dev/orchestrator.py run
```

Each role is printed as it is called, e.g. `Phase 1: planner · gpt-6.2-sol · medium`. On success it prints `All configured phases completed.`; a line starting with `Paused:` means it stopped for your decision — see [When it pauses](#when-it-pauses).

To follow the latest call live, open a second terminal in the project root:

```bash
STATE_DIR=$(python3 -I .auto_dev/orchestrator.py status | python3 -c 'import json,sys; print(json.load(sys.stdin)["state_dir"])')
```

```bash
while true; do d=$(ls -td "$STATE_DIR"/p*-*/ 2>/dev/null | head -n 1); clear; echo "=== $d ==="; if [ -n "$d" ]; then echo "--- stdout ---"; tail -n 15 "$d/cli.stdout.log" 2>/dev/null; echo "--- stderr ---"; tail -n 20 "$d/cli.stderr.log" 2>/dev/null; fi; sleep 2; done
```

### 6. Review before you commit

The harness **never commits or pushes for you**. The result stays in the `feat/auto-dev` working tree. First check:

```bash
git diff master -- harness.json .auto_dev .codex
```

This should print nothing (the gate files were not touched). Then read the tests the builder wrote and check they really cover the spec before committing and merging yourself.

**First time?** Run the bundled two-phase todo-list sample from the [guide, section 3](docs/HARNESS_GUIDE.md). It takes about 15–30 minutes and around a dozen Codex calls, and confirms your setup works.

## Commands

Run from the project root as `python3 -I .auto_dev/orchestrator.py <command>`.

| Command | Purpose |
| --- | --- |
| `status` | Current phase, stage, call counts and state directory |
| `run` / `resume` | Start, or continue from where it stopped |
| `pin "<reason>"` | Accept your own changes to `harness.json`, `.auto_dev/` or `.codex/` |
| `promote --manual "<reason>"` | Tests pass and you decide to accept the phase and move on |
| `recover --retry` / `recover --verify` | Continue from "repair outcome unknown" or "advisor stopped" |
| `reset --yes` | Archive this path's state (nothing is deleted) and start again from phase 1 |
| `adopt <old state dir>` | Take over the progress after the repository was moved or renamed |

Raise a cap for one run with an environment variable instead of editing `harness.json`:

```bash
AUTO_DEV_MAX_PHASE_CLI_CALLS=30 AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto_dev/orchestrator.py resume
```

## When it pauses

| Message | What to do |
| --- | --- |
| `Reached max CLI calls (N)` | The phase's call budget is used up. Check the latest review receipt for progress, then raise `AUTO_DEV_MAX_PHASE_CLI_CALLS` and `resume` |
| `Reached max advisor attempts (N)` | Repair attempts are used up. Run `.auto_dev/verify.sh <phase> --suite-only` to see the tests, then raise `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` or use `promote --manual` |
| `Protected harness files differ ...` | A gate file changed. If the builder changed it, restore it as the message says; if you did, `pin` it |
| `<role> CLI exited N` / `timed out` | Codex itself failed (quota, network, sign-in). Check the `cli.log` named in the message, fix it, then `resume` |

## Validation status

- **Self-test**: `python3 -m unittest discover -s .auto_dev/tests` runs 52 tests against a fake Codex CLI (state machine, budgets, gate protection, timeouts, resume) without using any quota.
- **Real Codex CLI**: the two-phase sample project ran to completion with Codex CLI v0.172.0 on Linux in a UTM VM. The plan gate, the final review (including one rejection and repair), the Stop Hook, and resuming after `Ctrl+C` were all exercised. The acceptance steps are in the [VM test guide](docs/HARNESS_VM_TEST_GUIDE.md).
- **Not yet exercised**: large or non-Python projects, projects with more than two phases, the advisor's repeated-failure triage, and running directly on a macOS host.

## Documentation

The detailed documents are written in Traditional Chinese:

- [Guide](docs/HARNESS_GUIDE.md): full configuration, sample project, operations and troubleshooting
- [VM test guide](docs/HARNESS_VM_TEST_GUIDE.md): acceptance steps against the real Codex CLI
- [Changelog](docs/CHANGELOG.md) and the full change reports for [v1.3](docs/CHANGES-v1.3.md) and [v1.2.3](docs/CHANGES-v1.2.3.md)

## License

Released under the [MIT License](LICENSE).
