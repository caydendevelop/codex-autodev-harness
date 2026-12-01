# Codex AutoDev Harness v1.3｜UTM VM 真實 Codex CLI 驗收測試指南

**目的**：v1.2.2 已在 macOS 上 UTM VM 內的 Linux，搭配真實 Codex CLI 實測成功。v1.2.3 與 v1.3 只用假 CLI 測過。這份指南用 Sample Project（2 期的 Python 待辦清單 CLI）在同一個 VM 環境驗證 v1.3，結果決定能不能把 `dev` 合併進 `master`。

**測試版本**：`caydendevelop/codex-autodev-harness` 的 `master` 分支（v1.3，含 v1.2.3 全部修正）。這份指南已於 2026-12-01 在 UTM VM 用真實 Codex CLI v0.172.0 跑過一次，結果記錄在 `docs/CHANGES-v1.3.md` 第 8 節。

**預估**：約 15–30 分鐘。順利時 11 次 Codex 呼叫（每期 5 次，加 1 次終審），會用到 ChatGPT 訂閱額度；`max_phase_cli_calls` 設為 14，最壞情況每期最多 14 次。

> 下面所有指令都在 VM 內的 Linux 終端機執行。每段指令可以直接複製。

---

## 0. 前置條件

```bash
python3 --version
```

```bash
git --version
```

```bash
codex --version
```

- **Python** 需 3.9 以上，**git**、**codex** 都要能執行。
- **GitHub 存取**：repo 是私有的，VM 需要能 clone（`gh auth login` 或已設定的 SSH 金鑰）。
- **Codex 登入**：用 ChatGPT 訂閱登入，不要用 API key。

```bash
unset OPENAI_API_KEY CODEX_API_KEY
codex -c 'forced_login_method="chatgpt"' login status
```

未登入就執行 `codex -c 'forced_login_method="chatgpt"' login`。

---

## 1. 離線自檢（不耗額度）

```bash
rm -rf ~/tmp/harness-selftest
git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/harness-selftest
```

```bash
cd ~/tmp/harness-selftest && python3 -m unittest discover -s .auto_dev/tests
```

**預期**：最後一行 `OK`（不帶 `skipped`），共 52 項（約 1–2 分鐘）。若失敗，先停在這裡，把輸出記下來。

---

## 2. 建立 Sample Project

如果之前在同一個路徑跑過，先整個刪掉，避免沿用舊的 state：

```bash
rm -rf ~/src/sample-todo-autodev && mkdir -p ~/src/sample-todo-autodev
git -C ~/tmp/harness-selftest archive HEAD | tar -xf - -C ~/src/sample-todo-autodev
cd ~/src/sample-todo-autodev && git init -b master
```

### 2.1 寫入規格、任務清單與設定

在 `~/src/sample-todo-autodev` 內執行（這段與 `docs/HARNESS_GUIDE.md` 3.2 相同）：

```bash
cat << 'EOF' > docs/SPEC.md
# Sample Project: Local JSON Todo CLI (`todo_cli`)

## 目標
實作一個零外部相依、純 Python 3.9+ 標準函式庫的本地待辦清單工具 `todo_cli.py`，將資料原子寫入指定的 JSON 檔案（`--db PATH`）。

## Phase 1：核心資料層與 CLI 指令
- 支援 `add <title>`：新增待辦事項，自動配發遞增整數 ID，預設 `done: false`，印出新增的 ID。
- 支援 `list`：以 JSON 陣列輸出全部待辦事項（依 ID 排序）。
- 支援 `done <id>`：將指定 ID 標記為 `done: true`；找不到 ID 時回傳非零退出碼與錯誤訊息至 stderr。
- 所有寫入必須採用暫存檔 + `os.replace` 原子寫入，避免寫一半損毀 JSON。

## Phase 2：篩選、刪除與匯出報表
- `list --pending` 只輸出未完成項目；`list --done` 只輸出已完成項目。
- 支援 `delete <id>`：刪除指定 ID；找不到 ID 時回傳非零退出碼。
- 支援 `summary`：輸出 JSON 物件 `{"total": N, "done": D, "pending": P}`。
EOF

cat << 'EOF' > TASKS.md
# Sample Project Milestones

## Phase 1 — Core Storage & CLI
- [ ] 實作 `todo_cli.py`（`add`、`list`、`done` 與原子 JSON 寫入）。
- [ ] 在 `tests/phase_01/` 撰寫完整單元與子程序 CLI 測試（涵蓋新增、列出、完成、無效 ID 錯誤與檔案持久化）。

## Phase 2 — Filtering, Delete & Summary
- [ ] 在 `todo_cli.py` 補齊 `list --pending`、`list --done`、`delete <id>` 與 `summary`。
- [ ] 在 `tests/phase_02/` 撰寫對應測試，並確保 Phase 1 既有測試零回歸。
EOF

cat << 'EOF' > harness.json
{
  "project_name": "sample-todo-autodev",
  "branch": "feat/auto-dev",
  "spec_file": "docs/SPEC.md",
  "tasks_file": "TASKS.md",
  "auth": {
    "forced_login_method": "chatgpt",
    "strip_env": ["OPENAI_API_KEY", "CODEX_API_KEY"]
  },
  "models": {
    "coordinator": {"model": "gpt-6-luna", "effort": "low"},
    "planner": {"model": "gpt-6.2-sol", "effort": "medium"},
    "builder": {"model": "gpt-6.2-sol", "effort": "medium"},
    "reviewer": {"model": "gpt-6.2-sol", "effort": "high"},
    "advisor_plan": {"model": "gpt-6.2-astra", "effort": "high"},
    "advisor_triage": {"model": "gpt-6.2-astra", "effort": "high"},
    "advisor_reviewer": {"model": "gpt-6.2-astra", "effort": "medium"},
    "advisor_final": {"model": "gpt-6.2-astra", "effort": "high"}
  },
  "budgets": {
    "max_review_rounds": 2,
    "max_verify_failures": 2,
    "max_advisor_attempts": 3,
    "max_phase_cli_calls": 14,
    "max_hook_blocks": 3,
    "cli_timeout_seconds": 900,
    "test_timeout_seconds": 300,
    "auto_accept_on_green_cap": false
  },
  "advisor_gates": {"plan": true, "final": true},
  "phases": [
    {
      "id": 1,
      "name": "Phase 1 — Core Storage & CLI",
      "test_cmd": "python3 -m unittest discover -s tests/phase_01 -v",
      "test_paths": ["tests/phase_01"]
    },
    {
      "id": 2,
      "name": "Phase 2 — Filtering, Delete & Summary",
      "test_cmd": "python3 -m unittest discover -s tests/phase_02 -v",
      "test_paths": ["tests/phase_02"]
    }
  ]
}
EOF
```

### 2.2 提交基準並開出自動開發分支

```bash
git add -A
git commit -m "Bootstrap sample-todo-autodev harness"
git checkout -b feat/auto-dev
```

`harness.json` 必須在第一次 `run` 之前提交：首次 `run` 會把它和 `.auto_dev/`、`.codex/` 釘選成受保護基準。

### 2.3 信任專案與 Stop Hook

```bash
codex -c 'forced_login_method="chatgpt"'
```

進入後確認信任工作目錄，輸入 `/hooks` 檢視並信任 `.codex/hooks.json`，再 `/exit` 離開。**這一步若沒做，第 4 節第 3 項會看不到 Stop Hook 收據。**

---

## 3. 執行

### 3.1 終端機 A：啟動

```bash
cd ~/src/sample-todo-autodev
python3 -I .auto_dev/orchestrator.py status
```

```bash
python3 -I .auto_dev/orchestrator.py run
```

`status` 應顯示 `"initialized": false` 與 `"harness_version": "1.3.0"`。若出現 `state_problem` 或 `state_for_this_repo_elsewhere`，先執行 `python3 -I .auto_dev/orchestrator.py reset --yes` 再 `run`。

### 3.2 終端機 B：設定 `STATE_DIR` 並監看

第 4 節的檢查指令都會用到 `STATE_DIR`，**在每個新開的終端機都先執行這一行**：

```bash
STATE_DIR=$(cd ~/src/sample-todo-autodev && python3 -I .auto_dev/orchestrator.py status | python3 -c 'import json,sys; print(json.load(sys.stdin)["state_dir"])'); echo "$STATE_DIR"
```

即時監看最新一次呼叫（`Ctrl+C` 只停止監看，不影響執行）：

```bash
while true; do d=$(ls -td "$STATE_DIR"/p*-*/ 2>/dev/null | head -n 1); clear; echo "=== $d ==="; if [ -n "$d" ]; then echo "--- stdout ---"; tail -n 15 "$d/cli.stdout.log" 2>/dev/null; echo "--- stderr ---"; tail -n 20 "$d/cli.stderr.log" 2>/dev/null; fi; sleep 2; done
```

### 3.3 執行中順便做的中斷測試（第 4 節第 4 項）

等終端機 A 印出 `Phase 2: builder · ...`，在 Builder 執行中於**終端機 A** 按一次 `Ctrl+C`。接著在終端機 B 執行：

```bash
pgrep -fa "codex exec" || echo "no codex process left"
```

```bash
cd ~/src/sample-todo-autodev && python3 -I .auto_dev/orchestrator.py status
```

**預期**：終端機 A 印出 `Interrupted: child processes were terminated. ...`，沒有殘留的 `codex exec` 行程，`status` 的 `stage` 是 `build`。

然後回到終端機 A 續跑：

```bash
python3 -I .auto_dev/orchestrator.py resume
```

正常情況下最後會印出 `All configured phases completed.`。若中途出現 `Paused:`，記下完整訊息，對照 `docs/HARNESS_GUIDE.md` 5.1 處理，並記入第 6 節的結果表。

---

## 4. 驗收檢查

全部完成後，在終端機 B 逐項執行。每項都寫了**預期結果**；不符的請把輸出記下來。

### 第 1 項：每次呼叫都寫出結果檔

```bash
total=$(ls -d "$STATE_DIR"/p*-*/ | wc -l); missing=0; for d in "$STATE_DIR"/p*-*/; do [ -f "$d/result.txt" ] || { echo "MISSING: $d"; missing=$((missing+1)); }; done; echo "calls=$total missing=$missing"
```

**預期**：`missing=0`。若有 MISSING，代表該次呼叫走了「只讀 stdout」的備援路徑；請保留該目錄的 `cli.stdout.log` 與 `cli.stderr.log`，確認 stdout 只有模型的回答。

### 第 2 項：`cli.log` 是 v1.2.2 格式

```bash
grep -L -- '--- STDERR ---' "$STATE_DIR"/p*-*/cli.log; echo "(above: files WITHOUT the separator)"
```

**預期**：說明行上方沒有列出任何檔案。

### 第 3 項：Stop Hook 只作用於 Builder

```bash
ls "$STATE_DIR"/hook-receipts/ 2>/dev/null || echo "NO RECEIPTS"
for f in "$STATE_DIR"/hook-receipts/stop-*.json; do [ -e "$f" ] || continue; id=$(basename "$f" .json); id=${id#stop-}; if ls -d "$STATE_DIR"/p*-builder-"$id" >/dev/null 2>&1; then echo "builder  $id"; else echo "NOT BUILDER  $id"; fi; done
```

**預期**：每張收據都是 `builder`，沒有 `NOT BUILDER`。若顯示 `NO RECEIPTS`，代表 Stop Hook 沒有被觸發，多半是 2.3 沒有信任 hooks，請記下來。

### 第 4 項：Ctrl+C 能乾淨停止

見 3.3。**預期**：沒有殘留的 `codex exec`、`stage` 為 `build`、`resume` 後能完成。

### 第 5 項（可選）：逾時

會多耗一次呼叫。完成全部檢查後若還想測，可另外建一份 Sample Project，用很短的逾時啟動：

```bash
AUTO_DEV_CLI_TIMEOUT=20 python3 -I .auto_dev/orchestrator.py run
```

**預期**：`Paused: coordinator CLI timed out after 20s ...`，之後 `pgrep -fa "codex exec"` 沒有輸出，`status` 正常；再不帶這個變數執行 `resume` 可以繼續。

### 第 6 項：隔離驗證跑到的測試數與直接執行一致

```bash
cd ~/src/sample-todo-autodev
python3 -I - <<'EOF'
import importlib.util, pathlib
spec = importlib.util.spec_from_file_location("orch", ".auto_dev/orchestrator.py")
orch = importlib.util.module_from_spec(spec); spec.loader.exec_module(orch)
h = orch.Harness(pathlib.Path("."))
ok, out = h.verify_isolated(h.load_state(), h.snapshot_tree(), h.phase_ids[-1], mode="all-suites")
print("isolated ok:", ok)
print("\n".join(l for l in out.splitlines() if l.startswith("Ran ")))
EOF
.auto_dev/verify.sh 2 --all-suites 2>&1 | grep '^Ran '
```

**預期**：`isolated ok: True`，上下兩組 `Ran N tests` 的數字相同。

### 第 7 項：計畫把關回傳有效 JSON

```bash
for f in "$STATE_DIR"/p*-plan-advisor.json; do python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(sys.argv[1].rsplit("/",1)[1], d["decision"], len(d.get("amendments", [])), "amendments")' "$f"; done
```

**預期**：`p1-plan-advisor.json` 與 `p2-plan-advisor.json` 都在，`decision` 為 `approve` 或 `revise`。

### 第 8 項：終審回傳有效 JSON，升階紀錄正確

```bash
for f in "$STATE_DIR"/final-review-*.json; do python3 -I -c 'import json,sys; d=json.load(open(sys.argv[1])); print(sys.argv[1].rsplit("/",1)[1], d["decision"])' "$f"; done
python3 -I -c 'import json,sys; [print(h.get("phase"), h.get("decision"), h.get("policy", "")) for h in json.load(open(sys.argv[1]))["history"]]' "$STATE_DIR/state.json"
```

**預期**：至少一個 `final-review-*.json`，最後一個的 `decision` 為 `approve`。升階紀錄的最後一行是 `2 approve ...+advisor-final`，不是 `auto-accept-on-green-cap` 或 `owner-manual-accept`。

### 第 9 項：每期呼叫次數在預算內

```bash
for n in 1 2; do echo "Phase $n: $(ls -d "$STATE_DIR"/p$n-*/ 2>/dev/null | wc -l) calls"; done
```

**預期**：每期都不超過 14（`max_phase_cli_calls`）。一切順利時 Phase 1 為 5、Phase 2 為 6（含終審）。第 3.3 節中斷的那次 Builder 呼叫也會算進去。

### 第 10 項：唯讀角色沒有寫入

```bash
for d in "$STATE_DIR"/p*-coordinator-*/ "$STATE_DIR"/p*-planner-*/ "$STATE_DIR"/p*-advisor_*/ "$STATE_DIR"/p*-reviewer-*/; do [ -d "$d" ] && grep -Hi "sandbox" "$d/cli.stderr.log" "$d/cli.stdout.log" 2>/dev/null | head -n 1; done
```

```bash
cd ~/src/sample-todo-autodev && git status --short
```

**預期**：若 Codex 在輸出開頭印出 sandbox 設定，這些角色都應是 `read-only`（沒印出就略過這部分，記為「無法從輸出確認」）。`git status` 只出現實作檔（`todo_cli.py`）、測試（`tests/phase_01/`、`tests/phase_02/`）與 `TASKS.md`，沒有其他意外檔案。

---

## 5. 成品驗收

```bash
cd ~/src/sample-todo-autodev
.auto_dev/verify.sh 2 --checklist; echo "exit=$?"
rm -f /tmp/demo-todo.json
python3 todo_cli.py --db /tmp/demo-todo.json add "Buy coffee"
python3 todo_cli.py --db /tmp/demo-todo.json add "Ship harness"
python3 todo_cli.py --db /tmp/demo-todo.json done 1
python3 todo_cli.py --db /tmp/demo-todo.json summary
```

```bash
git diff master -- harness.json .auto_dev .codex
```

若曾依附錄 A 在執行中更新過 harness，`.auto_dev`／`.codex` 的差異就是那次更新，改用下面兩行確認：`harness.json` 沒有差異，且 `.auto_dev`、`.codex` 與 `~/tmp/harness-selftest` 的版本完全相同（兩行都沒有輸出）。

```bash
git diff master -- harness.json
```

```bash
diff -rq -x __pycache__ ~/tmp/harness-selftest/.auto_dev .auto_dev; diff -rq -x __pycache__ ~/tmp/harness-selftest/.codex .codex
```

**預期**：`exit=0`；`summary` 輸出 `{"total": 2, "done": 1, "pending": 1}`；最後的 `git diff` 沒有任何輸出（閘門檔案沒被動過）。

---

## 6. 回報結果

把下表填好貼回給我；有「否」的項目，請附上該項指令的輸出。

| 項目 | 結果（是／否／略過） | 備註 |
| --- | --- | --- |
| 1. 離線自檢 52 項全過 | | |
| 2. 完整跑完，出現 `All configured phases completed.` | | 中途若有 `Paused:`，貼上訊息 |
| 第 1 項：每次呼叫都有 `result.txt` | | `missing=` |
| 第 2 項：`cli.log` 都有 `--- STDERR ---` | | |
| 第 3 項：Stop Hook 收據都屬於 Builder | | 收據張數 |
| 第 4 項：Ctrl+C 後無殘留、可續跑 | | |
| 第 5 項：逾時（可選） | | |
| 第 6 項：隔離驗證測試數一致 | | 兩邊的 N |
| 第 7 項：計畫把關 JSON 有效 | | approve／revise |
| 第 8 項：終審 JSON 有效，最後 policy 帶 `+advisor-final` | | |
| 第 9 項：每期呼叫次數 ≤ 14 | | Phase 1／2 的次數 |
| 第 10 項：唯讀角色無寫入 | | |
| 5. 成品驗收（`exit=0`、`summary` 正確、閘門無差異） | | |

另外請附上這兩段輸出，方便我判斷問題：

```bash
cd ~/src/sample-todo-autodev && python3 -I .auto_dev/orchestrator.py status
```

```bash
ls "$STATE_DIR"
```

第 1–10 項都符合預期，就代表 v1.3 在實證環境中與真實 Codex CLI 相容，可以把 `dev` 合併進 `master`。

---

## 附錄 A：執行中更新 harness 後續跑

harness 修正後，不必重建 Sample Project，用新版本覆蓋 harness 檔案後續跑即可，已完成的步驟不會重複付費。

```bash
git -C ~/tmp/harness-selftest pull --ff-only
```

```bash
cp -r ~/tmp/harness-selftest/.auto_dev/. ~/src/sample-todo-autodev/.auto_dev/
cp -r ~/tmp/harness-selftest/.codex/. ~/src/sample-todo-autodev/.codex/
```

harness 檔案受保護，直接 `resume` 會暫停並列出差異。確認差異只來自這次更新後，用 `pin` 接受新版本，再續跑：

```bash
cd ~/src/sample-todo-autodev && python3 -I .auto_dev/orchestrator.py pin "update harness from dev"
```

```bash
python3 -I .auto_dev/orchestrator.py resume
```

- `pin` 會印出接受了幾個受保護檔案的變更，並寫入 `state.json` 的 `history`。
- 若 Codex 會話設定有變（例如 `.codex/hooks.json` 更新），需重新進入 Codex 用 `/hooks` 信任一次。

