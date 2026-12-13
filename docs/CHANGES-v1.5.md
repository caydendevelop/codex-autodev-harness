# v1.5.0 動態模型派工（2026-12-13）

開發分支為 `codex/astra-6-3-harness`，基準為 [v1.4 預發版 02a1790](https://github.com/caydendevelop/codex-autodev-harness/commit/02a1790becee6c2df0cf06ac7037a075d46cfa0d)。本次只改 Harness 範本。既有專案需要自行整合才會生效。

## Codex CLI 0.177.3 實機驗收修正

- 執行 `codex exec --json` 時明確傳入 `-c 'approval_policy="never"'`，避免非互動模式因無法要求核准而拒絕工具呼叫。
- 明示 `task_type=docs` 時，單靠 `ARCHITECTURE.md` 檔名不會讓文件編輯從 Sol 升級到 Astra。任務內容若另有架構設計或高風險訊號，仍會升級。

## 先看派工

在可信的 Harness 根目錄或已匯入範本的專案內執行下列指令。第一行預覽各期的初始派工，不會呼叫模型。第二行列出實際工作狀態。

```bash
python3 -I .auto_dev/orchestrator.py routes
python3 -I .auto_dev/orchestrator.py status
```

`routes` 根據當下設定、任務和規格預測第一輪，另列 `builders` 的分片選擇。實際執行還會參考調查結果、計畫、候選檔案與失敗紀錄。核對 `status` 的 `route`、`last_route` 和 `usage.by_model`，逐次細節在專案外的 `state.json` 內。沒有收到完整用量的呼叫會標為未知。

## 分工和升級

| 工作 | 範本預設 | 決定方式 |
| --- | --- | --- |
| 找出相關檔案、測試、提交和關鍵字 | Python、Git | 命令只提供有限的檔名、提交 ID 和命中位置，不複製整段原始碼。 |
| 一般調查、整理資料和測試線索 | Luna low | 圖表或文件中的說法仍要回到程式碼核對。調查回覆只接受 `ready`、`escalate` 或 `high_risk` 及簡短說明。 |
| 整理長錯誤紀錄 | Luna low | 一般驗證失敗且輸出超過 4,000 字元時，按需摘要節錄，每期最多一次。摘要不能改變驗收判定。 |
| 查閱公開文件 | Luna medium | 預設關閉，須設定公開問題及允許的網域。 |
| 一般 Markdown 編輯 | 首輪 Sol medium，首次退修 Sol high | 明示 `task_type=docs` 及逐檔 `doc_paths`。首輪與修補均在隔離工作樹進行。 |
| 分析相依關係、寫計畫、功能與單元測試 | Sol medium | `dependencies` 從 Sol 開始，一般工作先用 Luna 調查。 |
| 修錯、首次退修與獨立程式碼審查 | Sol high | 修錯分片可獨立提高推理級別。一般審查用新的唯讀程序。 |
| 跨模組架構、複雜業務和資料一致性 | Astra high | 可設定 `architecture`、`business_logic`、`data_integrity`，也會檢查任務中的風險訊號。 |
| 高風險實作、反覆失敗或顧問修補 | Astra xhigh | 高風險先由 Astra high 調查和規劃，以 Builder 身分實作時才有工作區寫入權限。 |
| 計畫把關、修補分診、修補複審、最後終審 | Astra | 複審用 medium，其餘用 high。所有顧問程序均唯讀。 |

Luna 判斷證據不足時，由 Sol 接手。Sol 再要求深入調查會交給 Astra。若已經由 Astra 調查，仍無法釐清就暫停並保留筆記。升級會在下次呼叫前存檔，通過一期後重新分類。模型名稱取自 `harness.json` 的角色設定，分配不保證帳戶能使用該模型或推理級別。

**Builder 限用 Sol 或 Astra**。文件、程式碼、測試、並行分片和重試都遵守同一限制。動態派工會檢查可供 Builder 取用的 `models.builder`、`models.advisor_plan`、`models.advisor_triage`。舊版固定模式只檢查 `models.builder`。若指定 Luna、Terra 或未知模型家族，`routes` 和執行前檢查都會報錯，不會隱性替換或降級。Luna 的唯讀工作、隔離及預算規則不變。

## 風險和權限

- 新範本開啟 `routing.enabled`。可在 `routing.high_risk_paths` 填入實際敏感路徑，例如 `["src/ledger", "db/migrations"]`。權限、付款、密鑰等中英文字詞也會觸發高風險派工。專案特有風險應明列路徑或使用 `task_type=high_risk`。分類可能誤判，沒有獨立的存取控制效果。
- 原先標成一般任務，若計畫才指出敏感路徑，會在寫入前重新規劃。候選差異才揭露高風險時，轉交顧問分診和修補。已發生的寫入不會因此自動復原。高風險工作不能靠達上限時測試全綠自動升階。
- 文件工作只整合指定的一般 Markdown 檔案。拒絕刪除、改權限、符號連結、隱藏路徑、常見代理指令、規格、任務及測試範圍。工作樹與 Git 差異驗證用來限制整合內容，執行不受信任的程式仍需獨立環境。
- 一般動態角色關閉內建網頁搜尋。研究程序在專案外的空暫存目錄執行，只在問題提示中放核准的問題與網域，略過個人設定，關閉一般 shell 工具、Apps 及外掛。網頁內容一律當作未驗證資料。搜尋紀錄須有逐字查詢、完成事件及符合網域的 HTTPS 引用。事後核對不能撤回外送的查詢、證明引用支持結論或取代網絡隔離。
- 仍須遵守金鑰、付款、刪除、發布和不可逆操作的授權要求。更高的推理級別不會增加工具權限。

## 成本、升級與回退

一般單一 Builder、一次調查完成、兩道顧問把關啟用、沒有研究或退修時，每期 5 次模型呼叫，最後一期另加一次終審。每次額外調查、網頁查詢、長紀錄摘要、分片和修補都會記帳。用量門檻在呼叫前檢查，單次呼叫或並行批次仍可能超出門檻。實際節省比例要以相同任務和真實用量比較。

舊設定缺少 `routing` 時沿用固定模型。停用時移除各期 `task_type`、`doc_paths`、`web_research` 並設定 `"enabled": false`。已啟動的專案變更受保護檔案後，先核對差異，再依[使用指南](HARNESS_GUIDE.md)處理 `pin`。改派工設定時會清掉舊調查和計畫，原有用量仍計入預算。完整回退可從上述基準提交另開工作樹，保留現有變更和紀錄。

## 驗證範圍

```bash
bash -n .auto_dev/verify.sh
python3 -I -B -m unittest discover -s .auto_dev/tests -v
```

離線測試使用真實 Git、Python 執行流程和模擬 Codex CLI，涵蓋預算恢復、升級、風險覆蓋、文件隔離、研究紀錄與舊設定相容。真實模型、網頁服務及訂閱用量尚待[UTM 驗收](HARNESS_VM_TEST_GUIDE.md)。範本的 `tests/phase_*` 是給新專案替換的驗收佔位測試，與 Harness 自檢分開。

## Live VM Acceptance (2026-12-13)

- **Environment**: Ubuntu 24.04.5 ARM64 VM, Codex CLI `0.177.3`, Go + pure-Go SQLite (`modernc.org/sqlite`) + HTML5 Canvas.
- **Test Project**: Unattended 4-phase multiplayer MMORPG prototype (*漂流島 Online* / `wonderland-mmo`, 50 files, 7,928 lines) exercising parallel Sol builders (Phase 1), Luna-to-Sol dynamic coordinator escalation (Phase 2), high-risk Astra `high`/`xhigh` combat & anti-dupe persistence (Phase 3), and isolated worktree documentation edits with `advisor_final` sign-off (Phase 4).
- **Duration & Usage**: Completed in 90 minutes across 38 CLI calls (`unknown_calls: 0`, `complete: true`), 31,472,413 total tokens (94.3% prompt cache hit rate; 1,777,301 uncached input; 175,240 output — Luna 2 calls / Sol 18 calls / Astra 18 calls).
- **Verification**: `go test -race ./...` passed across all 8 Go packages with zero data races, and dual-client browser playtesting ran smoothly with zero bugs.
