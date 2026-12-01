# Codex AutoDev Harness

繁體中文 | [English](README.en.md)

用官方 **Codex CLI** 全自動開發軟體的外層 harness：你寫好規格（`docs/SPEC.md`）和分期任務清單（`TASKS.md`），它就一期一期地規劃、實作、測試、審查並升階，直到全部完成。harness 與語言無關，Python、Go、TypeScript、Swift、Rust 都能用，只要每期能用一行指令跑測試。

**設計重點：便宜的模型做大部分工作，最強的模型只做決策。**

| 角色 | 預設模型 | 做什麼 |
| --- | --- | --- |
| `coordinator` | `gpt-6-luna` low | 調查 repo，整理背景筆記（不寫計畫） |
| `planner` | `gpt-6.2-sol` medium | 寫本期的實作計畫 |
| `builder` | `gpt-6.2-sol` medium | 寫程式與測試，**唯一能修改檔案的角色** |
| `reviewer` | `gpt-6.2-sol` high | 審查每期成果 |
| `advisor_*` | `gpt-6.2-astra` | 只在三個時刻出場、永遠不寫程式：**計畫定案前把關**、**重複出錯時分診**、**全部完成前終審** |

這三個時刻由程式強制觸發，不靠模型自己判斷何時該求助。

其他防線：

- **測試由 harness 自己驗**：每個候選版本都在臨時目錄獨立跑全部累積測試，不採信模型「我測過了」的說法。
- **閘門檔案受保護**：`harness.json`、`.auto_dev/`、`.codex/` 一旦被改動就暫停，Builder 無法靠改測試指令過關。
- **不會燒光額度**：每期有 CLI 呼叫次數與修補次數上限，達到就暫停等你決定。
- **隨時可中斷、可續跑**：狀態存在 repo 外，`Ctrl+C`、當機、重開機後都能接著跑，已完成的步驟不重複付費。

## 需求

- macOS 或 Linux、Python 3.9 以上、Git
- 官方 [Codex CLI](https://github.com/openai/codex)，以 ChatGPT 訂閱登入

> 已驗證的組合：macOS 上 UTM VM 內的 Linux，搭配 Codex CLI v0.172.0，跑完內建的兩期範例專案。尚未在大型專案或 macOS 主機上直接驗證，詳見[驗證狀態](#驗證狀態)。

## 快速上手

### 1. 建立專案

```bash
git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/codex-autodev-harness
mkdir -p ~/src/my-project && git -C ~/tmp/codex-autodev-harness archive HEAD | tar -xf - -C ~/src/my-project
cd ~/src/my-project && git init -b master
```

匯出的只有 harness 本身與三個範本檔（`docs/SPEC.md`、`TASKS.md`、`harness.json`），本 README 與說明文件不會帶進你的專案。`.auto_dev/LICENSE` 請保留（MIT 授權要求）。

### 2. 寫規格、任務清單與設定

- **`docs/SPEC.md`**：要做什麼、驗收標準。
- **`TASKS.md`**：用 `## Phase 1`、`## Phase 2`… 分期，每期列 2–4 個具體可測的核取項（`- [ ]`）。不用自己打勾，測試全過時 harness 會自動勾選。
- **`harness.json`**：在範本裡至少改專案名稱，以及每期的測試指令（以下只列出要改的欄位）：

```json
{
  "project_name": "my-project",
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

```bash
codex -c 'forced_login_method="chatgpt"'
```

進入 Codex 後確認信任工作目錄，輸入 `/hooks` 信任 `.codex/hooks.json`，然後 `/exit`。Stop Hook 會在 Builder 想結束時先跑當期測試，沒過就請它繼續修。

### 5. 開始自動開發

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

**第一次使用建議**：先照[使用指南第 3 節](docs/HARNESS_GUIDE.md)跑內建的兩期待辦清單範例，約 15–30 分鐘、十幾次 Codex 呼叫，就能確認你的環境可用。

## 常用指令

都在專案根目錄執行：`python3 -I .auto_dev/orchestrator.py <指令>`。

| 指令 | 用途 |
| --- | --- |
| `status` | 目前的期別、階段、呼叫次數與 state 目錄 |
| `run` / `resume` | 開始，或從上次停下的地方接著跑 |
| `pin "<原因>"` | 你自己改了 `harness.json`、`.auto_dev/` 或 `.codex/` 後，接受新版本 |
| `promote --manual "<原因>"` | 測試全過、你決定直接接受當期並進入下一期 |
| `recover --retry` / `recover --verify` | 從「修補結果未知」或「顧問建議停止」的狀態繼續 |
| `reset --yes` | 封存此路徑的 state（不刪除），下次從第一期重新開始 |
| `adopt <舊 state 目錄>` | repo 搬家或改名後，接手原本的進度 |

調整上限不必改 `harness.json`，用環境變數即可，例如：

```bash
AUTO_DEV_MAX_PHASE_CLI_CALLS=30 AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto_dev/orchestrator.py resume
```

## 暫停時怎麼辦

| 訊息 | 處置 |
| --- | --- |
| `Reached max CLI calls (N)` | 該期呼叫次數用完。看最新的審查收據確認有進展，再用 `AUTO_DEV_MAX_PHASE_CLI_CALLS` 調高後 `resume` |
| `Reached max advisor attempts (N)` | 顧問修補次數用完。先跑 `.auto_dev/verify.sh <期別> --suite-only` 看測試狀態，再決定調高 `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` 或 `promote --manual` |
| `Protected harness files differ ...` | 閘門檔案被改了。Builder 改的就照訊息還原；你自己改的就 `pin` |
| `<role> CLI exited N` / `timed out` | Codex 本身出錯（額度、網路、登入）。看訊息裡的 `cli.log`，排除後 `resume` |

完整的訊息與處置表見[使用指南第 5 節](docs/HARNESS_GUIDE.md)。

## 驗證狀態

- **自檢**：`python3 -m unittest discover -s .auto_dev/tests`，52 項，用假 Codex CLI 驗證狀態機、預算、閘門保護、逾時與續跑，不消耗額度。
- **真實 Codex CLI**：在 macOS 上 UTM VM 內的 Linux、Codex CLI v0.172.0 跑完兩期範例專案；計畫把關、終審（包含一次終審退修與修補）、Stop Hook、`Ctrl+C` 後續跑都已實測。驗收步驟見 [VM 測試指南](docs/HARNESS_VM_TEST_GUIDE.md)。
- **尚未實測**：大型或非 Python 專案、超過兩期的專案、重複出錯時的 advisor 分診、直接在 macOS 主機上執行。

## 文件

- [使用指南](docs/HARNESS_GUIDE.md)：完整的設定、範例專案、維運與故障排除
- [VM 測試指南](docs/HARNESS_VM_TEST_GUIDE.md)：用真實 Codex CLI 驗收 harness 的步驟
- [變更紀錄](docs/CHANGELOG.md)，以及 [v1.3](docs/CHANGES-v1.3.md)、[v1.2.3](docs/CHANGES-v1.2.3.md) 的完整改動報告

## 授權

以 [MIT License](LICENSE) 釋出。
