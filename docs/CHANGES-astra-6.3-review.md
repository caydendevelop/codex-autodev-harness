# GPT-6.3 Astra 遷移審查

起點是 `master@d1778fd51cd4e7a89ee56fb49929699bfb10cf38`。本頁記錄設計及基線，實際變更以分支的 diff 為準。這份審查只涵蓋 Harness 範本。部署端的帳戶、記憶、專案規則及外掛均不隨範本改動。

## 先改哪裡

把 `advisor_plan`、`advisor_triage`、`advisor_reviewer`、`advisor_final` 的預設模型從 `gpt-6.2-astra` 換成 `gpt-6.3-astra`，依序沿用 high、high、medium、high。Luna 負責調查，Sol 負責計畫、實作與一般審查。只有 Builder 可寫工作區。舊版設定仍按明示的模型執行。

[OpenAI 的模型遷移說明](https://developers.openai.com/api/docs/guides/latest-model?model=gpt-6.3-astra)支持保留原推理強度。範本沒有 Pro、Ultrafast 或 service_tier 設定，無需新增。依[官方提示詞與技能建議](https://developers.openai.com/blog/rethinking-skills-and-prompts-for-gpt-6-astra)減少重複提示，保留跨模型共用的決策格式與權限。

## 基線重現

- 原版 52 個離線測試通過。在暫停後另開分支再 resume，原版仍會完成，狀態卻記錄原分支。應在續跑、模型回覆和升階時核對分支、HEAD 與候選內容。
- 讓第一期清單為空並啟用顧問次數用盡時的自動升階。原版可完成，即使 checklist 驗證失敗。一般路徑也會過早寫入 last-green。所有升階路徑應共用同一套驗收。
- 同一份內容會因清單檢查再跑一次全套測試。清單已勾妥時只需跑一次。若勾選改變 tree，仍需驗證新的完整版本。
- 兩個範例測試只有常真斷言。真實專案必須替換，離線自檢另備受控資料。

## 逐檔處置

| 基線檔案 | 處置 | 理由 |
|---|---|---|
| `harness.json` | 改寫 | 四個 Advisor 換模型。加入預設停用的每期 token 上限。 |
| `.auto_dev/orchestrator.py` | 改寫 | 修復上述驗收問題，分離計量與平行工作調度，保留鎖、逾時、預算和顧問權限。 |
| `.auto_dev/tests/test_harness.py` | 改寫 | 比對真實參數，區分現版與舊版 fixture，加入續跑與驗收反例。 |
| `.auto_dev/verify.py` | 保留 | 沿用各期測試和清單解析，不削弱最後的 checklist。 |
| `.auto_dev/verify.sh` | 保留 | 保留隔離 Python 入口。 |
| `.codex/hooks.json` | 保留 | 僅註冊現有 Stop Hook，無固定模型。 |
| `.codex/stop_gate.py` | 保留 | 維持單一 Builder 的有限重試，平行分片交主控統一驗收。 |
| `tests/phase_01/test_smoke.py` | 改寫 | 未替換的第一期範例不可視為通過。 |
| `tests/phase_02/test_smoke.py` | 改寫 | 未替換的第二期範例不可視為通過。 |
| `TASKS.md` | 保留 | 核取方塊與 Phase 標題是解析契約。 |
| `docs/SPEC.md` | 保留 | 留給使用者定義業務驗收。 |
| `README.md` | 精簡 | 更新模型和啟用方式，連結進階操作。 |
| `README.en.md` | 精簡 | 同步英文操作與預設值。 |
| `docs/HARNESS_GUIDE.md` | 改寫 | 說明可選的並行、計量、排程及恢復限制。 |
| `docs/HARNESS_VM_TEST_GUIDE.md` | 改寫 | 分開舊版實測和本版待驗收項目。 |
| `docs/CHANGELOG.md` | 改寫 | 在歷史前新增未發布變更。 |
| `docs/CHANGES-v1.2.3.md` | 保留 | 歷史資料不追改。 |
| `docs/CHANGES-v1.3.md` | 保留 | 留存原有 VM 實測版本與結果。 |
| `.gitattributes` | 保留 | 維持歸檔時排除說明文件。 |
| `.gitignore` | 保留 | 工作狀態繼續放在 repo 外。 |
| `LICENSE` | 保留 | 保留原始授權。 |
| `.auto_dev/LICENSE` | 保留 | 保留範本匯出的授權。 |

## 提示詞分批比較

1. 先在同一套假 CLI 上比對模型參數、唯讀角色、退修、清單、終審及舊設定。保留已訂立的三項退修條件與第二輪只查舊問題及回歸的限制。
2. 再精簡調查、計畫、顧問及實作提示。當前使用者對任務的明示指令優先於技能建議。憑證、付款、刪除、對外發布及不可逆操作仍需授權。範本沒有 AGENTS、CLAUDE、Cursor 規則、SKILL.md、MCP 伺服器設定或影音預處理流程。無需新增一套全域規則。
3. 平行 Builder、佇列和 token 上限採選用制。比較同一規格下的驗收結果、總用量、快取、呼叫數與耗時。沒有帳戶資料時不推算剩餘訂閱額度，也不宣稱節省百分比。

新模組及測試另列在完整差異中。既有規則刪除 0 條，沒有移除任何檔案。升級現有專案前先備份原檔，核對差異，確認後才重新釘選基準。不要直接覆蓋已自訂的專案設定和測試。
