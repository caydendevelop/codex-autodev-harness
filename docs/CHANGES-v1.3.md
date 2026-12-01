# Codex AutoDev Harness v1.2.3 → v1.3 改動報告

> 本報告寫於私人開發 repo，文中的 commit 雜湊、分支名稱（例如 `fix/v1.2.3-high-severity`、`v1.3-advisor-roles`、`dev`）與 repo 名稱都指那個開發 repo，在本公開 repo 中不存在。公開 repo 以單一初始 commit 收錄 v1.3 的最終內容。

> 第 1–6 節是 v1.3 初版（`0ace53a`）的報告；獨立審查第 1 輪的回饋與修正見第 7 節。
>
> 給外部審閱者：本報告說明 v1.3 的角色重新分工。完整差異：`git diff fix/v1.2.3-high-severity v1.3-advisor-roles`。第 6 節列出希望重點挑戰的地方。

## 0. 基本資訊

| 項目 | 內容 |
| --- | --- |
| 基準 | 分支 `fix/v1.2.3-high-severity`（v1.2.3，含外部審閱第 1 輪修正） |
| 改動 | 分支 `v1.3-advisor-roles` |
| 狀態 | 已於 2026-12-01 合併進 `master`（`069f6ba`），合併前在 UTM VM 用真實 Codex CLI 驗收（見第 8.1 節） |
| 驗證 | Linux；Python 3.9.25 與 3.13.18；假 Codex CLI。實證過的組合是 v1.2.2 + 真實 Codex CLI（macOS 上 UTM VM 內的 Linux）；v1.3 尚未用真實 CLI 驗證，請依指南 5.7 的驗收清單（含 v1.3 專屬的第 7–10 項） |

## 1. 起因

擁有人原本的設計參考 Claude Code 的 advisor 分工：

- 便宜模型負責調查、蒐集資訊；
- 中階模型寫程式；
- 比 builder 強的模型審查；
- 最強的模型是 advisor，永遠不寫程式，只在三個時刻出場：計畫定案前、重複出錯時、工作結束前。

v1.2.3 的實作與此不符：

| 問題 | v1.2.3 的位置 |
| --- | --- |
| 規劃交給最便宜的模型：`coordinator`（`gpt-6-luna` low）產生整期的計畫，每次 Builder 呼叫都依此執行，沒有人把關 | `orchestrator.py` 舊版 `if "brief" not in state` 區塊 |
| 沒有調查步驟 | — |
| reviewer 與 builder 同級（都是 `gpt-6.2-sol` medium） | `harness.json` |
| advisor 只在「重複出錯」出場，缺計畫定案前與工作結束前兩個時刻 | — |
| 「重複出錯」的觸發不完整：隔離驗證失敗只回到 build、沒有計數。Stop Hook 沒生效時（例如沒在 Codex `/hooks` 信任）會一路 build↔verify 空轉到 CLI 呼叫上限，advisor 一次都不會出場 | 舊版 verify 失敗分支 |

## 2. 新的角色分工

| 角色 | 預設 | 職責 | 觸發 |
| --- | --- | --- | --- |
| `coordinator` | `gpt-6-luna` low，唯讀 | 調查：相關檔案、既有介面、測試方式、規格限制。明確禁止寫計畫 | 每期開頭 |
| `planner`（新） | `gpt-6.2-sol` medium，唯讀 | 依調查筆記寫本期計畫 | 每期開頭 |
| `advisor_plan`（新） | `gpt-6.2-astra` high，唯讀 | 時刻 1：計畫定案前把關，回 `approve` 或 `revise` + `amendments` | 每期開頭 |
| `builder` | `gpt-6.2-sol` medium，**唯一可寫** | 實作與修補 | — |
| `reviewer` | `gpt-6.2-sol` **high**（原 medium） | 審查 | 每輪 |
| `advisor_triage` | `gpt-6.2-astra` high，唯讀 | 時刻 2：重複出錯時分診 | 審查退修達上限、Stop Hook 擋滿、**隔離驗證連續失敗 `max_verify_failures` 次（新）** |
| `advisor_reviewer` | `gpt-6.2-astra` medium，唯讀 | 審查顧問修補 | 每次顧問修補後 |
| `advisor_final`（新） | `gpt-6.2-astra` high，唯讀 | 時刻 3：整份工作終審 | 最後一期審查通過後一次 |

三個時刻都由 orchestrator 的程式強制觸發，不依賴模型自己判斷何時該諮詢 advisor。

## 3. 實作細節

### 3.1 規劃流程（`Harness.plan_phase`）

1. `coordinator` 調查 → 存為 `state["context"]`。
2. `planner` 寫計畫 → 存為 `state["plan_draft"]`。
3. 若 `advisor_gates.plan` 開啟：`advisor_plan` 以 `PLAN_SCHEMA`（`approve | revise`、`findings`、`amendments[]`）回覆。
   - 有 `amendments` 就附加在計畫後，標為 `ADVISOR AMENDMENTS (binding; they override the plan above where they differ)`。
   - `revise` 但沒有 `amendments` 時，以 `findings` 當作修正條款。
   - 不做第二輪 planner 改寫，以節省一次呼叫。
   - 收據存為 `p<N>-plan-advisor.json`，`history` 記一筆 `plan-approve` 或 `plan-revise`。
4. 結果存為 `state["brief"]`。Builder 的提示詞同時帶入計畫與調查筆記。

每一步完成即存檔，中途暫停後續跑不會重複付費。已有 `brief` 的舊 state（v1.2.3 進行中的那一期）不會重新規劃。

### 3.2 重複出錯（隔離驗證計數）

- 新 state 欄位 `verify_failures`。非顧問路徑的隔離驗證失敗就加一，達到新預算 `max_verify_failures`（預設 2，環境變數 `AUTO_DEV_MAX_VERIFY_FAILURES`，`0` 停用）時轉 `handoff`，並把計數歸零。
- 驗證通過或升階時也歸零。
- 顧問路徑（`advisor_verify`）失敗本來就直接 `handoff`，沒有變動。

### 3.3 終審（`Harness.final_review`）

- 最後一期的 reviewer 或 advisor_reviewer 核准後，若 `advisor_gates.final` 開啟，不直接升階，改進入新 stage `final_review`。state 會記下 `final_candidate`、`final_from_role`，以及該候選的隔離驗證輸出。
- 終審提示詞包含：各期的升階紀錄、從起點 commit（`state["base"]`）到最終候選的 `diff --stat`、全部期別的驗證輸出、SPEC 與 TASKS。使用 `REVIEW_SCHEMA` 與三條件準則。
- **核准**：升階為 `completed`，policy 為 `<原角色>-approved+advisor-final`。核准卻帶非空 `blocked_criteria` 時暫停，與既有規則一致。
- **退修**：
  - 若 `advisor_attempt` 尚未達上限：計數加一，進入 `advisor_build`，並把終審意見設為 `r1_findings`。修補後 `advisor_reviewer` 以 Delta-Only 規則驗證這些意見是否修完，核准後再終審一次。整個迴圈受 `max_advisor_attempts` 限制。
  - 若已達上限：stage 設為 `handoff` 並暫停，訊息說明可以調高上限後續跑，或用 `promote --manual` 接受。
- 收據檔名為 `final-review-a<顧問次數>-<tree>.json`。修補後樹沒變時仍保留每一次的紀錄（這是測試抓到的檔名衝突）。
- `promote --manual` 與 `auto-accept-on-green-cap` 視為擁有人明確覆寫，不經過終審。但終審已提出、且之後沒有任何審查核准過的退修意見（`state["final_rejection"]`）會阻止綠燈達上限自動升階：測試全綠並不代表終審意見已處理。只有 `promote --manual` 能越過它。（第 7 節已修改：綠燈達上限自動升階在最後一期也必須通過終審。）

### 3.4 設定與相容性

- `harness.json` 新增 `models.planner`、`models.advisor_plan`、`models.advisor_final`、`budgets.max_verify_failures`、`advisor_gates`。
- 舊設定缺新角色時，`role_config` 依 `ROLE_FALLBACKS` 沿用：`planner` → `builder`，`advisor_plan` 與 `advisor_final` → `advisor_triage`。
- 缺 `advisor_gates` 時兩道把關都開啟。
- `validate_config` 會檢查 `advisor_gates` 的鍵與布林值，以及五個原有角色都有 `model` 和 `effort`。
- sandbox 規則簡化為：只有 `builder` 是 `workspace-write`，其他角色一律 `read-only`。
- `VERSION` 改為 `1.3.0`。

### 3.5 成本

一切順利時，每期由 3 次 CLI 呼叫增為 5 次（調查、計畫、計畫把關、實作、審查），全程再加 1 次終審。其中 astra 每期 1 次、全程多 1 次。新增的呼叫都計入 `max_phase_cli_calls`。

## 4. 行為變更

| 變更 | 影響 |
| --- | --- |
| 每期多 2 次呼叫（`planner`、`advisor_plan`），全程多 1 次（`advisor_final`） | 額度增加；`max_phase_cli_calls` 若設得很緊需調高 |
| `reviewer` 預設 effort 改為 `high` | 只影響新的範本，既有 `harness.json` 不會被改 |
| 隔離驗證連續失敗 2 次即升級給 advisor | 之前會一直回到 build；advisor 次數會比以前早開始消耗 |
| 最後一期核准後多一道終審，可能退修 | 最後一期的 policy 字串改為 `...+advisor-final` |
| 進行中的 v1.2.3 run 升級後，受保護檔案已變，需 `pin` | 見指南 5.3 |
| 新的 `history` 紀錄類型：`plan-approve`、`plan-revise`，以及終審退修的收據 | 解析 `history` 的工具需留意 |

## 5. 驗證

- 自檢 43 項（新增 8 項），在 Python 3.9.25 與 3.13.18 全過。
- 把新的測試檔放到 v1.2.3 原始碼上跑：新增的 8 項全部失敗。另有 3 項既有測試因呼叫次數或流程預期更新，也一併失敗，屬於預期。
- 新增測試：

| 測試 | 驗證內容 |
| --- | --- |
| `test_roles_models_and_sandboxes_follow_the_advisor_pattern` | 完整呼叫順序（每期 investigate → plan → plan_gate → build → review，最後 final），每個角色的模型、effort、sandbox；Builder 提示詞帶有調查筆記 |
| `test_plan_gate_amendments_bind_the_builder` | `revise` 的修正條款出現在每次 Builder 提示詞中，收據與 `history` 正確 |
| `test_advisor_gates_can_be_switched_off` | 關閉兩道把關後不呼叫 `advisor_plan`／`advisor_final`；非法設定被拒 |
| `test_pre_v13_config_falls_back_to_existing_roles` | 舊 `harness.json` 的角色沿用 |
| `test_planning_steps_are_not_paid_for_twice_after_a_pause` | 規劃中途暫停後續跑，調查與計畫每期各只呼叫一次 |
| `test_repeated_verification_failures_reach_the_advisor_without_the_stop_hook` | 沒有 Stop Hook 時，連續 2 次驗證失敗即呼叫 `advisor_triage`；設 `0` 時停用 |
| `test_final_review_rejection_goes_through_an_advisor_repair` | 終審退修 → Builder 收到終審意見 → `advisor_reviewer` 以 Delta-Only 複審 → 再終審 → 完成 |
| `test_final_review_rejection_with_no_advisor_budget_pauses` | 顧問次數用完時暫停，`promote --manual` 仍可接受 |

## 6. 希望審閱者重點挑戰的地方

1. **計畫把關只做一輪**：advisor 的修正條款直接附加在計畫後並標為「優先」，planner 不重寫。條款和計畫互相矛盾時，Builder 能否正確遵循？值不值得多花一次呼叫讓 planner 整合？
2. **終審的範圍與證據**：終審只看 `diff --stat`、驗證輸出、規格和升階紀錄，不給完整 diff（避免提示詞過大），但唯讀 sandbox 可以自行讀取 repo。這樣是否足以判斷前期是否被回歸？
3. **終審退修沿用 Delta-Only 複審**：把終審意見設為 `r1_findings`，讓 `advisor_reviewer` 只驗這些意見。若修補引入新問題，會再被第二次終審抓到，但這會多消耗一次顧問次數。是否合理？
4. **`max_verify_failures` 預設 2**：會不會太早叫 advisor（Builder 第二次通常就能修好），或太晚？與 Stop Hook 的 `max_hook_blocks` 是否重複計算？
5. **手動升階與自動升階跳過終審**：撰寫本報告時發現，`auto_accept_on_green_cap` 開啟時，終審退修後顧問次數用完 → `handoff` → 綠燈達上限，會在終審意見未處理的情況下自動接受。已修正為擋下自動升階（`test_final_review_rejection_with_no_advisor_budget_pauses` 涵蓋）。仍值得檢查：綠燈達上限自動升階是否還有其他路徑可以越過 advisor 的意見？
6. **調查筆記的價值**：`coordinator` 只看 SPEC 與 TASKS，並在唯讀 sandbox 中讀 repo。在 Codex CLI 沒有平行子代理的情況下，這次額外呼叫是否值得？是否應改為可關閉？

## 7. 獨立審查第 1 輪（Opus 子代理）回饋與處理

審查者是全新 context 的 Opus 子代理，只拿到 v1.3 的 commit（`0ace53a`）與擁有人的驗收條件，沒有拿到第 6 節的自評，以免先入為主。修正由 Sonnet builder 子代理完成，再由另一個全新的 Opus 子代理只複審改動範圍。自檢由 43 項增為 50 項，在 Python 3.13 與 3.9 全過。

| # | 回饋 | 判斷 | 處理 |
| --- | --- | --- | --- |
| A1 | 綠燈達上限自動升階會讓最後一期不經終審就 `completed`：只有在終審已經退修過時才會被擋（已用假 CLI 重現） | 成立 | 最後一期且終審開啟時，自動升階改為先進入 `final_review`（`final_from_role="auto-accept-on-green-cap"`），核准後 policy 為 `auto-accept-on-green-cap+advisor-final`。測試：`test_green_cap_auto_accept_at_the_last_phase_goes_through_the_final_review` |
| A2 | `advisor_gates.final: false` 也能跳過終審 | **不修**：這是擁有人在設定檔中的明確選擇，採用 v1.3 提案時一併核可。指南已註明關閉後對應的 advisor 時刻不會發生 | — |
| A3 | 計畫把關與終審不計入 `max_advisor_attempts` | **不修**：兩者計入 `max_phase_cli_calls`；`max_advisor_attempts` 只限制顧問修補的次數。指南已寫明 | — |
| B1 | 終審退修時若顧問次數已達上限，暫停前沒把終審意見存成 `r1_findings`，續跑後 advisor reviewer 不會檢查它們 | 成立 | 達上限的路徑也存入 `r1_findings`。測試：`test_resume_after_a_final_review_cap_pause_carries_the_final_findings`（起始顧問次數設 0，第一次終審退修就碰上限；在舊程式上會失敗） |
| B2 | `final_review` 是可續跑的 stage；暫停期間工作樹被改動，續跑後會把沒人審查過的樹標為完成 | 成立 | 進入 `final_review` 時先比對工作樹；不同就清掉終審相關的 state，回到 `verify`（或 `advisor_verify`）重新驗證與審查。測試：`test_worktree_edited_while_paused_in_final_review_is_re_reviewed` |
| B3 | `planner`、`advisor_plan`、`advisor_final` 設定格式錯誤時，要到執行中途才 `KeyError` | 成立 | 啟動時一併驗證這三個角色（存在時）。測試：`test_malformed_new_role_entry_fails_at_startup` |
| C | 測試缺口：規劃暫停後續跑、v1.2.3 設定與 state 的相容性 | 成立 | 新增 `test_pause_at_the_final_review_does_not_double_count_the_final_call`、`test_v123_state_mid_phase_resumes_without_replanning`（使用 `ec828fe` 的 `harness.json`，以及有 `brief`、沒有 `context` 的 state） |

**複審發現、由 A1 修正引入的問題**：A1 讓 `final_review` 可以在 `reviews == 0` 時進入（例如最後一期從連續驗證失敗進入 `handoff`）。此時終審退修後，`is_rereview` 原本還要求 `reviews >= 1`，advisor reviewer 會拿到第 1 輪提示、看不到終審意見。已改為只要有凍結的意見清單（`r1_findings`）就走複審。`r1_findings` 只會在第 1 輪退修或終審退修時寫入、升階時清除，所以其他路徑不受影響。測試：`test_final_findings_reach_the_advisor_reviewer_when_no_round_one_review_happened`（修正前失敗、修正後通過）。

**驗收條件的更正**：送審時寫「只有 `promote --manual` 能越過終審」並不精確。擁有人核可的設計中，`advisor_gates.final: false` 也是明確的越過方式（A2）。

## 8. UTM VM 實測第 1 輪的發現

擁有人在 UTM VM 用真實 Codex CLI v0.172.0 跑 Sample Project，Phase 1 走到計畫把關（`advisor_plan`）時暫停：

```
Invalid schema for response_format 'codex_output_schema': In context=(), 'required' is required to be
supplied and to be an array including every key in properties. Missing 'amendments'.
```

- **原因**：結構化輸出的嚴格模式要求 `properties` 的每個欄位都列在 `required`。`PLAN_SCHEMA` 把 `amendments` 設為選填。`REVIEW_SCHEMA` 從 v1.2.2 起也有同樣的寫法（見 v1.2.3 報告 10.3），所以即使計畫把關通過，第一次審查也會失敗。
- **排除的可能**：同一個模型（`gpt-6.2-astra` high）不帶 schema 時能正常回覆，所以不是模型或權限問題。
- **處理**：`PLAN_SCHEMA` 的 `amendments` 改為必填（核准時回空陣列；`revise` 但沒有修正條款時，仍以 `findings` 作為條款）。`REVIEW_SCHEMA` 在 fix 分支修正後合併進來。測試 `test_output_schemas_satisfy_strict_structured_outputs` 會檢查所有 schema。
- **流程上的意義**：先前的報告把 `PLAN_SCHEMA` 視為「沿用 v1.2.2 已實證的寫法」，這個判斷是錯的。假 CLI 不驗證 schema，這類問題只有真實 CLI 抓得到，這也是為什麼合併進 `master` 前必須在 VM 實測。

### 8.1 VM 驗收結果（2026-12-01）

修正 schema 後續跑，Sample Project 兩期都完成，驗收清單結果如下（測試指南 `docs/HARNESS_VM_TEST_GUIDE.md`）：

| 項目 | 結果 |
| --- | --- |
| 1. 每次呼叫都有 `result.txt` | 通過（16 次，`missing=0`） |
| 2. `cli.log` 為 v1.2.2 格式 | 通過 |
| 3. Stop Hook 收據只屬於 Builder | 通過（3 張） |
| 4. Ctrl+C 後無殘留、可續跑 | 通過 |
| 5. 逾時 | 略過（假 CLI 測試已涵蓋） |
| 6. 隔離驗證測試數一致 | 通過（9／11） |
| 7. 計畫把關 JSON 有效 | 通過（兩期 approve） |
| 8. 終審 JSON 有效 | 通過：第一次 `changes_requested` → 顧問修補 → advisor reviewer 核准 → 第二次 `approve` |
| 9. 每期呼叫次數 | Phase 1 6 次、Phase 2 10 次，剛好碰到範例上限 10；範例上限已改為 14 |
| 10. 唯讀角色沒有寫入 | 通過（12 次唯讀呼叫皆 `sandbox: read-only`） |
| 成品驗收 | 通過（`--checklist` exit 0、`summary` 正確、閘門檔案一致） |

**終審抓到的跨期問題**：Phase 1 以「最大 ID + 1」配發 ID；加上 Phase 2 的 `delete` 後，刪除最大 ID 再新增會重複配發（`add A`、`add B`、`delete 2`、`add C` 印出 1、2、2），違反 SPEC 的「自動配發遞增整數 ID」。各期的計畫把關與審查只看本期，所以都沒有發現；修補後 `add C` 印出 3。這是 v1.3 終審設計要涵蓋的情況。

