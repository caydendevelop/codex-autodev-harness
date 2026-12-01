# Codex AutoDev Harness v1.2.2 → v1.2.3 改動報告

> 本報告寫於私人開發 repo，文中的 commit 雜湊、分支名稱（例如 `fix/v1.2.3-high-severity`、`v1.3-advisor-roles`、`dev`）與 repo 名稱都指那個開發 repo，在本公開 repo 中不存在。公開 repo 以單一初始 commit 收錄 v1.3 的最終內容。

> 第 1–8 節是送審時的原始報告；外部審閱第 1 輪的回饋與修正見第 9 節。
>
> 給外部審閱者（Gemini / GPT）：本報告說明 v1.2.3 修了什麼、為什麼這樣修、如何驗證，以及仍未解決的問題。完整程式碼差異：`git diff 04b76a0 fc2b574`（或另附的 `codex-harness-v1.2.3.patch`，`git format-patch` 格式，可用 `git am` 套用在 v1.2.2 上）。第 8 節列出希望你們重點挑戰的地方。

## 0. 基本資訊

| 項目 | 內容 |
| --- | --- |
| Repo | `caydendevelop/codex-cli-harness`（私有） |
| 基準 | `master` @ `04b76a0`：v1.2.2 zip 原封不動 |
| 改動 | 分支 `fix/v1.2.3-high-severity`：`cfccb82`（程式修正與測試）、`fc2b574`（使用指南） |
| 規模 | 8 個檔案，+1672 / −138 行 |
| 狀態 | 已於 2026-12-01 隨 v1.3 合併進 `master`（`069f6ba`），合併前在 UTM VM 用真實 Codex CLI 驗收 |
| 驗證環境 | Linux；Python 3.9.25、3.11.18、3.12.3、3.13.18；全程使用假 Codex CLI。實證過的組合是 v1.2.2 + 真實 Codex CLI（macOS 上 UTM VM 內的 Linux）；v1.2.3 尚未用真實 CLI 驗證（見第 10 節） |

| 檔案 | 改動 |
| --- | --- |
| `.auto_dev/orchestrator.py` | +693 / 大幅改寫 |
| `.auto_dev/tests/test_harness.py` | +567（自檢由 10 項增為 31 項） |
| `.auto_dev/verify.py` | +100（新的 `TASKS.md` 解析器） |
| `.codex/stop_gate.py` | +56（驗證逾時） |
| `harness.json` | 新增 `test_timeout_seconds`、各期 `test_paths` |
| `.gitignore` | 新增（`__pycache__/`、`*.pyc`） |
| `README.md` | 新功能、維運指令、勾選規則、已知限制、變更紀錄 |
| `docs/HARNESS_GUIDE.md` | 新增：v1.2.3 版接手指南 |

### Harness 架構速覽（給沒看過 v1.2.2 的審閱者）

- `orchestrator.py` 是外層狀態機，依序呼叫 Codex CLI 的五個角色：coordinator（規劃）、builder（實作，`--sandbox workspace-write`）、reviewer、advisor_triage、advisor_reviewer（三者皆 `read-only`）。
- 狀態流：`build → verify →（審查）→ 升階`；退修達 `max_review_rounds` 後進入 `handoff → advisor_triage → advisor_build → advisor_verify`。
- 每個候選都用 `git add -A` 加臨時 index 做成 tree 快照，再以 `git archive` 匯出到臨時目錄，跑該樹內的 `.auto_dev/verify.sh`。
- state 存在 repo 外的 `~/.local/state/codex-autodev-harness/<sha256(repo路徑)[:24]>/`，有 `flock` 獨佔鎖。
- `.codex/stop_gate.py` 是 Codex 的 Stop Hook：Builder 想結束時跑當期測試，失敗就阻擋，最多 `max_hook_blocks` 次。

## 1. 起因：v1.2.2 審閱發現的六項高嚴重度問題

每項都用假 Codex CLI 在臨時 repo 實際重現過：

| # | 問題 | 重現結果 |
| --- | --- | --- |
| 1 | 隔離驗證執行的是**候選樹自己的** `verify.sh` 與 `harness.json`，Builder 可改寫閘門 | 兩期測試全紅，假 Builder 把 `test_cmd` 改成 `true`，開啟 `auto_accept_on_green_cap` 後一路升階到 `completed` |
| 2 | 自動勾選（`orchestrator.auto_check_tasks`）與檢查（`verify.check_tasks`）用兩套不同規則解析 `TASKS.md` | (a) 縮排子項 `  - [ ]` 檢查會算、勾選不會勾 → 測試全綠仍在 build↔verify 空轉，燒滿 20 次 CLI 呼叫；(b) 非 Phase 標題不結束當期範圍 → `## Hardening`、`## Backlog` 的項目被誤勾 |
| 3 | state 只以 repo 路徑為 key，沒有驗證、沒有重置指令 | 同路徑刪掉重建 repo 後 `run`，零次模型呼叫就印出 `All configured phases completed.`，`TASKS.md` 全未勾 |
| 4 | `advisor_build` 期間 Builder CLI 任何失敗都把狀態永久留在 `advisor_build_in_flight` | CLI 非零退出一次後，`resume` 永遠回 `Advisor repair outcome unknown`，唯一出路是手改 `state.json` |
| 5 | 逾時處理 | `TimeoutExpired` 未捕捉直接 traceback、不寫 `cli.log`；`cli_timeout_seconds` 沒寫時套用通用預設 `5`（5 秒）；測試子程序沒有逾時 |
| 6 | 宣稱支援 Python 3.9+，但 `Path \| None` 註記在 3.9 直接 `TypeError` | 3.9 下連 `status` 都無法執行 |

## 2. 逐項修正

行號以 `fc2b574` 的檔案為準。

### 2.1 閘門完整性（問題 1）

**機制**

- `PROTECTED_PATHS = (".auto_dev", ".codex", "harness.json")`（`orchestrator.py:100`）。
- `init_state` 首次 `run` 時把當下的樹存為 `state["harness_baseline"]`，並寫入 ref `refs/codex-harness/<key>/harness-baseline`。
- `assert_harness_intact(state, tree)`（`:367`）用 `git diff-tree` 比對基準與候選樹在受保護路徑上的差異；有差異就 `raise Paused`，列出 `A/M/D <path>` 與還原指令。`__pycache__`、`*.pyc`、`*.pyo` 不算差異（`tree_changes`，`:282`）。
- 檢查點：
  1. `verify_isolated` 的第一行（`:526`），也就是**每一次**產生驗證結論之前，針對的正是即將被驗證的那棵樹，因此任何驗證結論都不可能來自被改寫過的驗證器。
  2. `run_loop` 開始時對工作樹檢查一次（`:669`）。
  3. Builder 結束後立刻檢查一次；在這之前先把 stage 存成下一階段，讓暫停後的 `resume` 不會重跑 Builder。
- `pin "<原因>"`（`:976`）：擁有人自己改了受保護檔案時，接受目前版本為新基準，並寫入審計紀錄（含差異清單）。
- Builder 提示詞新增 `BUILDER_GATE_RULE`（`:102`），明示不得修改受保護檔案、不得削弱前期測試。

**為什麼不直接用 orchestrator 自己那份驗證器？** 驗證器需要和被驗證的專案同版，而 repo 內的 `.auto_dev/` 才是那個版本。改成「候選樹的驗證器必須與釘選基準逐位元組相同」，等於在不改變執行位置的前提下，保證跑的就是基準版。

**載入順序的細節**：`verify` 模組改為延遲載入（`_LazyModule`，`:57`），第一次使用必定發生在啟動時的完整性檢查之後。這是測試抓到的：原本在 import 時就載入，Builder 改掉 `verify.py` 後重啟，被改過的程式會在檢查之前就先執行。`_load_sibling`（`:44`）直接從原始碼 `compile`，不讀 `.pyc`，所以殘留或被植入的 bytecode 不會被執行。

**前期測試與驗收條款的警示**（`gate_warnings`，`:384`）：比對本期起點（`previous_tree`）與候選樹：

- 已升階各期的 `test_paths` 有任何改動；
- `spec_file` 有改動；
- `TASKS.md` 在把所有核取方塊正規化為未勾後仍有差異（也就是文字被改，不只是勾選狀態）。

有警示時：審查提示詞加入 `GATE INTEGRITY WARNINGS` 區塊（明示 Round 2+ 也可據此阻擋）；審查收據記錄 `gate_warnings`；綠燈達上限自動升階**拒絕執行**並印出 `Not auto-accepting Phase N`；`promote --manual` 會印出警示但不阻擋（擁有人的決定）。

`test_paths` 是 `harness.json` 每期的新選填欄位，`validate_config`（`:230`）要求它是 repo 內的相對路徑。

### 2.2 單一 `TASKS.md` 解析器（問題 2）

`verify.py` 新增 `scan_tasks`（`:24`），自動勾選、檢查、正規化都走它：

- 一期從 `Phase <N>` 開頭的標題開始（`#` 到 `######`，最多 3 格前導空白），到下一個**同級或更高級**的標題結束，不論標題文字；更深的子標題仍屬於該期。
- 核取方塊：任何縮排、`-`/`*`/`+`/`1.`/`1)` 清單符號，`[ ]`、`[x]`、`[X]`（`CHECKBOX_RE`，`:20`）。
- 程式碼區塊（```` ``` ```` / `~~~`）內的核取方塊忽略。

公開函式：`checklist_counts`、`check_off_phase`、`normalize_checkboxes`。`orchestrator.auto_check_tasks` 改為呼叫 `verify.check_off_phase`，兩邊不可能再分歧。

### 2.3 state 與 repo 綁定（問題 3）

- `state_problem`（`:319`）：state 的 `base` commit 與 `previous_tree` 必須存在於此 repo；不符就拒絕執行，並提示 `reset --yes`。`status` 會顯示 `state_problem` 欄位。
- state 的 phase 不在 `harness.json` 中時也拒絕。
- 新 ref `state-previous-tree` 讓 state 依賴的樹不會被 `git gc` 清掉，避免誤判。
- `reset --yes`（`:989`）：把 state 目錄封存到 `<state_dir>/archive/<時間戳>-<隨機>/`，不刪除；沒加 `--yes` 只說明會做什麼。
- repo 搬移或改名時，`find_moved_state`（`:345`）會掃描其他 key 底下、歷史存在於此 repo 的 state，並拒絕自動另起一輪：
  - `adopt <舊 state_dir>`（`:1007`）：取得雙方的鎖後搬移 state 並寫審計紀錄；
  - `run --fresh`：明確另起一輪。
- state 新增 `harness_version`、`repo_path` 欄位。

### 2.4 可復原，不必手改 state（問題 4）

- Builder 呼叫拋出 `Paused` 或 `OrchestratorError`（CLI 非零退出、逾時、找不到執行檔）時，若是顧問修補，就把 stage 由 `advisor_build_in_flight` 改回 `advisor_build` 再拋出。理由：這時結果是**已知的**（修補沒有完成），重跑同一次修補是安全的。
- 只有 orchestrator 本身被中斷（`Ctrl+C`、當機）才會留在 `advisor_build_in_flight`，這時結果真的未知。新增 `recover`（`:955`）：
  - `--retry`：回到 `advisor_build`，重跑修補；
  - `--verify`：進入 `advisor_verify`，把目前工作樹當成修補結果；
  - 對 `advisor_stopped`，`--retry` 回到 `handoff` 重新分診（`--verify` 拒絕）。
  - 皆寫入審計紀錄（`from_stage`、`to_stage`、原因）。
- 分診的 `advisor_attempt` 改為**分診回覆成功後**才遞增，CLI 暫時性失敗不再消耗顧問次數。

### 2.5 逾時（問題 5）

- `run_bounded`（`:168`）取代 `subprocess.run`：
  - `start_new_session=True`，逾時或 orchestrator 被中斷時對整個行程群組送 SIGTERM，5 秒後 SIGKILL（`_kill_group`，`:153`）。
  - stdout 與 stderr 合併，直接寫入 `cli.log`，執行中即可 `tail`；不使用 pipe，因此不會被持有 pipe 的孫行程卡住。（第 10 節已改回分開寫入，並恢復 v1.2.2 的 `cli.log` 格式與只讀 stdout 的備援。）
- CLI 逾時改為 `Paused: <role> CLI timed out after Ns`，`cli.log` 保留。
- `DEFAULT_BUDGETS`（`:107`）為每個預算鍵各自提供預設值（`cli_timeout_seconds` 1800、`test_timeout_seconds` 900 等），不再共用 `5`；非整數、負值、逾時 < 1 會報錯。
- 新預算 `test_timeout_seconds`：套用在每次隔離驗證，以及 Stop Hook 內的驗證（經環境變數 `AUTO_DEV_TEST_TIMEOUT` 傳入，`stop_gate.run_verify`，`stop_gate.py:28`）。逾時的驗證視為失敗，原因回饋給 Builder。
- `main()` 把 SIGTERM、SIGHUP 轉成 `KeyboardInterrupt`，確保 orchestrator 被終止時也會清掉子行程群組，回傳碼 130。

### 2.6 Python 3.9（問題 6）

所有模組（含測試）加上 `from __future__ import annotations`；有一項測試用 `ast.parse(feature_version=(3, 9))` 檢查語法並確認這行存在。整套自檢在 Python 3.9.25 實際跑過。

## 3. 其他改動（不在六項內）

- `promote --manual` 改為取得獨佔鎖，不會再與執行中的 `run` 競爭。
- 移除 build 階段結束後多跑的一次累積測試。同一候選的累積測試由連跑三次降為兩次（`--all-suites` 一次、`--checklist` 一次）；`last_green_tree` 改在 verify 階段記錄。
- 升階時新增 ref `p<N>-promoted`。
- CLI 執行檔不存在時改為清楚的錯誤訊息，且不計入呼叫次數。
- `promote --manual` 的完成訊息不再假設 phase id 連續。
- 新增 `.gitignore`。
- 測試 fixture 複製模板時排除 `.git`。否則在這個 repo 內、不在 `feat/auto-dev` 分支時，自檢會全數失敗。

## 4. 行為變更（升級時需要知道）

| 變更 | 影響 |
| --- | --- |
| 首次 `run` 後再改 `harness.json`、`.auto_dev/`、`.codex/`，`resume` 會暫停 | 需要 `pin "<原因>"`；用環境變數調預算則不受影響 |
| 未設定 `cli_timeout_seconds` 時改為 1800 秒（原本實際是 5 秒） | 依賴舊行為的設定會變長 |
| 新增測試逾時（預設 900 秒，涵蓋單次驗證內所有累積期） | 測試很慢的專案需要調高 |
| ~~`cli.log` 格式改為 stdout 與 stderr 交錯合併~~（第 10 節已撤回：`cli.log` 恢復 v1.2.2 格式，另有即時的 `cli.stdout.log`、`cli.stderr.log`） | 無 |
| 新的 state 欄位：`harness_baseline`、`harness_version`、`repo_path` | v1.2.2 的 state 可直接續跑：第一次載入時以當下檔案自動釘選基準並印出提示 |
| 審查收據新增 `gate_warnings` | — |
| 內部 API：`verify_isolated` 新增 `state` 參數 | 只影響直接 import 的程式 |

## 5. 驗證

### 5.1 自檢（`python3 -m unittest discover -s .auto_dev/tests`）

31 項，在 Python 3.9 / 3.11 / 3.12 / 3.13 全過，每次約 50 秒（有幾項刻意等待逾時）。

**反向驗證**：把新的測試檔放到 v1.2.2 原始碼上跑，結果是 21 failures、3 errors。新增的 21 項中有 20 項會失敗；唯一通過的是 `test_bytecode_caches_inside_protected_dirs_are_not_tampering`，它是防止誤報的測試，在 v1.2.2 上本來就不會觸發。原有的 10 項在 v1.2.3 全部保留且通過。

新增測試與對應問題：

| 問題 | 測試 |
| --- | --- |
| 1 閘門 | `test_builder_changes_to_protected_files_pause_and_never_promote`（三種竄改：`test_cmd` 改 `true`、`verify.py` 改 `sys.exit(0)`、新增 `.codex/extra.py`；驗證暫停、不升階、不勾選、不還原就不能繼續、照訊息還原後可完成）<br>`test_orchestrator_can_run_from_a_trusted_copy_outside_the_workspace`<br>`test_owner_change_to_harness_config_requires_pin`<br>`test_bytecode_caches_inside_protected_dirs_are_not_tampering`<br>`test_earlier_phase_test_edits_are_flagged_to_the_reviewer`<br>`test_green_cap_auto_accept_refuses_when_earlier_tests_changed`<br>`test_manual_promote_respects_the_run_lock` |
| 2 解析 | `test_tasks_parser_scopes_checkboxes_to_their_phase`（巢狀、`*`、`1.`、子標題、程式碼區塊、Hardening／Backlog 區段）<br>`test_nested_items_and_non_phase_sections_do_not_stall_or_get_ticked`（端對端：每期恰好 3 次呼叫，沒有空轉） |
| 3 state | `test_state_left_by_another_repo_at_same_path_is_rejected_until_reset`<br>`test_moved_repository_is_detected_and_can_adopt_its_state`（含沿用既有 coordinator 規劃、不重複付費）<br>`test_run_fresh_starts_a_separate_run_in_a_moved_copy` |
| 4 復原 | `test_failed_advisor_repair_is_replayed_on_resume`<br>`test_recover_leaves_the_in_flight_stage_without_editing_state`<br>`test_advisor_stopped_can_request_a_new_triage`<br>`test_transient_triage_failure_does_not_consume_an_advisor_attempt` |
| 5 逾時 | `test_cli_timeout_pauses_cleanly_and_kills_the_process_group`（確認孫行程也被終止、`cli.log` 執行中已寫入）<br>`test_missing_budget_keys_fall_back_to_per_key_defaults`<br>`test_hanging_test_command_is_bounded_and_reported_as_a_failure`<br>`test_stop_hook_bounds_a_hanging_suite` |
| 6 3.9 | `test_harness_sources_stay_python39_compatible` |

### 5.2 額外手動檢查（假 Codex CLI）

- v1.2.2 形狀的 state（移除新欄位）在中途 `resume`：自動釘選基準後完成。
- 在 CLI 執行中對 orchestrator 送 SIGINT、SIGTERM：回傳 130，孫行程停止，stage 維持 `build`，可以 `resume`。
- 照 `docs/HARNESS_GUIDE.md` 的 Sample Project 流程走一遍（`master` 基準 → `feat/auto-dev` → `run` → 驗收 → 事後審閱指令），再於同路徑重建 repo 跑 `reset --yes`：結果皆符合指南描述。指南中 13 段 shell 指令皆通過 `bash -n`。

### 5.3 沒有驗證的部分

- 真實 Codex CLI（特別是 Stop Hook 的事件格式、`-o` 與 `--output-schema` 的實際行為）。
- 直接在 macOS 主機上執行（`start_new_session`、`killpg`、`fcntl`）。實證環境是 UTM VM 內的 Linux。
- Stop Hook 是否也會在 read-only 角色的會話中觸發（見 6.2；第 9 節已改為只對 Builder 生效，不論是否觸發都無影響）。

## 6. 已知限制與未處理項目

### 6.1 設計上仍存在的缺口

1. **orchestrator 本身在 Builder 可寫範圍**。執行中的程序不受影響，且每次 Builder 結束後立刻偵測；但若偵測到改動後擁有人沒有還原就重啟，跑的就是被改過的 `orchestrator.py`。緩解方式：把 `.auto_dev/` 複製到工作區外執行（已有測試）。
2. **當期測試由 Builder 撰寫**，覆蓋是否足夠只靠 Reviewer 判斷；`test_paths` 只保護**已升階**各期的測試，本期內的測試可以自由修改。
3. **完整性基準在首次 `run` 才建立**。若 Builder 之前就有機會改動工作樹，或擁有人在被竄改的工作樹上執行 `pin`，基準本身就不可信。v1.2.2 升級時的自動釘選也有同樣前提。
4. **`.git/` 與 state 目錄不在保護範圍**。如果 Codex 的 `workspace-write` sandbox 允許寫入 `.git/`（例如 `config` 的 `core.fsmonitor`、hooks），或寫入 `~/.local/state/...`（偽造 Stop Hook 收據），會繞過這層檢查。我**沒有驗證** Codex 目前的 sandbox 規則，這是推測的風險，不是已確認的漏洞。

### 6.2 v1.2.2 審閱中、尚未處理的中低嚴重度項目

- **（第 9 節已修正）Stop Hook 對所有角色生效（推測）**：`AUTO_DEV_*` 環境變數每個角色都會設。若唯讀角色也觸發 Stop Hook，coordinator 會被要求「修好測試」，它的回覆會直接成為 `brief`。
- **`blocked_criteria` 綁定只做一半**：`changes_requested` 不帶任何條款仍被接受。
- **Delta-Only 規則也套用到 `advisor_reviewer`**：較強模型在升級路徑上幾乎不能提出新問題。v1.2.3 只把閘門警示列為例外。
- **（第 9 節已修正）後續期別的提示詞用啟動時讀入的 `TASKS.md`**：Phase 2 的 Builder 看到的是 Phase 1 未勾的版本。
- **Node 等需要安裝相依的專案**：`git archive` 不含 `node_modules`，需在 `test_cmd` 內安裝；同一候選仍會冷啟動兩次。
- **低嚴重度**：批准紀錄的 `round` 多 1；README 的防線數量描述。

## 7. 使用指南更新（`docs/HARNESS_GUIDE.md`）

- 版本與需求更新；自檢改為 31 項。
- Sample Project 改為「`master` 放基準、`feat/auto-dev` 跑自動開發」。
- `harness.json` 範例加上 `test_timeout_seconds` 與 `test_paths`。
- 即時監看改用 macOS / Linux 通用的迴圈（macOS 預設沒有 `watch`）。
- 新增「3.7 審閱自動開發結果」四項檢查：閘門差異、各期升階 policy、`gate_warnings`、測試是否覆蓋規格。
- 故障排除表改用 `recover`、`pin`、`reset`、`adopt`，不再教手改 `state.json`。
- 新增環境變數一覽、v1.2.2 升級步驟、已知限制。
- 修正舊指南錯誤：`auto_accept_on_green_cap` 預設關閉，臨時開啟要用 `=1`，不是 `=0`。
- ~~待辦：指南中的 clone 指令寫死 `--branch fix/v1.2.3-high-severity`，合併進 `master` 時要改。~~ 已於合併進 `master` 時移除。

## 8. 希望審閱者重點挑戰的地方

1. **閘門能否被繞過**：在 Builder 只能寫工作區的前提下，有沒有不改受保護檔案、卻能讓驗證變綠的方法？可以從這幾個方向找：`test_cmd` 所呼叫但不在保護範圍內的檔案（例如 `conftest.py`、`package.json` scripts、`Makefile`、測試發現機制）、`sitecustomize.py`、`.pth`、環境變數、symlink、`.gitattributes` 的 `export-ignore` 或 filter。哪些值得加入保護或警示？
2. **`gate_warnings` 的範圍**：比對起點是 `previous_tree`（本期開始時）。在多輪退修中，這個基準是否合理？`TASKS.md` 文字比對是否會產生誤報（例如擁有人在執行中合理修改 TASKS）？
3. **`recover --verify` 的安全性**：把未知結果的工作樹直接送進驗證與審查，相較 v1.2.2「完全不自動重放」的保守立場，風險是否可接受？
4. **`run_bounded` 的正確性**：stdin 用 pipe、stdout 寫檔，搭配 `communicate(timeout=…)`、`killpg` 先 SIGTERM 再 SIGKILL，以及 SIGTERM／SIGHUP 轉成 `KeyboardInterrupt`。有沒有競態、殭屍行程，或在 macOS 上的差異？
5. **state 驗證**：只檢查 base commit 與 `previous_tree` 存在，是否足以分辨「同一 repo 繼續」與「另一個 repo 恰好含有相同 commit」（例如從同一模板 clone 出的兩個專案）？`find_moved_state` 在這種情況下會不會提示錯誤的 state？
6. **`TASKS.md` 解析規則**：同級或更高級標題結束範圍、子標題留在期內、忽略程式碼區塊，是否有常見的 Markdown 寫法會被誤判（例如 setext 標題 `===`、引用區塊內的清單、HTML 註解）？
7. **6.1 第 4 點**：以你們對 Codex CLI `workspace-write` sandbox 的了解，Builder 能否寫入 `.git/` 或 `~/.local/state/`？

## 附件

- `codex-harness-v1.2.3.patch`：`git format-patch 04b76a0..fc2b574` 的完整輸出，2399 行，含兩個 commit 與所有檔案差異（不含本報告）。不在 repo 內；需要時可用上述指令重新產生。

## 9. 外部審閱第 1 輪（Gemini）回饋與處理

每一項都先對照程式碼確認，能重現的先重現再修。新增 4 項回歸測試，自檢共 35 項，在 Python 3.9.25 與 3.13.18 全過；這 4 項在修正前的 commit（`10f193e`）上全部失敗。

| # | 回饋 | 判斷 | 處理 |
| --- | --- | --- | --- |
| 1 | Stop Hook 會誤擋唯讀角色：`AUTO_DEV_*` 對所有角色都注入 | 成立（即本報告 6.2 第 1 點） | `invoke_role` 只對 `builder` 注入 Stop Hook 變數；另外把擁有人環境中所有 `AUTO_DEV_*` 從 Codex CLI 的環境移除，避免 shell 殘留的 `AUTO_DEV_RUN_ID` 讓唯讀角色也被阻擋。測試：`test_stop_hook_variables_reach_only_the_builder` |
| 2a | `.gitattributes` 的 `export-ignore` 可讓 `git archive` 匯出時略過失敗的測試 | 成立，已重現：測試目錄放一個綠、一個紅的測試，`export-ignore` 掉紅的那個，`git archive` 後 `unittest` 回報 `OK` | `verify_isolated` 改用臨時 index 加 `git read-tree` 與 `git checkout-index -a`，完整寫出樹中每個檔案，不受 `export-ignore`／`export-subst` 影響。這比只把根目錄 `.gitattributes` 加入保護更完整，因為子目錄也可以放 `.gitattributes`。測試：`test_export_ignore_cannot_hide_failing_tests_from_isolated_verification` |
| 2b | 根目錄放 `unittest.py` 可劫持 `python3 -m unittest`，建議預設 `test_cmd` 改用 `python3 -I -m unittest` | 現象成立，但**不採納建議的修法** | 見下方說明 |
| 3 | 同一模板 clone 出的第二個專案會被 `find_moved_state` 誤判為搬移 | 成立：第一個專案還在 Phase 1 早期、state 只引用模板歷史時會發生（結果是拒絕啟動並提示 `adopt`／`run --fresh`，不會誤用 state） | state 記錄的原路徑仍是 git checkout 時，視為獨立的 clone，不再提示。沒有採用「`project_name` 相同」這個條件：同模板的專案通常同名，無法區分。測試：`test_second_clone_of_the_same_template_is_not_mistaken_for_a_move`（含原路徑刪除後仍會提示搬移） |
| 4a | `_kill_group` 在 `wait` 成功後少了 `break`，多送一次 SIGKILL | 現象成立，但這是**刻意的** | 保留行為並加註解：leader 已結束時仍對整個群組送 SIGKILL，是為了清掉忽略 SIGTERM 的子孫行程；群組已空時 `killpg` 回 ESRCH，迴圈即結束。反過來把 `stop_gate.py` 改成同樣的行為（原本的 `break` 會留下這類殘留行程） |
| 4b | `run_loop` 只在進入迴圈前讀一次 `TASKS.md` | 成立（即本報告 6.2 第 4 點） | 改為每一步重讀 `TASKS.md` 與規格書。測試：`test_later_phases_see_the_tasks_file_as_ticked_by_earlier_phases` |
| 4c | 合併時移除指南裡的 `--branch fix/v1.2.3-high-severity` | 成立 | 已於合併進 `master` 時移除 |

**關於 2b 不採納的理由**

- `python3 -I -m unittest discover -s tests/phase_01` 會把目前目錄移出 `sys.path`，而 `discover` 預設只加入 `-s` 指定的目錄。測試一 `import` repo 根目錄的模組（例如 Sample Project 的 `import todo_cli`）就會失敗。要讓它可用還得加 `-t .`，但這又把 repo 根目錄放回 `sys.path` 最前面，除了 `unittest` 本身以外，其他標準庫模組依然可以被同名檔案遮蔽。
- 更根本的是：測試本來就會執行 Builder 寫的程式碼。被測模組在 import 時就能 monkeypatch `unittest`、改寫結果，所以 `-I` 只擋掉一種最直白的手法，無法建立保證。
- 因此維持原 `test_cmd`，並把這一點歸入已知限制（6.1 第 2 點的延伸）：**驗證結果的可信度以「測試與被測程式未被惡意改寫」為前提**，閘門保護的是驗證器、測試指令與已升階各期的測試檔，不是被測程式本身的行為。

**關於挑戰 7（sandbox 權限）**

Gemini 回報在 Ubuntu VM 以真實 `codex exec --sandbox workspace-write` 實測：repo 的 `.git/` 是唯讀掛載，repo 外的路徑（如 `~/.local/state/`）不可寫入。若屬實，6.1 第 4 點在標準 sandbox 下已被隔離。這是審閱者的實測結果，我們這邊沒有重現；而且它取決於 Codex CLI 版本與設定，使用其他 sandbox 模式時不成立。

**其他挑戰點**

Gemini 對挑戰 2（`gate_warnings` 基準）、3（`recover --verify`）、4（macOS 行程群組與 `flock`）、6（`TASKS.md` 解析，剩跨行 HTML 註解這個低風險邊界）的結論是無須修改，本輪未動。

## 10. 與 v1.2.2 真實 CLI 行為的相容性

**前提**：v1.2.2 已在 macOS 上 UTM VM 內的 Linux，搭配真實 Codex CLI 實測自動開發成功。因此 v1.2.2 與 CLI 之間的互動是實證過的契約，之後任何真實 CLI 看得到的差異，在 VM 實測前都視為可能的退步。

### 10.1 已恢復為 v1.2.2 行為

| 項目 | v1.2.2 | v1.2.3 初版 | 現在 |
| --- | --- | --- | --- |
| `-o` 結果檔不存在時的備援 | 只讀 **stdout** | 讀 stdout 與 stderr 合併的內容：stderr 的雜訊會混進計畫，或讓 JSON 審查結果解析失敗而暫停 | 只讀 stdout |
| `cli.log` | stdout、`--- STDERR ---`、stderr | 兩者交錯合併 | 恢復 v1.2.2 格式。正常結束、非零退出、逾時、中斷都會寫出 |
| 執行中監看 | 無（結束後才寫） | 合併的 `cli.log` 即時寫入 | `cli.stdout.log`、`cli.stderr.log` 分別即時寫入，仍用檔案不用 pipe |

修正由 Sonnet builder 子代理完成，由全新的 Opus 子代理只複審這段改動。測試 `test_missing_result_file_falls_back_to_stdout_only`：假 CLI 不寫結果檔、在 stderr 輸出雜訊，驗證計畫只含 stdout，且 `cli.log` 為 v1.2.2 格式；修正前失敗、修正後通過。

### 10.2 保留的差異與理由

| 差異 | 理由 | 風險與驗收方式 |
| --- | --- | --- |
| CLI 在獨立的行程群組（`start_new_session`）中執行；終端機的 Ctrl+C 不再直接送給 `codex`，由 orchestrator 攔截後終止整個群組 | 逾時或中斷時才能連同孫行程一起終止，不會留下殘留的 `codex` 或測試行程 | `codex exec` 是非互動模式，不需要控制終端機。驗收：指南 5.7 第 4、5 項 |
| Stop Hook 需要的 `AUTO_DEV_*` 只傳給 Builder；擁有人 shell 裡的 `AUTO_DEV_*` 不再傳給 CLI | 唯讀角色無法修測試，被 Stop Hook 阻擋只會浪費呼叫（第 9 節） | Builder 收到的變數與 v1.2.2 相同，另多了 `AUTO_DEV_TEST_TIMEOUT`。驗收：指南 5.7 第 3 項 |
| Stop Hook 內的驗證在獨立行程群組中執行，並有 `test_timeout_seconds` 上限 | 卡住的測試不會讓 Builder 會話永遠停住 | `hooks.json` 與 Stop Hook 輸出的 JSON 格式都沒變 |
| 隔離驗證用 `git read-tree` + `checkout-index` 取代 `git archive` | 防止 `export-ignore` 藏測試（第 9 節） | 不涉及 CLI。驗收：指南 5.7 第 6 項 |
| Builder 提示詞多了一段「不得修改 harness 檔案」 | 閘門完整性（2.1） | 只是提示詞文字 |
| 指令列參數（`exec`、`-c`、`--model`、`--sandbox`、`--output-schema`、`-o`、stdin 輸入提示詞） | 未變更 | — |

### 10.3 VM 實測發現：`--output-schema` 要求所有欄位都列為必填

擁有人在 UTM VM 用真實 Codex CLI v0.172.0 試跑時，API 拒絕了 harness 的輸出 schema：

```
Invalid schema for response_format 'codex_output_schema': In context=(), 'required' is required to be
supplied and to be an array including every key in properties. Missing '...'.
```

- 結構化輸出的嚴格模式要求 `properties` 裡的每個欄位都列在 `required`。
- `REVIEW_SCHEMA` 從 v1.2.2 起就把 `blocked_criteria`、`backlog` 設為選填，所以第一次審查呼叫就會失敗。v1.2.2 當時能跑完，可能是當時的 Codex CLI 版本尚未這樣檢查，確切原因無法確定。
- 已改為四個欄位都必填，「沒有」以空陣列表示；程式本來就以 `.get(..., [])` 讀取，空陣列的意義不變。
- 新增測試 `test_output_schemas_satisfy_strict_structured_outputs`：檢查模組中所有 `*_SCHEMA` 的每個物件都設 `additionalProperties: false`，且 `required` 涵蓋所有欄位。之後新增的 schema 也會被檢查到。

這也說明假 CLI 測試的限制：假 CLI 不會驗證 schema，這類問題只有真實 CLI 抓得到。

### 10.4 合併前的前提

合併進 `master` 之前，需要擁有人在 UTM VM 內用真實 Codex CLI 跑一次 Sample Project，並依指南 5.7 的驗收清單確認。

