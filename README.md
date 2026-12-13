# Codex AutoDev Harness

繁體中文 | [English](README.en.md)

用官方 **Codex CLI** 全自動開發軟體的外層 harness：你寫好規格（`docs/SPEC.md`）和分期任務清單（`TASKS.md`），它就一期一期地規劃、實作、測試、審查並升階，直到全部完成。harness 與語言無關，Python、Go、TypeScript、Swift、Rust 都能用，只要每期能用一行指令跑測試。

**v1.5.1（2026-12-14）**。新範本啟用 10 個角色的動態派工，按每期任務、風險和執行結果選模型。4 個唯讀顧問角色使用 GPT-6.3 Astra。舊專案若沒有 `routing` 或設定 `"enabled": false`，仍按角色使用固定模型。

| 角色 | 新範本常見安排 | 做什麼 |
| --- | --- | --- |
| `coordinator` | `gpt-6-luna` low → Sol medium → Astra high | 調查 repo，必要時逐級深入 |
| `researcher`（選用） | Luna medium | 查閱獲准的官方來源 |
| `log_summary`（按需） | Luna low | 摘要較長的失敗紀錄，每期最多一次 |
| `planner` | `gpt-6.2-sol` medium，判定高風險時用 Astra | 寫本期的實作計畫 |
| `builder` | Sol 或 Astra | 實作與修補，**唯一可寫入工作區的模型角色** |
| `reviewer` | `gpt-6.2-sol` high | 審查每期成果 |
| `advisor_plan` | `gpt-6.3-astra` high | 實作前把關計畫 |
| `advisor_triage` | `gpt-6.3-astra` high | 失敗時分診並指定修補方向 |
| `advisor_reviewer` | `gpt-6.3-astra` medium | 複審顧問指定的修補 |
| `advisor_final` | `gpt-6.3-astra` high | 完成前終審整體成果 |

新範本的一般功能首輪用 Sol medium，修錯及首次退修用 Sol high。高風險或反覆失敗的程式修改由 Astra xhigh 實作。

設定 `task_type=docs` 時，用 `doc_paths` 逐一列出允許編輯的 Markdown 檔案，並將 `models.builder` 設為 Sol。首輪用 Sol medium，所有修補用 Sol high，均在隔離的 Git 工作樹進行。列出的檔名如 `ENGINE_ARCHITECTURE.md` 或 `login.md` 不會因關鍵字觸發升級。其他風險訊號仍可讓調查與規劃升級。

唯讀調查、規劃、審查、顧問及摘要回覆空白或格式錯誤時，會附上原始驗證錯誤重試一次，仍計入本期預算。JSON 角色兩次都使用 `--output-schema`。Builder 與網頁研究不適用此重試。唯讀 CLI 子程序在未設定 `GOCACHE` 時預設使用 `/tmp/go-build`。

**Builder 最低使用 Sol**，包括並行分片、重試和舊版固定模式。動態派工會檢查 `models.builder`、`models.advisor_plan` 和 `models.advisor_triage`，固定模式只檢查 `models.builder`。若指定 Luna、Terra 或未知模型家族，`routes` 和執行前檢查都會報錯，不會自動替換或降級。

網頁研究預設關閉。只有在該期設定 `web_research`，列明獲准公開的問題及官方網域，才安排 Luna 查證。詳見 [v1.5 派工與研究設定](docs/CHANGES-v1.5.md)。

其他防線：

- **測試由 harness 自己驗**：每個候選版本都在臨時目錄獨立跑全部累積測試，不採信模型「我測過了」的說法。
- **閘門檔案受保護**：`harness.json`、`.auto_dev/`、`.codex/` 一旦被改動就暫停，Builder 無法靠改測試指令過關。
- **並行實作**。設定 `builders`，把首輪工作分成 2–4 個路徑互斥的分片，各自在獨立的 Git 工作樹執行。
- **JSONL 用量追蹤**。`status` 按角色和模型彙總 `turn.completed` 事件中的 token 用量。
- **預算**。每期有 CLI 呼叫與修補次數上限，可另設 token 門檻。
- **續跑**。狀態保存在 repo 外。續跑時核對分支和 HEAD，升階前核對候選樹。每期至少要有一個有效的核取項。

## 需求

- macOS 或 Linux、Python 3.9 以上、Git
- 官方 [Codex CLI](https://github.com/openai/codex) 0.177.3+（`gpt-6.3-astra` 所需），以 ChatGPT 訂閱登入

## 快速上手

### 1. 建立專案

請使用新目錄，從 `v1.5.1` 發行標籤匯出範本。

```bash
git clone --branch v1.5.1 https://github.com/caydendevelop/codex-autodev-harness ~/tmp/codex-autodev-harness
mkdir -p ~/src
mkdir ~/src/my-project && git -C ~/tmp/codex-autodev-harness archive HEAD | tar -xf - -C ~/src/my-project
cd ~/src/my-project && git init -b master
```

請匯出到新目錄，保留 `.auto_dev/LICENSE`（MIT 授權要求）。匯出內容包括兩期的測試範本。**首次執行前，先把 `tests/phase_01/test_smoke.py` 和 `tests/phase_02/test_smoke.py` 的佔位測試換成實際驗收測試**，否則會刻意失敗。套用到既有專案時，先比對檔案並保留原有測試。

### 2. 寫規格、任務清單與設定

- **`docs/SPEC.md`**：要做什麼、驗收標準。
- **`TASKS.md`**：用 `## Phase 1`、`## Phase 2`… 分期，每期列 2–4 個具體可測的核取項（`- [ ]`）。不用自己打勾，測試全過時 harness 會自動勾選。
- 在 **`harness.json`** 範本修改專案名稱和各期測試指令。以下節錄保留預設派工設定。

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

其餘欄位（模型、預算、逾時）保留範本預設值即可。`test_paths` 是該期測試的位置：升階後即視為凍結，之後的期別若改動會被標示出來。其他語言的 `test_cmd` 範例見[使用指南 4.1](docs/HARNESS_GUIDE.md)。

### 3. 提交基準、開出開發分支

```bash
git add -A && git commit -m "Bootstrap with codex-autodev-harness"
git checkout -b feat/auto-dev
```

`harness.json` 要在第一次執行前定案：首次執行會把它連同 `.auto_dev/`、`.codex/` 釘選為受保護基準。之後要改，得用 `pin` 指令確認（見[常用指令](#常用指令)）。

### 4. 登入 Codex 並信任 Stop Hook

```bash
unset OPENAI_API_KEY CODEX_API_KEY
codex -c 'forced_login_method="chatgpt"' login
```

每個新專案都要先檢查 `.codex/hooks.json`，再從專案根目錄執行下列指令啟用 Stop Hook。

```bash
codex exec --trust
```

主工作樹的 Builder 結束前，Stop Hook 會跑當期測試，失敗時要求修正。並行分片與隔離文件編輯不啟用此 Hook。

### 5. 開始自動開發

先離線預覽各期派工。`routes` 不呼叫模型，實際派工可能隨調查與驗證結果調整。

```bash
python3 -I .auto_dev/orchestrator.py routes
```

確認後開始執行。

```bash
python3 -I .auto_dev/orchestrator.py run
```

畫面會逐一顯示呼叫的角色，例如 `Phase 1: planner · gpt-6.2-sol · medium`。全部完成時印出 `All configured phases completed.`；中途若印出 `Paused: ...`，代表它停下來等你判斷，見[暫停時怎麼辦](#暫停時怎麼辦)。

另開一個終端機，在專案根目錄即時監看最新一次呼叫的輸出：

```bash
STATE_DIR=$(python3 -I .auto_dev/orchestrator.py status | python3 -c 'import json,sys; print(json.load(sys.stdin)["state_dir"])')
```

```bash
while true; do d=$(ls -td "$STATE_DIR"/p*-*/ 2>/dev/null | head -n 1); clear; echo "=== $d ==="; if [ -n "$d" ]; then echo "--- stdout ---"; tail -n 15 "$d/cli.stdout.log" 2>/dev/null; echo "--- stderr ---"; tail -n 20 "$d/cli.stderr.log" 2>/dev/null; fi; sleep 2; done
```

### 6. 完成後審閱再提交

harness **不會替你 commit 或 push**。成果留在 `feat/auto-dev` 的工作樹，請先檢查：

```bash
git diff master -- harness.json .auto_dev .codex
```

這行應該沒有輸出（閘門檔案沒被動過）。接著抽讀 Builder 寫的測試是否真的對應規格，確認沒問題再自行提交與合併。完整的審閱清單見[使用指南 3.7](docs/HARNESS_GUIDE.md)。

首次使用可依[使用指南第 3 節](docs/HARNESS_GUIDE.md)試跑兩期的待辦清單範例。

## 常用指令

都在專案根目錄執行：`python3 -I .auto_dev/orchestrator.py <指令>`。

| 指令 | 用途 |
| --- | --- |
| `routes` | 離線預覽任務分類與模型安排 |
| `status` | 目前期別、階段、呼叫次數、`usage` 與 state 目錄 |
| `run` / `resume` | 開始，或從上次停下的地方接著跑 |
| `pin "<原因>"` | 你自己改了 `harness.json`、`.auto_dev/` 或 `.codex/` 後，接受新版本 |
| `promote --manual "<原因>"` | 測試全過、你決定直接接受當期並進入下一期 |
| `recover --retry` / `recover --verify` | `build_in_flight` 或 `advisor_build_in_flight` 中斷時，檢查工作樹後選重試或直接驗證，再 `resume`。`advisor_stopped` 只適用 `--retry` |
| `reset --yes` | 封存此路徑的 state（不刪除），下次從第一期重新開始 |
| `adopt <舊 state 目錄>` | repo 搬家或改名後，接手原本的進度 |

調整上限不必改 `harness.json`，用環境變數即可，例如：

```bash
AUTO_DEV_MAX_PHASE_CLI_CALLS=30 AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto_dev/orchestrator.py resume
```

`status` 的 `usage` 按角色、模型彙總本期輸入、輸出和快取。`budgets.max_phase_tokens` 預設 `0`（停用），可用 `AUTO_DEV_MAX_PHASE_TOKENS` 覆寫。上限在派工前檢查，單次或整批可超額。啟用後用量不明會暫停。停用或用量不明時 `remaining_tokens` 為 `null`。

並行工作樹共用 Git refs、停用 Stop Hook，整合後統一驗收，後續修補串行。多專案可用 `.auto_dev/queue_runner.py` 手動排隊，詳見[分工與佇列](docs/HARNESS_GUIDE.md#44-並行實作與專案佇列)。

## 暫停時怎麼辦

| 訊息 | 處置 |
| --- | --- |
| 無法使用 Astra 或非互動模式拒絕工具呼叫 | 用 `codex --version` 確認版本為 0.177.3+，再核對帳戶模型權限及專案內的 `orchestrator.py` 版本。v1.5.1 會自動為 `codex exec --json` 加上 `-c 'approval_policy="never"'`。 |
| 主工作樹的 Builder 沒有 Stop Hook 收據 | 在專案根目錄執行 `codex exec --trust`，再進入 Codex 用 `/hooks` 檢查 |
| `Reached max CLI calls (N)` | 該期呼叫次數用完。看最新的審查收據確認有進展，再用 `AUTO_DEV_MAX_PHASE_CLI_CALLS` 調高後 `resume` |
| `Reached max advisor attempts (N)` | 顧問修補次數用完。先跑 `.auto_dev/verify.sh <期別> --suite-only` 看測試狀態，再決定調高 `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` 或 `promote --manual` |
| `Protected harness files differ ...` | 閘門檔案被改了。Builder 改的就照訊息還原；你自己改的就 `pin` |
| `<role> CLI exited N` / `timed out` | 先檢查 `cli.log` 與 `status`。有未完成的寫入時按上表復原，其餘排除原因後 `resume` |

完整的訊息與處置表見[使用指南第 5 節](docs/HARNESS_GUIDE.md)。

## 驗證狀態

- **[2026-12-13 真實 VM 驗收](docs/CHANGES-v1.5.md#live-vm-acceptance-2026-12-13)**。v1.5.0 在 Ubuntu 24.04.5 ARM64 上使用 Codex CLI 0.177.3，以 Go、SQLite 和 HTML5 Canvas 完成四期 MMORPG 原型《漂流島 Online》。歷時 90 分鐘，38 次呼叫共用 31.47M tokens，提示快取命中率 94.3%。Go 套件 8/8 通過 `go test -race ./...`，雙客戶端瀏覽器試玩也通過。
- **離線自檢**。155/155 通過。執行 `python3 -IB -m unittest discover -s .auto_dev/tests -v` 使用假 CLI，不消耗模型額度。

## 文件

- [使用指南](docs/HARNESS_GUIDE.md)：完整的設定、範例專案、維運與故障排除
- [VM 測試指南](docs/HARNESS_VM_TEST_GUIDE.md)：用真實 Codex CLI 驗收 harness 的步驟
- [變更紀錄](docs/CHANGELOG.md)，以及 [v1.5](docs/CHANGES-v1.5.md)、[v1.3](docs/CHANGES-v1.3.md)、[v1.2.3](docs/CHANGES-v1.2.3.md) 的完整改動報告

## 授權

以 [MIT License](LICENSE) 釋出。
