# 變更紀錄

完整改動報告見 [v1.5](CHANGES-v1.5.md)、[v1.3](CHANGES-v1.3.md)、[v1.2.3](CHANGES-v1.2.3.md)。

## v1.5.1（2026-12-14）

- 唯讀調查、規劃、審查、顧問及摘要輸出格式錯誤時，附上原始驗證錯誤重試一次，仍受呼叫與 token 預算限制。JSON 角色沿用 `--output-schema`。Builder 不會自動重送。
- `task_type=docs` 忽略 `doc_paths` 檔名中的風險關鍵字。即使調查或計畫提及高風險路徑，隔離編輯仍用 Sol medium，所有修補用 Sol high。
- 唯讀 CLI 子程序在未設定 `GOCACHE` 時預設使用 `/tmp/go-build`。

## v1.5.0（2026-12-13）

- 新範本開啟 10 個角色的動態派工（`routing`），4 個唯讀顧問角色使用 GPT-6.3 Astra，可用 `python3 -I .auto_dev/orchestrator.py routes` 離線預覽。未設定或停用時沿用固定角色模型。
- 只有 `builder` 角色可寫入工作區，限用 Sol 或 Astra，涵蓋文件、分片、重試和固定模式。`routes` 和執行前檢查會拒絕 Luna、Terra 或未知家族，不會自動換模型。
- Luna 保留唯讀調查與摘要。新範本的低風險文件首輪由 Sol medium 編輯，首次退修用 Sol high。高風險實作與反覆失敗的修補由 Astra xhigh 接手。
- 各期可用 `web_research` 授權 Luna 針對公開問題查閱指定官方網域。預設不啟用。
- `gpt-6.3-astra` 需 Codex CLI 0.177.3+。v1.5.0 的 `orchestrator.py` 會自動為 `codex exec --json` 加上 `-c 'approval_policy="never"'`，避免非互動模式因無法要求核准而拒絕工具呼叫。新專案請在根目錄執行 `codex exec --trust` 啟用 Stop Hook。
- 明示 `task_type=docs` 時，單憑 `ARCHITECTURE.md` 檔名不會從 Sol 升級到 Astra。若任務另有架構設計或高風險訊號，仍可升級。首輪文件編輯與修補均在隔離工作樹執行，只整合 `doc_paths` 指定的 Markdown 檔案。
- [2026-12-13 真實 VM 驗收](CHANGES-v1.5.md#live-vm-acceptance-2026-12-13)通過。在 Ubuntu ARM64 上完成四期 MMORPG 原型《漂流島 Online》，歷時 90 分鐘，38 次呼叫共用 31.47M tokens，提示快取命中率 94.3%。離線測試 146/146、Go 套件競態檢測 8/8 和雙客戶端試玩均通過。

## v1.4.0-dev（預發版）

- 新範本的四個 advisor 採用 `gpt-6.3-astra`，沿用原有 effort。舊設定繼續生效。
- 驗證分支、HEAD、候選樹及非空清單。一般 Builder 在 `build_in_flight` 中斷後也可用 `recover --retry` 或 `recover --verify`。兩期佔位測試須先換成實際測試。
- `status.usage` 按角色與模型彙總 token。`budgets.max_phase_tokens` 預設關閉，派工前檢查，單次或整批可超額。
- 各期可選 2–4 位 Builder 並行首輪實作，合併驗收後串行修補。新增手動專案佇列及唯讀監看。
- v1.4.0-dev 預發版只用假 CLI 離線測試。

## v1.3

1. **角色重新分工**：`coordinator` 改做調查（不再寫計畫）；新增 `planner` 角色寫計畫，預設與 builder 同模型。
2. **advisor 三個時刻**：新增 `advisor_plan`（計畫定案前把關，修正條款對 Builder 有約束力）與 `advisor_final`（最後一期審查通過後的整體終審，退修走顧問修補流程）；`advisor_triage` 另由新預算 `max_verify_failures`（預設 2）在隔離驗證連續失敗時觸發。
3. **reviewer 預設改為 `gpt-6.2-sol` high**，比 builder 多一級推理強度。
4. 除了 builder 以外的所有角色一律唯讀 sandbox。
5. 新設定 `advisor_gates` 可個別關閉兩道新把關；舊設定缺少的新角色會沿用既有角色。
6. 自檢由 35 項增為 43 項。

v1.3 發布前的後續修正（獨立審查與 UTM VM 實測）：

- 綠燈達上限自動升階在最後一期也必須通過終審；終審暫停後工作樹被改動會重新驗證；終審意見在各種續跑路徑都會交給 advisor reviewer；新角色設定在啟動時驗證。
- Codex CLI 輸出處理恢復 v1.2.2 行為：結果檔不存在時只讀 stdout，`cli.log` 為 stdout、`--- STDERR ---`、stderr 格式；另有即時的 `cli.stdout.log`、`cli.stderr.log`。
- 所有 `--output-schema` 改為結構化輸出的嚴格模式（每個欄位都列為必填）；真實 Codex CLI v0.172.0 會拒絕不符合的 schema。
- 範例專案的 `max_phase_cli_calls` 改為 14。
- 自檢增為 52 項。

## v1.2.3

1. **閘門完整性**：受保護檔案釘選與 `pin`；前期測試、規格書、`TASKS.md` 文字改動的警示；Builder 提示詞明示禁止修改；`verify.py` 改為啟動完整性檢查通過後才載入。
2. **`TASKS.md` 解析統一**：自動勾選與 `--checklist` 共用同一個解析器，修正巢狀項目造成的空轉，以及非 Phase 區段被誤勾。
3. **state 與 repo 綁定**：載入時驗證 state 的 base commit 與 tree 存在於此 repo；新增 `reset`、`adopt`、`run --fresh`。
4. **顧問修補可復原**：CLI 失敗或逾時不再卡在 `advisor_build_in_flight`；新增 `recover`；分診 CLI 失敗不消耗顧問次數。
5. **逾時**：CLI 逾時改為 `Paused` 並保留 `cli.log`；預算鍵各有預設值（不再共用 `5`）；測試與 Stop Hook 驗證有 `test_timeout_seconds` 上限。
6. **Python 3.9 相容**：所有模組加入 `from __future__ import annotations`。

另外：`promote --manual` 改為取得獨佔鎖；移除 build 階段多餘的一次累積測試；新增 `.gitignore`。

外部審閱第 1 輪修正：

7. **Stop Hook 只作用於 Builder**：`AUTO_DEV_*` 變數只傳給 Builder 會話，唯讀角色不會再被「修好測試」阻擋；擁有人 shell 裡殘留的 `AUTO_DEV_*` 也不會傳給 Codex CLI。
8. **隔離驗證改用 `checkout-index`**：`git archive` 會套用候選樹 `.gitattributes` 的 `export-ignore`，Builder 可藉此把失敗的測試藏起來；改為完整寫出樹中每個檔案。
9. **同模板的第二個 clone 不再被誤判為搬移**：原路徑的 checkout 仍存在時，不提示 `adopt`。
10. **`TASKS.md` 與規格書每一步重讀**：後續 Phase 的提示詞會看到前期已勾選的內容。

自檢由 10 項增為 35 項。
