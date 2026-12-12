# Codex AutoDev Harness

[繁體中文](README.md) | English

An outer harness that drives the official **Codex CLI** through fully automated development. You write a spec (`docs/SPEC.md`) and a phased task list (`TASKS.md`); the harness then plans, builds, tests, reviews and promotes one phase after another until everything is done. It is language-agnostic: Python, Go, TypeScript, Swift and Rust all work, as long as each phase's tests run with a single command.

**v1.5.0-dev prerelease.** New projects use `routing` to select models by task, risk and results. Projects that omit `routing` or set `"enabled": false` keep their fixed role assignments.

| Role | Typical assignment in the new template | What it does |
| --- | --- | --- |
| `coordinator` | `gpt-6-luna` low → Sol medium → Astra high | Investigates the repository, escalating as needed |
| `researcher` (optional) | Luna medium | Checks approved official sources |
| `log_summary` (conditional) | Luna low | Summarizes lengthy failure logs at most once per phase |
| `planner` | `gpt-6.2-sol` medium or Astra for high risk | Writes the implementation plan for the phase |
| `builder` | Sol or Astra | Implements changes and repairs. **Only this model role has workspace write access** |
| `reviewer` | `gpt-6.2-sol` high | Reviews each phase's result |
| `advisor_*` | `gpt-6.3-astra` | Gates plans, triages failures, reviews repairs and makes the final assessment. Repair review uses medium effort, the other three use high |

The template uses Sol medium for typical features and first-pass low-risk documentation edits. Sol high handles ordinary bug fixes and the first revision. For documentation, set `task_type` to `docs` and list the Markdown files under `doc_paths`. Astra xhigh handles high-risk work and repeated failures. Luna’s investigation, research and log summaries remain read-only.

**Sol is the minimum for every builder**, including parallel workers, retries and legacy fixed assignments. Dynamic routing checks `models.builder`, `models.advisor_plan` and `models.advisor_triage`. Fixed mode checks only `models.builder`. Both `routes` and the pre-run check reject Luna, Terra and unknown model families for these settings. The harness never silently substitutes or downgrades a model.

Web research is off by default. To opt in, supply a public question and approved official domains in the phase’s `web_research` setting. See [v1.5 routing and research](docs/CHANGES-v1.5.md).

Other safeguards:

- **The harness verifies tests itself**: every candidate runs all accumulated test suites in an isolated temporary checkout. A model saying "tests pass" is never taken at its word.
- **Gate files are protected**: if `harness.json`, `.auto_dev/` or `.codex/` changes, the run pauses, so the builder cannot pass by rewriting the test command.
- **Budgets.** Each phase has limits on CLI calls and repairs, plus an optional token threshold.
- **Recovery.** State lives outside the repository. The harness checks the branch and HEAD on resume and checks the candidate tree before promotion. Each phase needs at least one valid checklist item.

## Requirements

- macOS or Linux, Python 3.9+, Git
- The official [Codex CLI](https://github.com/openai/codex), signed in with a ChatGPT subscription

> v1.3 passed a real Codex CLI v0.172.0 run on Linux in a UTM VM. This prerelease has only been tested offline with a fake CLI.

## Quick start

### 1. Create your project

Use a fresh directory. If the default branch still has an older version, check out the reviewed v1.5.0-dev commit after cloning and before exporting.

```bash
git clone --branch codex/astra-6-3-harness https://github.com/caydendevelop/codex-autodev-harness ~/tmp/codex-autodev-harness
mkdir -p ~/src
mkdir ~/src/my-project && git -C ~/tmp/codex-autodev-harness archive HEAD | tar -xf - -C ~/src/my-project
cd ~/src/my-project && git init -b master
```

Export into a new directory and keep `.auto_dev/LICENSE` (required by the MIT License). **Before the first run, replace the placeholders in `tests/phase_01/test_smoke.py` and `tests/phase_02/test_smoke.py` with real acceptance tests.** The placeholders deliberately fail. When upgrading an existing project, compare files first and preserve its tests.

### 2. Write the spec, task list and config

- **`docs/SPEC.md`**: what to build and how it will be accepted.
- **`TASKS.md`**: split the work with `## Phase 1`, `## Phase 2`, …, each phase listing 2–4 concrete, testable checkboxes (`- [ ]`). Don't tick them yourself — the harness ticks a phase's boxes once its tests pass.
- Update the project name and each phase’s test command in **`harness.json`**. This excerpt keeps the template’s routing defaults.

```json
{
  "project_name": "my-project",
  "routing": {"enabled": true, "high_risk_paths": []},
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

Inside Codex, trust the working directory, run `/hooks` to trust `.codex/hooks.json`, then `/exit`. Before a builder in the main worktree stops, the Stop Hook runs the phase tests and requests fixes if they fail.

### 5. Start

Preview the initial model choices offline. The `routes` command calls no models. Assignments can change as investigation and verification proceed.

```bash
python3 -I .auto_dev/orchestrator.py routes
```

Once you’ve checked the preview, start the run.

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

For a first run, try the two-phase todo project in [section 3 of the guide](docs/HARNESS_GUIDE.md).

## Commands

Run from the project root as `python3 -I .auto_dev/orchestrator.py <command>`.

| Command | Purpose |
| --- | --- |
| `routes` | Preview task types and model choices offline |
| `status` | Current phase, stage, call counts, `usage` and state directory |
| `run` / `resume` | Start, or continue from where it stopped |
| `pin "<reason>"` | Accept your own changes to `harness.json`, `.auto_dev/` or `.codex/` |
| `promote --manual "<reason>"` | Tests pass and you decide to accept the phase and move on |
| `recover --retry` / `recover --verify` | After an interruption in `build_in_flight` or `advisor_build_in_flight`, inspect the tree, retry or verify it, then `resume`. Only `--retry` applies to `advisor_stopped` |
| `reset --yes` | Archive this path's state (nothing is deleted) and start again from phase 1 |
| `adopt <old state dir>` | Take over the progress after the repository was moved or renamed |

Raise a cap for one run with an environment variable instead of editing `harness.json`:

```bash
AUTO_DEV_MAX_PHASE_CLI_CALLS=30 AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto_dev/orchestrator.py resume
```

The `usage` field in `status` groups this phase’s input, output and cached tokens by role and model. `budgets.max_phase_tokens` defaults to `0` (off). Override it with `AUTO_DEV_MAX_PHASE_TOKENS`. Checks run before dispatch. One call or a whole batch can overshoot the threshold. Missing usage pauses dispatch when the limit is on. `remaining_tokens` is `null` when usage is unknown or the limit is off.

An optional phase `builders` list assigns disjoint paths to 2–4 parallel builders on the first pass. Their worktrees share Git refs. The Stop Hook is disabled for these workers. The harness verifies the combined tree and runs repairs serially. Use `.auto_dev/queue_runner.py` to queue projects manually. See the [guide](docs/HARNESS_GUIDE.md#44-並行實作與專案佇列).

## When it pauses

| Message | What to do |
| --- | --- |
| `Reached max CLI calls (N)` | The phase's call budget is used up. Check the latest review receipt for progress, then raise `AUTO_DEV_MAX_PHASE_CLI_CALLS` and `resume` |
| `Reached max advisor attempts (N)` | Repair attempts are used up. Run `.auto_dev/verify.sh <phase> --suite-only` to see the tests, then raise `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` or use `promote --manual` |
| `Protected harness files differ ...` | A gate file changed. If the builder changed it, restore it as the message says; if you did, `pin` it |
| `<role> CLI exited N` / `timed out` | Check `cli.log` and `status`. Recover interrupted writes as above. Otherwise fix the cause and `resume` |

## Validation status

- **Offline prerelease tests.** `python3 -m unittest discover -s .auto_dev/tests` uses a fake Codex CLI and consumes no model quota.
- **v1.3 real CLI validation.** The two-phase sample project ran to completion with Codex CLI v0.172.0 on Linux in a UTM VM. The plan gate, the final review (including one rejection and repair), the Stop Hook, and resuming after `Ctrl+C` were all exercised. The acceptance steps are in the [VM test guide](docs/HARNESS_VM_TEST_GUIDE.md).
- **Not yet exercised**: large or non-Python projects, projects with more than two phases, the advisor's repeated-failure triage, and running directly on a macOS host.

## Documentation

The detailed documents are written in Traditional Chinese:

- [Guide](docs/HARNESS_GUIDE.md): full configuration, sample project, operations and troubleshooting
- [VM test guide](docs/HARNESS_VM_TEST_GUIDE.md): acceptance steps against the real Codex CLI
- [Changelog](docs/CHANGELOG.md) and the full change reports for [v1.3](docs/CHANGES-v1.3.md) and [v1.2.3](docs/CHANGES-v1.2.3.md)

## License

Released under the [MIT License](LICENSE).
