# Codex AutoDev Harness v1.5.1｜UTM VM 真實 Codex CLI 驗收指南

## v1.5.0 驗收結果

[2026-12-13 真實 VM 驗收](CHANGES-v1.5.md#live-vm-acceptance-2026-12-13)使用 Ubuntu 24.04.5 ARM64 和 Codex CLI 0.177.3。Harness 在無人值守下，以 Go、SQLite（`modernc.org/sqlite`）和 HTML5 Canvas 完成四期 MMORPG 原型《漂流島 Online》。

1. Sol Builder 在獨立工作樹並行實作各分片。
2. `coordinator` 從 Luna 升級至 Sol。
3. Astra 以 high／xhigh 處理高風險戰鬥邏輯與防止物品重複的資料儲存。
4. Builder 在隔離工作樹編輯文件，GPT-6.3 Astra 以 `advisor_final` 身分通過終審。

全程 90 分鐘，38 次呼叫（Luna 2、Sol 18、Astra 18）都有完整用量紀錄。共用 31,472,413 tokens（31.47M），提示快取命中率 94.3%。Harness 離線測試 146/146 通過。原型的 Go 套件 8/8 通過 `go test -race ./...`，雙客戶端瀏覽器試玩也通過。

## 用兩期 Python 待辦清單專案重測

以下提供較小的驗收範例。歷史結果見 [v1.3 第 8 節](CHANGES-v1.3.md)。

這份範例每期上限 14 次 CLI 呼叫。調查升級、網頁研究及重試均會佔用預算。真實驗收會消耗訂閱額度。先用 `routes` 離線預覽[派工規則](CHANGES-v1.5.md)。

> 以下在 VM 的 Linux 終端機執行。先確認範例與自檢目錄都是新路徑。已有檔案時另選新目錄，並同步調整後續指令。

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

- 需 Python 3.9+、Git 和 Codex CLI 0.177.3+（`gpt-6.3-astra` 所需）。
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
mkdir -p ~/tmp
git clone --branch v1.5.1 https://github.com/caydendevelop/codex-autodev-harness ~/tmp/harness-selftest
```

記錄 `git -C ~/tmp/harness-selftest rev-parse HEAD`、CLI 版本及帳戶可用的模型與推理級別。

```bash
cd ~/tmp/harness-selftest && python3 -IB -m unittest discover -s .auto_dev/tests -v
```

預期最後一行 `OK`。記錄實際測試數及略過項，失敗時先檢查輸出。

---

## 2. 建立 Sample Project

匯出剛才完成自檢的提交，只在全新的範例目錄執行以下步驟。

```bash
mkdir -p ~/src
mkdir ~/src/sample-todo-autodev && git -C ~/tmp/harness-selftest archive HEAD | tar -xf - -C ~/src/sample-todo-autodev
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
    "advisor_plan": {"model": "gpt-6.3-astra", "effort": "high"},
    "advisor_triage": {"model": "gpt-6.3-astra", "effort": "high"},
    "advisor_reviewer": {"model": "gpt-6.3-astra", "effort": "medium"},
    "advisor_final": {"model": "gpt-6.3-astra", "effort": "high"}
  },
  "budgets": {
    "max_review_rounds": 2,
    "max_verify_failures": 2,
    "max_advisor_attempts": 3,
    "max_phase_cli_calls": 14,
    "max_phase_tokens": 0,
    "max_hook_blocks": 3,
    "cli_timeout_seconds": 900,
    "test_timeout_seconds": 300,
    "auto_accept_on_green_cap": false
  },
  "advisor_gates": {"plan": true, "final": true},
  "routing": {"enabled": true, "high_risk_paths": []},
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

**交付前先準備測試。** 在這份全新範例內，把 `tests/phase_01/test_smoke.py` 的佔位測試換成「空資料庫的 `list` 回傳 `[]`」，把 `tests/phase_02/test_smoke.py` 換成「空資料庫的 `summary` 回傳三個零」。以獨立暫存資料庫執行真實 CLI，核對退出碼和 JSON。這兩個範本故意令測試失敗，首次 `run` 前要完成替換。已有專案請先比對檔案，保留現有測試。

### 2.2 提交基準並開出自動開發分支

```bash
git add -A
git commit -m "Bootstrap sample-todo-autodev harness"
git checkout -b feat/auto-dev
```

`harness.json` 必須在第一次 `run` 之前提交：首次 `run` 會把它和 `.auto_dev/`、`.codex/` 釘選成受保護基準。

### 2.3 信任專案與 Stop Hook

每個新專案都要先檢查 `.codex/hooks.json`，再從專案根目錄執行下列指令啟用 Stop Hook。

```bash
codex exec --trust
```

v1.5.1 的 `orchestrator.py` 會自動為 `codex exec --json` 加上 `-c 'approval_policy="never"'`，避免非互動模式因無法要求核准而拒絕工具呼叫。若仍遭拒，請核對 CLI 版本、帳戶模型權限和專案內的 Harness 版本。

---

## 3. 執行

### 3.1 終端機 A：啟動

```bash
cd ~/src/sample-todo-autodev
python3 -I .auto_dev/orchestrator.py status
python3 -I .auto_dev/orchestrator.py routes
```

`status` 應顯示 `"initialized": false` 與 `"harness_version": "1.5.1"`。若狀態屬其他專案，先核對路徑與分支。移動過的專案用 `adopt`，原路徑殘留的舊狀態才用 `reset --yes` 封存。

記下 `routes` 的初始派工。這份範例啟用動態選擇，沒有設定網頁研究。確認模型與額度合適後再開始。

```bash
python3 -I .auto_dev/orchestrator.py run
```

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

預期終端機 A 顯示中斷，沒有殘留的 `codex exec` 行程。一般 Builder 中斷時 `stage` 為 `build_in_flight`。

回到終端機 A，檢查改動與新增檔後，選 `recover --retry` 重做，或 `recover --verify` 直接驗證現有成果。`advisor_build_in_flight` 也按這個流程處理。以下示範重做。

```bash
python3 -I .auto_dev/orchestrator.py recover --retry
python3 -I .auto_dev/orchestrator.py resume
```

正常情況下最後會印出 `All configured phases completed.`。若中途出現 `Paused:`，記下完整訊息，對照 `docs/HARNESS_GUIDE.md` 5.1 處理，並記入第 6 節的結果表。

---

## 4. 驗收檢查

全部完成後，在終端機 B 逐項執行。每項都寫了**預期結果**；不符的請把輸出記下來。

### 第 1 項：成功呼叫的回覆來源

```bash
total=$(ls -d "$STATE_DIR"/p*-*/ | wc -l); missing=0; for d in "$STATE_DIR"/p*-*/; do [ -f "$d/result.txt" ] || { echo "MISSING: $d"; missing=$((missing+1)); }; done; echo "calls=$total missing=$missing"
```

逐筆檢查 `MISSING`。中斷的呼叫可能沒有結果檔。成功呼叫優先使用 `result.txt`，缺檔時檢查 JSONL 最後一則 `agent_message` 或舊版純文字備援，確保回覆沒有混入其他事件或 stderr。

### 第 2 項：`cli.log` 是 v1.2.2 格式

```bash
grep -L -- '--- STDERR ---' "$STATE_DIR"/p*-*/cli.log; echo "(above: files WITHOUT the separator)"
```

**預期**：說明行上方沒有列出任何檔案。

### 第 3 項　Stop Hook 只作用於主工作樹的 Builder

```bash
ls "$STATE_DIR"/hook-receipts/ 2>/dev/null || echo "NO RECEIPTS"
for f in "$STATE_DIR"/hook-receipts/stop-*.json; do [ -e "$f" ] || continue; id=$(basename "$f" .json); id=${id#stop-}; if ls -d "$STATE_DIR"/p*-builder-"$id" >/dev/null 2>&1; then echo "builder  $id"; else echo "NOT BUILDER  $id"; fi; done
```

**預期**：每張收據都是 `builder`，沒有 `NOT BUILDER`。主工作樹的 Builder 若缺少收據，請在根目錄執行 `codex exec --trust`，再進入 Codex 用 `/hooks` 檢查。並行分片和隔離文件工作樹不產生收據。

### 第 4 項：Ctrl+C 能乾淨停止

見 3.3。預期子行程已結束，`build_in_flight` 完成 `recover` 及 `resume` 後可繼續。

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
python3 -I - "$STATE_DIR/state.json" <<'PY'
from collections import Counter
import json, sys
with open(sys.argv[1], encoding="utf-8") as f:
    rows = json.load(f)["usage"].values()
print("Calls by phase", Counter(r["phase"] for r in rows))
for key, count in sorted(Counter((r["phase"], r["role"], r["model"], r["effort"]) for r in rows).items()):
    print(*key, count)
PY
```

每期都應在 `max_phase_cli_calls` 以內。新範例的用量紀錄包含第 3.3 節中斷的 Builder 呼叫，並行分片各算一次。與終端機 A 的角色、模型、推理級別逐一核對。

### 第 10 項：唯讀角色沒有寫入

```bash
for d in "$STATE_DIR"/p*-coordinator-*/ "$STATE_DIR"/p*-researcher-*/ "$STATE_DIR"/p*-planner-*/ "$STATE_DIR"/p*-advisor_*/ "$STATE_DIR"/p*-reviewer-*/; do [ -d "$d" ] && grep -Hi "sandbox" "$d/cli.stderr.log" "$d/cli.stdout.log" 2>/dev/null | head -n 1; done
```

```bash
cd ~/src/sample-todo-autodev && git status --short
```

**預期**：若 Codex 在輸出開頭印出 sandbox 設定，這些角色都應是 `read-only`（沒印出就略過這部分，記為「無法從輸出確認」）。`git status` 只出現實作檔（`todo_cli.py`）、測試（`tests/phase_01/`、`tests/phase_02/`）與 `TASKS.md`，沒有其他意外檔案。

### 第 11 項：用量與 v1.5.1 選用功能

逐期保存 `python3 -I .auto_dev/orchestrator.py status` 的 `usage`。對照本機 `cli.stdout.log` 的 JSONL `turn.completed` 事件，確認輸入加輸出等於已知總量，快取計入輸入一次。停用上限或用量未知時，`remaining_tokens` 應為 `null`。另在新範例用 `AUTO_DEV_MAX_PHASE_TOKENS=1` 檢查派工前暫停，單次或整批可超額。用量無法判定時，啟用門檻亦應暫停。

如需驗證並行與佇列，按[使用指南 4.4](HARNESS_GUIDE.md#44-並行實作與專案佇列)另建分片互斥的範例。核對首輪分片沒有 Stop Hook、整合後有驗收、修補串行。確認 `watch --once` 只讀取佇列，`run` 只自動重試可重試的唯讀逾時。未實測的項目標為略過。

### 第 12 項　任務分類、升級與網頁研究

另建無敏感資料的測試專案，在首次 `run` 前調整各期設定。各案例先執行 `python3 -I .auto_dev/orchestrator.py routes`。分開記錄預覽與真實執行結果，未跑的項目填「略過」。

| 案例 | 核對重點 |
| --- | --- |
| 省略 `routing` 或關閉 `enabled` | 移除各期派工欄位，確認固定模式只對 `models.builder` 套用 Sol 或 Astra 限制。重新啟用後，以一般 `bugfix` 驗證 Sol high 的實作安排。 |
| 動態派工的模型檢查 | 在測試副本逐一將 `models.builder`、`models.advisor_plan`、`models.advisor_triage` 的模型改成 Luna、Terra 或未知家族。確認 `routes` 報錯，離線假 CLI 測試亦應在呼叫前拒絕，沒有自動替換或降級。測完還原設定。 |
| 設定 `task_type` 為 `docs` 並列出 `doc_paths` | 首輪用 Sol medium，所有修補用 Sol high，即使計畫提及高風險路徑也一樣。另測 `ENGINE_ARCHITECTURE.md` 與 `login.md`，檔名本身不應觸發 Astra。確認隔離工作樹沒有 Stop Hook 收據，Builder 的差異只涉及指定 Markdown 檔案，另核對 Harness 自動勾選的 `TASKS.md`。 |
| 並行分片與重試 | 核對第 9 項的每筆 Builder 紀錄，模型均屬 Sol 或 Astra，仍按次計入預算。 |
| 設定 `task_type` 為 `high_risk` | 由 Astra 規劃、Astra xhigh 實作。確認僅 Builder 使用 `workspace-write`，驗收與審查照常執行。 |
| 調查不足或反覆失敗 | 對照第 9 項紀錄，確認調查升級和 Astra xhigh 接手修補時仍遵守預算。 |
| 獲准的公開研究（選用） | 按[使用指南 4.5](HARNESS_GUIDE.md#45-任務分類與網頁研究)設定。檢查 Luna medium 為唯讀，JSONL 有完成的 `web_search` 搜尋及 `turn.completed`，查詢與核准內容相符。開啟引用的官方網址逐項核對結論。 |

---

## 5. 成品驗收

```bash
cd ~/src/sample-todo-autodev
.auto_dev/verify.sh 2 --checklist; echo "exit=$?"
DEMO_DB="$(mktemp -d)/demo-todo.json"
python3 todo_cli.py --db "$DEMO_DB" add "Buy coffee"
python3 todo_cli.py --db "$DEMO_DB" add "Ship harness"
python3 todo_cli.py --db "$DEMO_DB" done 1
python3 todo_cli.py --db "$DEMO_DB" summary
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

請填寫下表。附上相關輸出前先遮蔽帳號、私人路徑、機密資料和模型提示詞。

| 項目 | 結果（是／否／略過） | 備註 |
| --- | --- | --- |
| 1. 離線自檢全過 | | 實測數量、略過項 |
| 2. 完整跑完，出現 `All configured phases completed.` | | 中途若有 `Paused:`，貼上訊息 |
| 第 1 項：成功呼叫可取回正確答覆 | | 結果檔與備援次數 |
| 第 2 項：`cli.log` 都有 `--- STDERR ---` | | |
| 第 3 項：Stop Hook 收據都屬於 Builder | | 收據張數 |
| 第 4 項：Ctrl+C 後無殘留、可續跑 | | |
| 第 5 項：逾時（可選） | | |
| 第 6 項：隔離驗證測試數一致 | | 兩邊的 N |
| 第 7 項：計畫把關 JSON 有效 | | approve／revise |
| 第 8 項：終審 JSON 有效，最後 policy 帶 `+advisor-final` | | |
| 第 9 項：每期呼叫次數 ≤ 14 | | Phase 1／2 的次數 |
| 第 10 項：唯讀角色無寫入 | | |
| 第 11 項：用量與門檻 | | 已知總量及未量得的呼叫數 |
| 第 12 項　模型派工與權限 | | 區分離線預覽和實際呼叫，記錄升級情況 |
| 選用的網頁研究 | | 核准網域、搜尋事件、人工核對結果 |
| 選用：並行與佇列 | | 各自列結果 |
| 5. 成品驗收（`exit=0`、`summary` 正確、閘門無差異） | | |

另外請附上這兩段輸出，方便我判斷問題：

```bash
cd ~/src/sample-todo-autodev && python3 -I .auto_dev/orchestrator.py status
```

```bash
ls "$STATE_DIR"
```

結果只涵蓋表內實際跑過的功能、版本和平台。發布前另核對未完成項目及合併批准。

---

## 附錄 A：執行中更新 harness 後續跑

先停下執行中的工作，核對受信任的更新來源和提交。只更新 harness 檔案，保留現有專案的測試和 `harness.json`。

```bash
git -C ~/tmp/harness-selftest rev-parse HEAD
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

