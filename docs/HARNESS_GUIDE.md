# Codex AutoDev Harness（v1.3）｜接手使用指南與 Sample Project 實戰測試手冊

適用套件：`codex-autodev-harness-v1.3`｜需求環境：macOS 或 Linux、Python 3.9+、Git、官方 Codex CLI（ChatGPT 訂閱登入）

## 1. 這套 Harness 是甚麼

`codex-autodev-harness` 是一套與業務邏輯完全解耦的全自動 Codex CLI 開發框架，可套用到任何語言或專案（Python、Go、TypeScript、Swift、Rust 等）。它把原本散落的提示詞與人工盯場流程收斂成四個元件：

| 檔案／目錄 | 職責 |
| ----- | ----- |
| `harness.json` | 專案唯一設定檔：定義分支、階段（`phases`）、各期測試指令（`test_cmd`）與測試路徑（`test_paths`）、角色模型、防空轉預算、逾時上限與 `auto_accept_on_green_cap`。 |
| `.auto_dev/orchestrator.py` | 外層狀態機：管理 `state.json`（存於 repo 外的 `~/.local/state/codex-autodev-harness/<key>/`）、獨佔鎖、Git tree 快照、閘門完整性檢查、隔離驗證、自動勾選 `TASKS.md`、派工、升階與復原指令。 |
| `.auto_dev/verify.sh` / `verify.py` | 通用驗證器：`--suite-only` 跑單期測試、`--all-suites` 跑所有累積期測試、`--checklist` 同時檢查 `TASKS.md` 與累積測試；也是 `TASKS.md` 解析規則的唯一來源。 |
| `.codex/hooks.json` / `stop_gate.py` | 內層 Stop Hook：在單次 Builder 會話試圖停止時直接跑 `--suite-only`（有逾時上限），最多阻擋 `max_hook_blocks`（預設 3）次並回傳具體失敗輸出與綁定收據。 |

### 角色分工（v1.3）

v1.3 採用「advisor 只做決策、便宜模型做其餘工作」的分工：最強的模型永遠不寫程式，只在三個時刻出場，而且這三個時刻由 orchestrator 的程式強制觸發，不靠模型自己判斷何時該求助。

| 角色（`harness.json` 的 `models` 鍵） | 預設模型 | 做什麼 | 何時 |
| ----- | ----- | ----- | ----- |
| `coordinator` | `gpt-6-luna` low | 調查：整理相關檔案、既有介面、測試方式與規格限制，只出筆記，**不寫計畫** | 每期開頭一次 |
| `planner` | `gpt-6.2-sol` medium | 依調查筆記寫本期實作計畫，唯讀 | 每期開頭一次 |
| `advisor_plan` | `gpt-6.2-astra` high | **advisor 時刻 1：計畫定案前把關**，核准或附上必須遵守的修正條款 | 每期開頭一次 |
| `builder` | `gpt-6.2-sol` medium | 寫程式與測試（唯一可寫入的角色） | 每次實作或修補 |
| `reviewer` | `gpt-6.2-sol` **high** | 審查候選，比 builder 多一級推理強度 | 每輪審查 |
| `advisor_triage` | `gpt-6.2-astra` high | **advisor 時刻 2：重複出錯時**分診並指定修補方向 | 審查退修達上限、Stop Hook 擋滿、或隔離驗證連續失敗 `max_verify_failures` 次 |
| `advisor_reviewer` | `gpt-6.2-astra` medium | 審查顧問修補後的候選 | 每次顧問修補後 |
| `advisor_final` | `gpt-6.2-astra` high | **advisor 時刻 3：工作結束前**對整份工作（從起點到最終候選）終審 | 只在最後一期審查通過後一次 |

* `advisor_gates` 可關閉計畫把關（`"plan": false`）或終審（`"final": false`）。關閉屬於擁有人在設定檔中的明確選擇，此時對應的 advisor 時刻就不會發生。
* 終審不通過時走既有的顧問修補流程（builder 修、`advisor_reviewer` 驗證終審意見是否修完、再終審一次），次數受 `max_advisor_attempts` 限制；用完時暫停，由擁有人決定。
* 只有 `promote --manual` 會越過終審。綠燈達上限自動升階在最後一期也必須通過終審：測試全綠時會先進入終審，核准才完成（policy 為 `auto-accept-on-green-cap+advisor-final`）；終審已退修、尚未有審查核准修補時，則不會自動升階。
* 終審暫停後若工作樹被改動，續跑時會先重新驗證與審查，再終審，不會把沒被審查過的樹標為完成。
* **預算**：計畫把關與終審計入 `max_phase_cli_calls`，不計入 `max_advisor_attempts`；後者只限制顧問修補的次數。
* 舊的 `harness.json` 沒有 `planner`、`advisor_plan`、`advisor_final` 時，分別沿用 `builder`、`advisor_triage`、`advisor_triage` 的設定；沒有 `advisor_gates` 時兩道把關都開啟。

**額度估算**：一切順利時，每期 5 次 CLI 呼叫（調查、計畫、計畫把關、實作、審查），整個工作最後再加 1 次終審；v1.2.3 是每期 3 次。其中 advisor（astra）每期 1 次、全程多 1 次。`max_phase_cli_calls` 也要相應留足：最後一期若終審退修，會再多出約 3 次（修補、advisor 複審、再次終審），範例因此設 14。UTM VM 實測中最後一期用了 10 次（含一次被中斷的呼叫與一次終審退修）。

### 內建防線

**v1.3 新增**

* **advisor 三個時刻**：計畫定案前把關、重複出錯時分診、工作結束前終審（見上方角色分工）。
* **重複驗證失敗會升級給 advisor**：隔離驗證連續失敗 `max_verify_failures`（預設 2）次就交給 `advisor_triage`，不再只依賴 Stop Hook；Stop Hook 沒生效時也不會一路空轉到 CLI 呼叫上限。
* **規劃步驟中途暫停不重複付費**：調查筆記與計畫草稿各自存檔，續跑時從下一步開始。

**v1.2.3 新增**

* **閘門完整性**：`harness.json`、`.auto_dev/`、`.codex/` 在首次 `run` 時釘選為基準樹。Builder 一旦改動，就 `Paused` 並列出差異，不驗證、不升階；擁有人自己改的則用 `pin` 接受。這擋下了「Builder 把 `test_cmd` 改成 `true` 而一路升階」的情況。
* **前期測試與驗收條款警示**：已升階各期的 `test_paths`、規格書，以及 `TASKS.md` 的文字（不含勾選狀態）在本期被改動時，會以 `GATE INTEGRITY WARNINGS` 標示給 Reviewer，並阻擋綠燈達上限自動升階。
* **單一 `TASKS.md` 解析器**：自動勾選與 `--checklist` 共用同一套規則，巢狀項目不再造成測試全綠卻空轉，`## Hardening`、`## Backlog` 等非 Phase 區段也不再被誤勾（規則見 4.2）。
* **state 與 repo 綁定**：載入時驗證 state 的 base commit 與 tree 確實存在於此 repo，同路徑重建的 repo 不會再直接印出「全部完成」；並提供 `reset`、`adopt`、`run --fresh`。
* **可復原，不必手改 `state.json`**：Builder CLI 在顧問修補中途失敗或逾時，直接 `resume` 即可重跑；orchestrator 本身被中斷時用 `recover`。分診 CLI 失敗不消耗顧問次數。
* **逾時上限**：CLI（`cli_timeout_seconds`，預設 1800 秒）與每次驗證（`test_timeout_seconds`，預設 900 秒）都有上限，逾時會終止整個行程群組；CLI 逾時改為 `Paused`，`cli.log` 會保留且改為即時寫入。

**沿用 v1.2 / v1.1**

* **測試全綠自動勾選 `TASKS.md`**：只要外層隔離測試（`--all-suites`）全過，就由 `orchestrator.py` 自動勾選對應 Phase 的核取方塊，Builder 不需要手動打勾。
* **Stop Hook 只驗 `--suite-only`**：失敗時附帶實際測試錯誤摘要，不會被未勾選文字阻擋。
* **綠燈達上限自動升階（`auto_accept_on_green_cap`，預設關閉）**：開啟後，當 `advisor_attempt` 達上限、累積隔離測試全綠且沒有閘門警示時，自動補勾 `TASKS.md`、寫入 `auto-accept-on-green-cap` 審計收據並升階；否則嚴格 `Paused`。可用 `AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP=1` 臨時開啟（`=0` 臨時關閉）。
* **雙重預算熔斷**：每次呼叫模型前檢查 `max_advisor_attempts`（預設 `5`）與 `max_phase_cli_calls`（預設 `20`）。
* **`r2+` 複審封頂（Delta-Only Re-review）與條款綁定**：第 1 輪凍結阻擋清單（`r1_findings`）並綁定 `blocked_criteria`；第 2 輪起只驗證 `r1` 清單是否修完與有無回歸（閘門警示除外）。
* **最後全綠基準（`last_green_tree`）**：每次測試全綠即記錄 `refs/codex-harness/<key>/p<N>-last-green`，升階時另記 `p<N>-promoted`；`promote --manual` 供擁有人條件升階。

## 2. 第一步：零額度離線自檢（不呼叫任何雲端模型）

先在臨時目錄驗證環境與 Harness 本身（全程使用假 Codex CLI，零模型額度消耗）：

```bash
mkdir -p ~/tmp/harness-selftest
git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/harness-selftest
cd ~/tmp/harness-selftest
bash -n .auto_dev/verify.sh
python3 -m unittest discover -s .auto_dev/tests -v
```

預期 **52 項回歸測試全部 `ok`**，最後一行是 `OK`，約需 1–2 分鐘（其中幾項刻意等待逾時）。涵蓋範圍：

* 沿用的 10 項：兩期升階、紅燈熔斷、CLI 呼叫上限、Stop Hook 有限預算、`promote --manual`、`r2+` Delta-Only、自動勾選、綠燈達上限升階與預設暫停、自相矛盾的 `approve` 拒絕。
* v1.2.3 新增的 25 項：Builder 改動受保護檔案、`pin`、前期測試警示、在工作區外執行可信副本、`TASKS.md` 解析規則、同路徑殘留 state、repo 搬移與 `adopt`、`recover`、CLI／測試／Stop Hook 逾時、預算預設值、Python 3.9 相容性、Stop Hook 只作用於 Builder、`export-ignore` 無法藏測試、同模板 clone 不誤判搬移、後續 Phase 看到已勾選的 `TASKS.md` 等。
* v1.3 新增的 8 項：各角色的模型與 sandbox、計畫把關的修正條款會傳給 Builder、關閉把關、舊設定沿用既有角色、規劃步驟暫停後不重複付費、連續驗證失敗升級給 advisor、終審退修走顧問修補、終審退修但顧問次數用完時暫停。
* v1.3 發布前補強的 9 項：綠燈達上限自動升階也要通過終審、終審意見在續跑後仍交給 advisor reviewer、終審暫停後工作樹被改會重新驗證、新角色設定在啟動時驗證、v1.2.3 設定與 state 可直接續跑、CLI 結果檔缺少時只讀 stdout、所有輸出 schema 符合嚴格模式等。

## 3. 第二步：用 Sample Project 做端對端實戰測試

建議在套用到正式專案之前，先用下面這個 **2 階段小型 Python CLI 待辦清單（`todo_cli`）** 做一次低額度真實演練，驗證真實 Codex CLI、Stop Hook、自動審核與 Phase 1 → Phase 2 自動升階。

### 3.1 建立 Sample Project 並初始化 Git

`master` 只放乾淨基準，自動開發在 `feat/auto-dev` 進行（與 `harness.json` 的 `branch` 一致）：

```bash
mkdir -p ~/src/sample-todo-autodev
git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/harness-src
git -C ~/tmp/harness-src archive HEAD | tar -xf - -C ~/src/sample-todo-autodev
cd ~/src/sample-todo-autodev
git init -b master
```

### 3.2 寫入 Sample Project 的 `docs/SPEC.md`、`TASKS.md` 與 `harness.json`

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

`harness.json` 一定要在**第一次 `run` 之前**寫好並提交：首次 `run` 會把它連同 `.auto_dev/`、`.codex/` 釘選為受保護基準，之後再改就必須 `pin`（見 5）。

### 3.3 提交乾淨基準並開出自動開發分支

```bash
git add -A
git commit -m "Bootstrap sample-todo-autodev harness"
git checkout -b feat/auto-dev
git status -sb
```

### 3.4 確認 ChatGPT 訂閱登入並信任 Stop Hook

```bash
unset OPENAI_API_KEY CODEX_API_KEY
codex -c 'forced_login_method="chatgpt"' login status
```

若未登入，執行 `codex -c 'forced_login_method="chatgpt"' login` 完成登入。接著從專案根目錄開一次互動 Codex CLI 信任專案與 Stop Hook：

```bash
codex -c 'forced_login_method="chatgpt"'
```

進入後確認信任工作目錄，輸入 `/hooks` 檢視並信任 `.codex/hooks.json`，確認後離開（`/exit` 或 `Ctrl+C`）。

### 3.5 啟動全自動開發與即時監控

在**第一個終端**檢查初始狀態並啟動：

```bash
cd ~/src/sample-todo-autodev
python3 -I .auto_dev/orchestrator.py status
```

```bash
python3 -I .auto_dev/orchestrator.py run
```

`status` 若顯示 `state_problem`（例如你曾在同一路徑跑過一次後刪掉重建），先執行 `python3 -I .auto_dev/orchestrator.py reset --yes` 把舊 state 封存再 `run`。

在**第二個終端**即時監看最新一次呼叫的輸出。CLI 執行中，stdout 與 stderr 分別即時寫入該次呼叫目錄下的 `cli.stdout.log` 與 `cli.stderr.log`；呼叫結束後另寫一份 v1.2.2 格式的 `cli.log`（stdout、`--- STDERR ---`、stderr）。唯讀，`Ctrl+C` 不影響主程序：

```bash
STATE_DIR=$(cd ~/src/sample-todo-autodev && python3 -I .auto_dev/orchestrator.py status | python3 -c 'import json,sys; print(json.load(sys.stdin)["state_dir"])')
```

```bash
while true; do d=$(ls -td "$STATE_DIR"/p*-*/ 2>/dev/null | head -n 1); clear; echo "=== $d ==="; if [ -n "$d" ]; then echo "--- stdout ---"; tail -n 15 "$d/cli.stdout.log" 2>/dev/null; echo "--- stderr ---"; tail -n 20 "$d/cli.stderr.log" 2>/dev/null; fi; sleep 2; done
```

這個迴圈在 macOS 與 Linux 都能用，角色切換時會自動跟到最新一次呼叫（macOS 預設沒有 `watch`）。

### 3.6 驗收 Sample Project 成果

當第一個終端印出 `All configured phases completed.` 時，驗收實際成品：

```bash
cd ~/src/sample-todo-autodev
python3 -I .auto_dev/orchestrator.py status
.auto_dev/verify.sh 2 --checklist
python3 todo_cli.py --db /tmp/demo-todo.json add "Buy coffee"
python3 todo_cli.py --db /tmp/demo-todo.json add "Ship harness"
python3 todo_cli.py --db /tmp/demo-todo.json done 1
python3 todo_cli.py --db /tmp/demo-todo.json summary
git status -sb
```

`summary` 應輸出 `{"total": 2, "done": 1, "pending": 1}`，且 `.auto_dev/verify.sh 2 --checklist` 退出碼為 0。

### 3.7 審閱自動開發的結果（不要只看「全部完成」）

Harness 不會 commit，成果都留在 `feat/auto-dev` 的工作樹。正式提交前檢查這四件事：

1. **閘門沒被動過**：下面的指令應該沒有輸出（v1.2.3 執行中會擋下這類改動，這是事後的雙重確認）。

   ```bash
   git diff master -- harness.json .auto_dev .codex
   ```

2. **每期是怎麼升階的**：`policy` 應該是 `reviewer-approved` 或 `advisor_reviewer-approved`，最後一期是 `...-approved+advisor-final` 或 `auto-accept-on-green-cap+advisor-final`（代表通過終審）；出現 `auto-accept-on-green-cap` 或 `owner-manual-accept:*` 的期別要特別留意。`plan-approve`／`plan-revise` 是計畫把關的紀錄，`plan-revise` 的 `amendments` 是 advisor 要求的修正。

   ```bash
   python3 -I -c 'import json,sys; [print(h.get("phase"), h.get("decision"), h.get("policy", "")) for h in json.load(open(sys.argv[1]))["history"]]' "$STATE_DIR/state.json"
   ```

3. **審查收據裡的警示**：`$STATE_DIR/p<N>-r<round>-*.json` 的 `gate_warnings` 若非空，代表該期改過前期測試、規格書或 `TASKS.md` 文字，請確認改動合理。
4. **測試是否真的覆蓋規格**：當期測試是 Builder 自己寫的，請人工抽讀 `tests/phase_*` 是否對應 `docs/SPEC.md` 的每一條驗收條款。

## 4. 第三步：套用到其他任何正式專案

### 4.1 不同語言的 `harness.json` 測試指令範例

| 專案類型 | `test_cmd` 範例 | `test_paths` 範例 |
| ----- | ----- | ----- |
| Python（`pytest`） | `pytest tests/phase_01 -q` | `["tests/phase_01"]` |
| Go 後端 | `go test ./internal/core/... -count=1` | `["internal/core/core_test.go"]` |
| Node / TypeScript | `npm test -- --run tests/phase1` | `["tests/phase1"]` |
| Swift / iOS（macOS） | `swift test --filter Phase1Tests` | `["Tests/Phase1Tests"]` |
| Rust | `cargo test phase1` | `["tests/phase1.rs"]` |

* 隔離驗證是把候選樹用 `git checkout-index` 完整寫到臨時目錄執行，**只含已追蹤的檔案，不含 `.gitignore` 掉的檔案**（例如 `node_modules/`、建置快取）。需要安裝相依的專案，請把安裝步驟寫進 `test_cmd`（例如 `npm ci && npm test -- --run tests/phase1`），並據此調高 `test_timeout_seconds`。
* `test_timeout_seconds` 是**單次驗證**的上限，`--all-suites` 會把 1 到 N 期的測試全部跑在同一次裡，後面的期別要留足時間。

### 4.2 `TASKS.md` 撰寫守則與勾選規則

**歸屬規則（v1.2.3）**

* 一期的範圍從 `Phase <數字>` 開頭的標題（`#` 到 `######` 皆可，例如 `## Phase 1 — Core`）開始，到下一個**同級或更高級**的標題結束，不論標題文字；更深層的子標題（如 `### Notes`）仍屬於該期。
* 範圍內任何縮排、任何清單符號（`-`、`*`、`+`、`1.`）的核取方塊都算該期項目，測試全綠時一併自動勾選。
* `## Hardening`、`## Backlog` 等非 Phase 區段，以及程式碼區塊內的核取方塊，不屬於任何一期，不會被自動勾選，也不會擋住升階。
* 標題中的數字必須與 `harness.json` 的 `id` 一致。

**防止無限深挖邊界**

* **每期控制在 2–4 個具體可測的核取項**：單期過大容易撞 Stop Hook，拆細期數成功率更高。
* **禁止開放式空白支票字眼**：不要寫「處理所有部分失敗與邊界異常」，改為明確枚舉（例如「覆蓋這 4 種異常：SSH 不可達、錯誤出口 IP、中斷 clone、活躍 lease 停機」），枚舉項全綠即明確封頂。
* **明確區分 Blocker 與 Hardening**：需要實機或外部憑證的項目放到獨立的 `## Hardening (pending)` 區段，或在 `docs/SPEC.md` 標明為 `pending`；離線開發階段只擋主流程失敗、既有測試回歸與明確安全紅線。

### 4.3 閘門保護的設定建議

* **每期都填 `test_paths`**：升階後這些路徑即視為凍結，後續 Phase 若改動會標示給 Reviewer 並阻擋自動升階。沒填就沒有這層警示。
* **設定先定案再啟動**：首次 `run` 時釘選的基準包含 `harness.json`、`.auto_dev/`、`.codex/`。調整預算優先用環境變數（見 5.2），不需要 `pin`。
* **需要更強隔離時**：repo 內的 `.auto_dev/orchestrator.py` 本身位於 Builder 可寫的工作區。可把 `.auto_dev/` 複製到工作區外，在 repo 根目錄執行 `python3 -I /可信路徑/.auto_dev/orchestrator.py run`。這份副本不受 Builder 影響；repo 內的 `.auto_dev/` 仍會與基準比對，所以副本請保持與 repo 內相同的版本。

## 5. 日常維運、熔斷恢復與故障排除

### 5.1 狀況訊息與處置

| 狀況訊息 | 原因 | 建議處置 |
| ----- | ----- | ----- |
| `Paused: Reached max advisor attempts (N)` | 該 Phase 顧問退修達上限，且測試未全綠、`auto_accept_on_green_cap` 關閉，或有閘門警示（會先印出 `Not auto-accepting Phase N`）。 | 先跑 `.auto_dev/verify.sh <phase> --suite-only`，並查看 `$STATE_DIR/p<phase>-advisor-triage-*.json`；確認方向後用 `AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto_dev/orchestrator.py resume` 多給 3 輪。 |
| `Paused: Reached max CLI calls (N)` | 該 Phase 總模型呼叫數達上限。 | 檢查 `$STATE_DIR` 最新審核收據確認沒有無意義重審；確認有進展再用 `AUTO_DEV_MAX_PHASE_CLI_CALLS=30 python3 -I .auto_dev/orchestrator.py resume` 續跑。 |
| `Paused: Protected harness files differ from the pinned baseline` | `harness.json`、`.auto_dev/` 或 `.codex/` 與基準不同；訊息會列出每個檔案（`A` 新增、`M` 修改、`D` 刪除）。 | **Builder 改的**：刪除 `A` 的檔案，其餘照訊息執行 `git restore --source=<baseline> --worktree -- <path>`，再 `resume`。**你自己改的**：`python3 -I .auto_dev/orchestrator.py pin "原因"` 接受新版本，再 `resume`。 |
| `Paused: <role> CLI exited N` | Codex CLI 非零退出（額度、網路、登入等）。 | 查看訊息中的 `cli.log`，排除原因後直接 `resume`；顧問修補中途失敗也會自動重跑同一次修補。 |
| `Paused: <role> CLI timed out after Ns` | 超過 `cli_timeout_seconds`，整個行程群組已終止。 | 查看 `cli.log` 判斷是卡住還是單純太慢；後者用 `AUTO_DEV_CLI_TIMEOUT=3600 python3 -I .auto_dev/orchestrator.py resume`。 |
| 審查回饋或 `feedback` 出現 `Verification timed out after Ns` | 單次驗證超過 `test_timeout_seconds`，視為驗證失敗並回饋給 Builder。 | 測試本身卡住要修測試；只是需要更久則用 `AUTO_DEV_TEST_TIMEOUT=1800` 續跑（改 `harness.json` 需要 `pin`）。 |
| `Paused: Advisor repair outcome unknown` | orchestrator 本身在顧問修補中途被中斷（`Ctrl+C`、當機、斷電）。 | 先跑 `.auto_dev/verify.sh <phase> --all-suites` 看工作樹狀態。要重跑修補：`recover --retry`；要把目前工作樹當成修補結果直接驗證審查：`recover --verify`；之後 `resume`。 |
| `Paused: Final advisor review requested changes, but the advisor attempts … are used up` | 終審要求修改，但最後一期的顧問次數已用完。 | 查看 `$STATE_DIR/final-review-*.json` 的意見。同意就用 `AUTO_DEV_MAX_ADVISOR_ATTEMPTS=<更大的數字> python3 -I .auto_dev/orchestrator.py resume` 讓 advisor 分診修補；判斷不需要修就用 `promote --manual` 接受。 |
| `Phase N: isolated verification failed 2 times in a row; handing off to the advisor.` | 隔離驗證連續失敗達 `max_verify_failures`，轉交 advisor 分診（不是錯誤）。 | 無須處理；若想多給 Builder 幾次自行修正的機會，調高 `AUTO_DEV_MAX_VERIFY_FAILURES`（`0` 為停用）。 |
| `Paused: Advisor stopped: …` | 顧問分診判定應停止（例如規格矛盾）。 | 修正規格或 `TASKS.md` 後用 `recover --retry` 重新分診，或用 `promote --manual` 接受本期。 |
| `Error: State … does not belong to this repository` | 此路徑留有另一個 repo 的 state（例如刪掉重建）。 | `python3 -I .auto_dev/orchestrator.py reset --yes`，舊 state 會封存到 `$STATE_DIR/archive/<時間>/`，不會刪除。 |
| `Error: No state exists for this path, but … holds state for this repository` | repo 搬移或改名，state 仍記在舊路徑下。 | 要接續：`python3 -I .auto_dev/orchestrator.py adopt <訊息中的 state_dir>`；要另起一輪：`run --fresh`。 |
| `Interrupted: child processes were terminated` | 你按了 `Ctrl+C` 或送出終止信號，所有子行程已一併終止。 | 先看 `status`；一般情況直接 `resume`，若停在 `advisor_build_in_flight` 照上面處理。 |
| 某輪修補把原本會過的舊測試改壞 | 後續修改引入回歸。 | 用 `status` 的 `last_green_tree` 執行 `git diff <last_green_tree>` 對照，或還原至 `refs/codex-harness/<key>/p<phase>-last-green`（前一期升階時的樹在 `p<phase>-promoted`）。 |
| 離線測試全過、僅剩非關鍵意見想先升階 | 擁有人決定以條件批准進入下階段。 | `python3 -I .auto_dev/orchestrator.py promote --manual "原因說明"`：自動跑累積測試、補勾 `TASKS.md`、寫入審計收據並推進至下一 Phase；有閘門警示會印出但不阻擋。執行中的 `run` 持有鎖時會拒絕。 |

`recover`、`pin`、`reset`、`adopt`、`promote --manual` 都會取得獨佔鎖並在 `state.json` 的 `history` 寫入審計紀錄。

### 5.2 環境變數覆寫

環境變數只影響該次執行，不必改 `harness.json`，也就不需要 `pin`：

| 環境變數 | 對應設定 | 預設 |
| ----- | ----- | ----- |
| `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` | `max_advisor_attempts` | 5 |
| `AUTO_DEV_MAX_PHASE_CLI_CALLS` | `max_phase_cli_calls` | 20 |
| `AUTO_DEV_MAX_REVIEW_ROUNDS` | `max_review_rounds` | 2 |
| `AUTO_DEV_MAX_VERIFY_FAILURES` | `max_verify_failures`（`0` 停用） | 2 |
| `AUTO_DEV_MAX_HOOK_BLOCKS` | `max_hook_blocks` | 3 |
| `AUTO_DEV_CLI_TIMEOUT` | `cli_timeout_seconds` | 1800 |
| `AUTO_DEV_TEST_TIMEOUT` | `test_timeout_seconds` | 900 |
| `AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP` | `auto_accept_on_green_cap`（`1` 開、`0` 關） | 關 |
| `CODEX_HARNESS_STATE_ROOT` | state 根目錄 | `~/.local/state/codex-autodev-harness` |
| `CODEX_CLI_BIN` | Codex CLI 執行檔 | `codex` |

### 5.3 從 v1.2.3 升級到 v1.3

1. 用 v1.3 的 `.auto_dev/`、`.codex/` 覆蓋專案內的同名目錄。`harness.json` 可以不改（新角色會沿用既有設定、兩道把關預設開啟）；要照 v1.3 的分工就補上 `planner`、`advisor_plan`、`advisor_final`，把 `reviewer` 的 `effort` 改成 `high`，並視需要加入 `max_verify_failures` 與 `advisor_gates`。
2. **進行中的 run**：受保護檔案已經改變，`resume` 會暫停並列出差異。確認差異只來自這次升級後，執行 `python3 -I .auto_dev/orchestrator.py pin "upgrade to v1.3"` 再 `resume`。已經有計畫的那一期會沿用舊計畫，下一期起才走新的規劃流程。
3. 新增的呼叫計入 `max_phase_cli_calls`，舊設定若把它設得很緊（例如 10 以下），請一併調高。

### 5.4 從 v1.2.2 升級

1. 用 v1.2.3 的 `.auto_dev/`、`.codex/` 覆蓋專案內的同名目錄，並在 `harness.json` 補上 `test_timeout_seconds` 與各期的 `test_paths`。
2. 已在進行中的 v1.2.2 state 可直接 `resume`：第一次載入時會印出 `Pinned the harness baseline for a state created by an older harness version.`，以當下的檔案作為基準。因此**升級前請先確認工作樹中的 harness 檔案沒被 Builder 改過**（`git diff master -- harness.json .auto_dev .codex`）。
3. 若之前依舊版指南手改過 `state.json` 的 `stage`，之後請改用 `recover`。

### 5.5 安全操作守則

* 執行過程中**不要手動 commit、rebase 或切換分支**；檢視進度只用 `git status`、`git diff` 與 `orchestrator.py status`。
* **不要手動刪除 `run.lock` 或直接覆寫 `state.json`**；需要改變狀態時用 `recover`、`reset`、`adopt`、`pin`、`promote --manual`。
* 此 Harness **不會替你 `git commit` 或 `git push`**；全部 Phase 完成後，由擁有人依 3.7 審閱、跑完實機測試再提交並推送。

### 5.6 已知限制

* 當期測試仍由 Builder 撰寫，覆蓋是否足夠只由 Reviewer 判斷；`test_paths` 只保護已升階各期的測試。
* repo 內的 `orchestrator.py` 位於 Builder 可寫範圍：執行中的 orchestrator 會在每次 Builder 結束後立刻偵測改動，但若偵測到後未還原就重新啟動，跑的就是被改過的程式。需要時改用 4.3 的工作區外可信副本。
* 實證過的組合是 v1.2.2 + 真實 Codex CLI，在 macOS 上 UTM VM 內的 Linux 執行。v1.2.3 起只用假 CLI 驗證過（Linux），與真實 CLI 的互動請依 5.7 驗收；直接在 macOS 主機上執行則從未驗證。

### 5.7 真實 Codex CLI 驗收清單

逐步操作、可直接複製的檢查指令與結果回報表見 [`HARNESS_VM_TEST_GUIDE.md`](HARNESS_VM_TEST_GUIDE.md)。

v1.2.2 已在 macOS 上 UTM VM 內的 Linux，搭配真實 Codex CLI 實測成功，這是目前唯一實證過的組合。v1.2.3 之後的版本只用假 CLI 測過，第一次在 VM 跑 Sample Project 時請逐項確認：

1. **每次呼叫都有寫出結果檔**：`$STATE_DIR/p*-*/result.txt` 對每個角色的呼叫都存在。如果某些呼叫沒有，代表走了「改讀 stdout」的備援路徑；請檢查該次的 `cli.stdout.log` 是否只有模型的回答。
2. **`cli.log` 格式與 v1.2.2 相同**：stdout、`--- STDERR ---`、stderr。
3. **Stop Hook 只作用於 Builder**：`$STATE_DIR/hook-receipts/stop-*.json` 的 run id 只對應 Builder 的呼叫（16 個字元的 id），唯讀角色沒有收據，也沒有被阻擋。
4. **Ctrl+C 能乾淨停止**：在 CLI 呼叫進行中按 `Ctrl+C`，`codex` 行程會結束（`ps` 看不到殘留），`status` 正常，之後 `resume` 能接著跑。
5. **逾時**：可選。用 `AUTO_DEV_CLI_TIMEOUT=60` 跑一次，確認逾時後是 `Paused: … timed out`，且沒有殘留的 `codex` 行程。
6. **隔離驗證**：`--all-suites` 在臨時目錄中能找到並執行所有測試（輸出中的測試數量與在 repo 內直接跑一致）。

v1.3 另外確認：

7. **計畫把關回傳有效 JSON**：每期的 `$STATE_DIR/p<N>-plan-advisor.json` 存在，`decision` 是 `approve` 或 `revise`，沒有出現 `Invalid decision receipt` 暫停。
8. **終審回傳有效 JSON**：`$STATE_DIR/final-review-*.json` 存在，最後一期的 policy 帶 `+advisor-final`。
9. **呼叫次數在預算內**：每期實際呼叫次數（`status` 的 `phase_cli_calls`，或 `$STATE_DIR` 下該期的 `p<N>-*` 目錄數）沒有超過 `max_phase_cli_calls`。一切順利時每期 5 次，最後一期另加 1 次終審。
10. **唯讀角色真的沒有寫入**：調查、計畫、把關、審查、終審之後 `git status` 沒有新的改動；只有 Builder 的呼叫會改檔。
