# Codex AutoDev Harness

[繁體中文](README.md) | English

An outer harness that drives the official **Codex CLI** through fully automated development. You write a spec (`docs/SPEC.md`) and a phased task list (`TASKS.md`); the harness then plans, builds, tests, reviews and promotes one phase after another until everything is done. It is language-agnostic: Python, Go, TypeScript, Swift and Rust all work, as long as each phase's tests run with a single command.

**v1.5.1 (2026-12-14).** The template routes work across 10 roles based on task, risk and results. Four read-only advisors use GPT-6.3 Astra. Projects that omit `routing` or set `"enabled": false` keep their fixed role assignments.

| Role | Typical assignment in the new template | What it does |
| --- | --- | --- |
| `coordinator` | `gpt-6-luna` low → Sol medium → Astra high | Investigates the repository, escalating as needed |
| `researcher` (optional) | Luna medium | Checks approved official sources |
| `log_summary` (conditional) | Luna low | Summarizes lengthy failure logs at most once per phase |
| `planner` | `gpt-6.2-sol` medium or Astra for high risk | Writes the implementation plan for the phase |
| `builder` | Sol or Astra | Implements changes and repairs. **Only this model role has workspace write access** |
| `reviewer` | `gpt-6.2-sol` high | Reviews each phase's result |
| `advisor_plan` | `gpt-6.3-astra` high | Checks the plan before implementation |
| `advisor_triage` | `gpt-6.3-astra` high | Triages failures and proposes repairs |
| `advisor_reviewer` | `gpt-6.3-astra` medium | Reviews advisor-directed repairs |
| `advisor_final` | `gpt-6.3-astra` high | Reviews the entire project before completion |

The template uses Sol medium for typical features and Sol high for ordinary bug fixes and the first revision. Astra xhigh handles high-risk code changes and repeated failures.

For `task_type=docs`, list each permitted Markdown file in `doc_paths` and configure `models.builder` with Sol. The isolated worktree uses Sol medium for the first edit and Sol high for every repair. Keywords in listed filenames such as `ENGINE_ARCHITECTURE.md` or `login.md` do not trigger escalation. Other risk signals can still escalate investigation and planning.

Read-only investigation, planning, review, advisor and log summary calls get one retry with the exact validation error if the reply is empty or malformed. The retry counts against phase budgets. JSON roles use `--output-schema` on both attempts. This retry excludes builders and web research. Read-only CLI processes default to `GOCACHE=/tmp/go-build` when unset.

**Sol is the minimum for every builder**, including parallel workers, retries and legacy fixed assignments. Dynamic routing checks `models.builder`, `models.advisor_plan` and `models.advisor_triage`. Fixed mode checks only `models.builder`. Both `routes` and the pre-run check reject Luna, Terra and unknown model families for these settings. The harness never silently substitutes or downgrades a model.

Web research is off by default. To opt in, supply a public question and approved official domains in the phase’s `web_research` setting. See [v1.5 routing and research](docs/CHANGES-v1.5.md).

Other safeguards:

- **The harness verifies tests itself**: every candidate runs all accumulated test suites in an isolated temporary checkout. A model saying "tests pass" is never taken at its word.
- **Gate files are protected**: if `harness.json`, `.auto_dev/` or `.codex/` changes, the run pauses, so the builder cannot pass by rewriting the test command.
- **Parallel builds.** Set `builders` to split the first pass into 2–4 shards with disjoint paths, each in its own Git worktree.
- **JSONL usage tracking.** `status` groups token counts from `turn.completed` events by role and model.
- **Budgets.** Each phase has limits on CLI calls and repairs, plus an optional token threshold.
- **Recovery.** State lives outside the repository. The harness checks the branch and HEAD on resume and checks the candidate tree before promotion. Each phase needs at least one valid checklist item.

## Requirements

- macOS or Linux, Python 3.9+, Git
- Official [Codex CLI](https://github.com/openai/codex) 0.177.3+ (required for `gpt-6.3-astra`), signed in with a ChatGPT subscription

## Quick start

### 1. Create your project

Use a fresh directory and export the `v1.5.1` release tag.

```bash
git clone --branch v1.5.1 https://github.com/caydendevelop/codex-autodev-harness ~/tmp/codex-autodev-harness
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

In each new project, review `.codex/hooks.json`, then run this from the project root to enable the Stop Hook.

```bash
codex exec --trust
```

The hook runs phase tests before a main-worktree builder stops and requests fixes on failure. Parallel shards and isolated docs edits skip it.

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

Parallel worktrees share Git refs. The Stop Hook is disabled for these workers. The harness verifies the combined tree and runs repairs serially. Use `.auto_dev/queue_runner.py` to queue projects manually. See the [guide](docs/HARNESS_GUIDE.md#44-並行實作與專案佇列).

## When it pauses

| Message | What to do |
| --- | --- |
| Astra unavailable or tools refused in non-interactive runs | Check `codex --version` (0.177.3+) and model access. The v1.5.1 `orchestrator.py` automatically passes `-c 'approval_policy="never"'` to `codex exec --json`. Check for an older project copy. |
| Missing Stop Hook receipts for a main-worktree builder | Run `codex exec --trust` from the project root and check `/hooks` in Codex |
| `Reached max CLI calls (N)` | The phase's call budget is used up. Check the latest review receipt for progress, then raise `AUTO_DEV_MAX_PHASE_CLI_CALLS` and `resume` |
| `Reached max advisor attempts (N)` | Repair attempts are used up. Run `.auto_dev/verify.sh <phase> --suite-only` to see the tests, then raise `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` or use `promote --manual` |
| `Protected harness files differ ...` | A gate file changed. If the builder changed it, restore it as the message says; if you did, `pin` it |
| `<role> CLI exited N` / `timed out` | Check `cli.log` and `status`. Recover interrupted writes as above. Otherwise fix the cause and `resume` |

## Validation status

- **[Live VM acceptance, 2026-12-13](docs/CHANGES-v1.5.md#live-vm-acceptance-2026-12-13).** On Ubuntu 24.04.5 ARM64 with Codex CLI 0.177.3, v1.5.0 completed the four-phase *漂流島 Online* MMORPG prototype using Go, SQLite and HTML5 Canvas in 90 minutes. The 38 calls used 31.47M tokens with a 94.3% prompt cache hit rate. All 8/8 Go packages passed `go test -race ./...`, and the dual-client browser playtest passed.
- **Offline checks.** 155/155 passed with a fake CLI. Run `python3 -IB -m unittest discover -s .auto_dev/tests -v` without consuming model quota.

## Documentation

The detailed documents are written in Traditional Chinese:

- [Guide](docs/HARNESS_GUIDE.md): full configuration, sample project, operations and troubleshooting
- [VM test guide](docs/HARNESS_VM_TEST_GUIDE.md): acceptance steps against the real Codex CLI
- [Changelog](docs/CHANGELOG.md) and the full change reports for [v1.5](docs/CHANGES-v1.5.md), [v1.3](docs/CHANGES-v1.3.md) and [v1.2.3](docs/CHANGES-v1.2.3.md)

## License

Released under the [MIT License](LICENSE).
