# v1.4.0-dev 擬議修訂及完整差異

配合[逐檔審查](CHANGES-astra-6.3-review.md)閱讀。此處保存可重現的提案，是否已套用請以分支中的 `harness.json` 和 `.auto_dev/` 為準。差異以原始 `master@d1778fd51cd4e7a89ee56fb49929699bfb10cf38` 為基準，不包含兩份審查文件。

| 項目 | 處理 |
|---|---|
| 模型更新 | 4 個 Advisor 預設換用 GPT-6.3 Astra。Sol、Luna、各角色權限及原推理級別均保留。 |
| 可靠性 | 續跑時核對分支與 HEAD。各條升階路徑共用清單與測試，內容有變動須重新驗證。 |
| 提示詞 | 減少重複否定句及大寫強調，保留修正條款、範圍、權限、審核標準與結構化回覆。 |
| 既有檔案 | 10 份修改、0 份刪除。包含兩個刻意失敗的範本，真實專案要先換成驗收測試。 |
| 新增 `.auto_dev/usage.py` | 從 CLI JSONL 記錄用量，快取不重複計算。階段門檻預設停用，單次或整批仍可能超額。 |
| 新增 `.auto_dev/parallel.py` | 僅對已明確分工的首輪 Builder 平行開工，2–4 個工作區共用 Git refs，保持單一主控驗收。 |
| 新增 `.auto_dev/queue_runner.py` | 明確入隊、前景執行與監察。僅容許唯讀逾時有限度自動重試。 |
| 新增 `.auto_dev/tests/test_usage.py` | 覆蓋快取、缺失數據及跨階段統計。 |
| 新增 `.auto_dev/tests/test_parallel.py` | 核對分片隔離、合併、越界、索引保留和中斷證據。 |
| 新增 `.auto_dev/tests/test_integration.py` | 用兩個 CLI 替身核實同時執行，合併後才進入驗收和審查。 |
| 新增 `.auto_dev/tests/test_queue_runner.py` | 覆蓋認領、工作身份、檔案變動、重試與封存。 |

### 驗收界線

已在乾淨基線副本驗證此差異可用 `git apply --check --index` 套用，並逐檔核對結果。以下是未包含審查文件的原始補丁，SHA-256 為 `301421cd3cd64f927bda816da6eec1ccc405264ef9ab233943327d5ee381f9d2`。套用後 Git tree 為 `00b362d0f74eea07ba477c7769925bb8e5b5e6d6`。離線測試使用模擬 CLI，正式驗收仍須核對真實 CLI 輸出、模型存取、Stop Hook 行為以及實際速度和用量。

### Unified diff

````diff
diff --git a/.auto_dev/orchestrator.py b/.auto_dev/orchestrator.py
index 2ba27017ba9b5ec9332fb1ba6bb93113ba9dc78e..6f12c1ec84e843ec3bdb5c0df4b0d7e0da4663b2 100755
--- a/.auto_dev/orchestrator.py
+++ b/.auto_dev/orchestrator.py
@@ -7,7 +7,7 @@ Features built in from production lessons:
 - Unified hard budgets: max_advisor_attempts AND max_phase_cli_calls checked before every CLI call.
 - Anti-scope-creep 3-condition review rule applied to ALL phases.
 - Last-known-green Git tree tracking (last_green_tree) to guard against regressions.
-- Isolated candidate verification via git archive into a temp directory.
+- Isolated candidate verification via git checkout-index into a temp directory.
 - Built-in `promote --manual` command for clean conditional phase promotion with audit receipt.
 
 v1.2.3 hardening:
@@ -29,6 +29,8 @@ from __future__ import annotations
 
 import argparse
 import contextlib
+from concurrent.futures import ThreadPoolExecutor, as_completed
+import threading
 import fcntl
 import hashlib
 import json
@@ -44,7 +46,7 @@ import time
 import types
 import uuid
 
-VERSION = "1.3.0"
+VERSION = "1.4.0-dev"
 SELF_DIR = Path(__file__).resolve().parent
 
 
@@ -79,18 +81,24 @@ class _LazyModule:
 
 
 verify = _LazyModule("verify")
+usage = _LazyModule("usage")
+parallel = _LazyModule("parallel")
 
 
 class Paused(Exception):
     pass
 
 
+class RetryableTimeout(Paused):
+    """A read-only command timed out. Only an explicit queue run may retry it."""
+
+
 class OrchestratorError(Exception):
     pass
 
 
 SCOPE_CRITERIA = (
-    "Request changes ONLY if ALL THREE conditions hold: "
+    "Request changes only when all three conditions hold: "
     "(1) violates an explicit acceptance criterion in the current Phase of TASKS.md or SPEC.md, "
     "(2) has a concrete, reproducible failure scenario, and "
     "(3) has direct evidence in the candidate tree. "
@@ -98,17 +106,16 @@ SCOPE_CRITERIA = (
 )
 
 DELTA_REVIEW_RULE = (
-    "DELTA-ONLY RE-REVIEW (Round 2+): Verify ONLY whether the frozen Round-1 findings below "
-    "are fixed and whether any regression was introduced. Do NOT introduce new unrelated edge-case "
-    "findings on Round 2+; place any new hardening ideas into `backlog` and approve if Round-1 "
-    "blockers are resolved and tests pass."
+    "Round 2+ review: verify the frozen Round-1 findings and check for regressions. "
+    "Approve when blockers are fixed and tests pass without regressions. Send unrelated ideas to backlog."
 )
 
 PROTECTED_PATHS = (".auto_dev", ".codex", "harness.json")
 
 BUILDER_GATE_RULE = (
-    "Do NOT modify harness.json, .auto_dev/ or .codex/: they are pinned, and the run pauses "
-    "for the owner if they change. Do not weaken or delete tests that belong to earlier phases."
+    "Keep harness.json, .auto_dev/ and .codex/ unchanged. Preserve earlier tests. "
+    "Do not access credentials, delete user data, incur charges, commit, push or publish. "
+    "Report any irreversible step for owner approval. Follow the owner's current task over skill suggestions."
 )
 
 DEFAULT_BUDGETS = {
@@ -116,6 +123,7 @@ DEFAULT_BUDGETS = {
     "max_verify_failures": 2,
     "max_advisor_attempts": 5,
     "max_phase_cli_calls": 20,
+    "max_phase_tokens": 0,
     "max_hook_blocks": 3,
     "cli_timeout_seconds": 1800,
     "test_timeout_seconds": 900,
@@ -200,7 +208,7 @@ def _kill_group(proc: subprocess.Popen):
 
 def run_bounded(cmd: list[str], *, cwd: Path, timeout: float, env: dict | None = None,
                 input_text: str | None = None, stdout_path: Path | None = None,
-                stderr_path: Path | None = None) -> tuple[int | None, str, str, bool]:
+                stderr_path: Path | None = None, cancel=None) -> tuple[int | None, str, str, bool]:
     """Run cmd in its own process group with a hard timeout.
 
     stdout and stderr go to two separate files as they are produced (temp files
@@ -212,29 +220,41 @@ def run_bounded(cmd: list[str], *, cwd: Path, timeout: float, env: dict | None =
     with contextlib.ExitStack() as stack:
         out_sink = stack.enter_context(open(stdout_path, "w+b") if stdout_path else tempfile.TemporaryFile())
         err_sink = stack.enter_context(open(stderr_path, "w+b") if stderr_path else tempfile.TemporaryFile())
+        stdin = subprocess.DEVNULL
+        if input_text is not None:
+            # A worker can start reading after several cancellation polls.
+            # A seekable input preserves the entire prompt across wait timeouts.
+            stdin = stack.enter_context(tempfile.TemporaryFile())
+            stdin.write(input_text.encode("utf-8"))
+            stdin.seek(0)
         proc = subprocess.Popen(
             cmd,
             cwd=str(cwd),
             env=env,
-            stdin=subprocess.PIPE if input_text is not None else subprocess.DEVNULL,
+            stdin=stdin,
             stdout=out_sink,
             stderr=err_sink,
             start_new_session=True,
         )
         timed_out = False
         try:
-            proc.communicate(input=input_text.encode("utf-8") if input_text is not None else None,
-                             timeout=timeout)
+            deadline = time.monotonic() + timeout
+            while True:
+                if cancel is not None and cancel.is_set():
+                    raise Paused("Parallel batch cancelled")
+                remaining = max(0, deadline - time.monotonic())
+                try:
+                    proc.wait(timeout=min(0.25, remaining) if cancel is not None else remaining)
+                    break
+                except subprocess.TimeoutExpired:
+                    if time.monotonic() >= deadline:
+                        raise
         except subprocess.TimeoutExpired:
             timed_out = True
             _kill_group(proc)
         except BaseException:
             _kill_group(proc)
             raise
-        finally:
-            if proc.stdin:
-                with contextlib.suppress(OSError):
-                    proc.stdin.close()
         out_sink.seek(0)
         err_sink.seek(0)
         # Universal newlines, as subprocess's text=True gave in v1.2.2.
@@ -391,6 +411,18 @@ class Harness:
             return f"its previous_tree {str(prev)[:12]} does not exist in this repository"
         return None
 
+    def assert_checkout(self, state: dict):
+        branch = self.git("symbolic-ref", "--short", "-q", "HEAD", check=False)
+        if (not branch or branch != state.get("branch") or
+                (self.cfg.get("branch") and branch != self.cfg["branch"]) or
+                self.git("rev-parse", "HEAD") != state["base"]):
+            raise Paused(f"Checkout changed. Restore {state.get('branch')} at {state['base']} before resuming.")
+
+    def assert_candidate(self, state: dict, tree: str):
+        self.assert_checkout(state)
+        if self.snapshot_tree() != tree:
+            raise Paused("Working tree changed during verification or review. Inspect and resume for re-verification.")
+
     def require_usable_state(self, state: dict):
         problem = self.state_problem(state)
         if problem:
@@ -404,6 +436,7 @@ class Harness:
                 f"State is at Phase {state.get('phase')}, which harness.json no longer defines "
                 f"(phases: {self.phase_ids}). Restore the phase or run `orchestrator.py reset --yes`."
             )
+        self.assert_checkout(state)
         # Keep the trees this state depends on reachable, so `git gc` cannot prune them.
         self.save_ref("state-previous-tree", state["previous_tree"])
 
@@ -478,6 +511,8 @@ class Harness:
 
     def budget(self, key: str, env_override: str) -> int:
         raw = os.environ.get(env_override) or self.cfg.get("budgets", {}).get(key, DEFAULT_BUDGETS[key])
+        if type(raw) not in (int, str):
+            raise OrchestratorError(f"Budget {key} must be an integer, got {raw!r}")
         try:
             value = int(raw)
         except (TypeError, ValueError) as err:
@@ -487,10 +522,17 @@ class Harness:
             raise OrchestratorError(f"Budget {key} must be >= {minimum}, got {value}")
         return value
 
-    def check_cli_budget(self, state: dict):
+    def token_limit(self):
+        return self.budget("max_phase_tokens", "AUTO_DEV_MAX_PHASE_TOKENS")
+
+    def check_cli_budget(self, state: dict, count: int = 1):
+        try:
+            usage.guard(state, self.token_limit())
+        except ValueError as err:
+            raise Paused(str(err)) from err
         max_calls = self.budget("max_phase_cli_calls", "AUTO_DEV_MAX_PHASE_CLI_CALLS")
         used = int(state.get("phase_cli_calls", 0))
-        if used >= max_calls:
+        if used + count > max_calls:
             raise Paused(
                 f"Reached max CLI calls ({max_calls}) for Phase {state['phase']}. "
                 "Inspect logs/state before raising AUTO_DEV_MAX_PHASE_CLI_CALLS."
@@ -517,7 +559,69 @@ class Harness:
 
     def invoke_role(self, state: dict, role: str, prompt: str, schema: dict | None = None,
                     run_id: str | None = None) -> str:
-        self.check_cli_budget(state)
+        self.assert_checkout(state)
+        tree = None if role == "builder" else self.snapshot_tree()
+        job = {"id": role, "prompt": prompt, "cwd": self.repo, "call_id": run_id}
+        result = self.invoke_batch(state, role, [job], schema)[0]
+        if tree is not None:
+            self.assert_candidate(state, tree)
+            if not result:
+                raise Paused(f"{role} returned no final message")
+        return result
+
+    def invoke_batch(self, state, role, jobs, schema=None):
+        """Reserve a whole batch once. Only the locked parent mutates state."""
+        self.assert_checkout(state)
+        self.check_cli_budget(state, len(jobs))
+        batch = []
+        for job in jobs:
+            call_id = job.get("call_id") or uuid.uuid4().hex[:16]
+            info = self.role_config(role)
+            runner = self.prepare_call(state, role, job, call_id, schema)
+            batch.append((call_id, runner))
+            usage.start(state, call_id, role, info["model"], info["effort"])
+            state["usage"][call_id]["job"] = job["id"]
+            state["phase_cli_calls"] = int(state.get("phase_cli_calls", 0)) + 1
+        self.save_state(state)
+
+        cancel = threading.Event() if len(batch) > 1 else None
+        finished = {}
+        missing = set()
+
+        def execute(call):
+            key, run = call
+            try:
+                finished[key] = run(cancel)
+            except FileNotFoundError as err:
+                missing.add(key)
+                raise OrchestratorError(f"Codex CLI not found ({self.codex_bin!r}). Install it or set CODEX_CLI_BIN.") from err
+
+        try:
+            if cancel is None:
+                execute(batch[0])
+            else:
+                with ThreadPoolExecutor(max_workers=len(batch)) as pool:
+                    try:
+                        pending = [pool.submit(execute, call) for call in batch]
+                        for future in as_completed(pending):
+                            future.result()
+                    finally:
+                        cancel.set()
+        finally:
+            for call_id, _ in batch:
+                if call_id in missing:
+                    state["phase_cli_calls"] -= 1
+                    del state["usage"][call_id]
+                    continue
+                run_dir = self.state_dir / f"p{state['phase']}-{role}-{call_id}"
+                fallback = usage.finish(state, call_id, run_dir / "cli.stdout.log", call_id in finished)
+                if call_id in finished and finished[call_id] is None:
+                    finished[call_id] = fallback
+            self.save_state(state)
+        self.assert_checkout(state)
+        return [finished[key] for key, _ in batch]
+
+    def prepare_call(self, state, role, job, call_id, schema):
         role_cfg = self.role_config(role)
         model = role_cfg["model"]
         effort = role_cfg["effort"]
@@ -525,7 +629,6 @@ class Harness:
         timeout = self.budget("cli_timeout_seconds", "AUTO_DEV_CLI_TIMEOUT")
         print(f"Phase {phase}: {role} · {model} · {effort}", flush=True)
 
-        call_id = run_id or uuid.uuid4().hex[:12]
         run_dir = self.state_dir / f"p{phase}-{role}-{call_id}"
         run_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
         result_file = run_dir / "result.txt"
@@ -533,7 +636,7 @@ class Harness:
         stdout_file = run_dir / "cli.stdout.log"
         stderr_file = run_dir / "cli.stderr.log"
 
-        cmd = [*shlex.split(self.codex_bin), "exec"]
+        cmd = [*shlex.split(self.codex_bin), "exec", "--json"]
         forced = self.cfg.get("auth", {}).get("forced_login_method")
         if forced:
             cmd += ["-c", f'forced_login_method="{forced}"']
@@ -550,7 +653,7 @@ class Harness:
         # The Stop Hook only gates sessions that carry these variables. Read-only
         # roles cannot fix tests, so they never get them and the hook lets them stop.
         hook_env = {}
-        if role == "builder":
+        if role == "builder" and job["cwd"] == self.repo:
             hook_env = {
                 "AUTO_DEV_RUN_ID": call_id,
                 "AUTO_DEV_PHASE": str(phase),
@@ -562,39 +665,24 @@ class Harness:
         # also stops a stale AUTO_DEV_RUN_ID in the shell from arming the hook.
         stripped = {k: v for k, v in os.environ.items() if not k.startswith("AUTO_DEV_")}
 
-        state["phase_cli_calls"] = int(state.get("phase_cli_calls", 0)) + 1
-        self.save_state(state)
+        def execute(cancel):
+            try:
+                code, _, _, timed_out = run_bounded(
+                    cmd, cwd=job["cwd"], env=self.clean_env(hook_env, base=stripped),
+                    input_text=job["prompt"], timeout=timeout, stdout_path=stdout_file,
+                    stderr_path=stderr_file, cancel=cancel,
+                )
+            finally:
+                self._write_cli_log(log_file, stdout_file, stderr_file)
+            if timed_out:
+                error = Paused if role == "builder" else RetryableTimeout
+                raise error(f"{role} CLI timed out after {timeout}s (cli_timeout_seconds) and was terminated. "
+                            f"Inspect {log_file}")
+            if code != 0:
+                raise Paused(f"{role} CLI exited {code}. Inspect {log_file}")
+            return result_file.read_text(encoding="utf-8").strip() if result_file.exists() else None
 
-        try:
-            returncode, stdout, stderr, timed_out = run_bounded(
-                cmd,
-                cwd=self.repo,
-                env=self.clean_env(hook_env, base=stripped),
-                input_text=prompt,
-                timeout=timeout,
-                stdout_path=stdout_file,
-                stderr_path=stderr_file,
-            )
-        except FileNotFoundError as err:
-            state["phase_cli_calls"] -= 1
-            self.save_state(state)
-            raise OrchestratorError(
-                f"Codex CLI not found ({cmd[0]!r}). Install it or set CODEX_CLI_BIN."
-            ) from err
-        finally:
-            # Every exit path (including interrupts): cli.log in the v1.2.2 format,
-            # built from the live files, which stay in place.
-            self._write_cli_log(log_file, stdout_file, stderr_file)
-        if timed_out:
-            raise Paused(
-                f"{role} CLI timed out after {timeout}s (cli_timeout_seconds) and was terminated. "
-                f"Inspect {log_file}"
-            )
-        if returncode != 0:
-            raise Paused(f"{role} CLI exited {returncode}. Inspect {log_file}")
-        if result_file.exists():
-            return result_file.read_text(encoding="utf-8").strip()
-        return stdout.strip()
+        return execute
 
     @staticmethod
     def _write_cli_log(log_file: Path, stdout_file: Path, stderr_file: Path):
@@ -645,6 +733,27 @@ class Harness:
                 )
             return returncode == 0, output.strip()
 
+    def acceptance(self, state: dict):
+        """Only publish a green ref for a verified candidate with non-empty checklists."""
+        phase = state["phase"]
+        tree = self.snapshot_tree()
+        self.assert_harness_intact(state, tree)
+        task_file = self.cfg.get("tasks_file", "TASKS.md")
+        tasks = self.git("show", f"{tree}:{task_file}", check=False)
+        if verify.checklist_counts(tasks, phase)[1]:
+            passed, output = self.verify_isolated(state, tree, phase, mode="all-suites")
+            if not passed:
+                return tree, False, output
+            self.assert_candidate(state, tree)
+            if self.auto_check_tasks(phase):
+                tree = self.snapshot_tree()
+        passed, output = self.verify_isolated(state, tree, phase, mode="checklist")
+        self.assert_candidate(state, tree)
+        if passed:
+            self.save_ref(f"p{phase}-last-green", tree)
+            state["last_green_tree"] = tree
+        return tree, passed, output
+
     def read_project_context(self) -> tuple[str, str]:
         spec = (self.repo / self.cfg.get("spec_file", "docs/SPEC.md")).read_text(encoding="utf-8")
         tasks = (self.repo / self.cfg.get("tasks_file", "TASKS.md")).read_text(encoding="utf-8")
@@ -659,12 +768,31 @@ class Harness:
             raise Paused(f"Invalid decision receipt: {data!r}")
         if not isinstance(data.get("findings"), str):
             raise Paused("Invalid decision receipt: missing findings string")
+        if "revise" in allowed:
+            schema = PLAN_SCHEMA
+        elif "repair" in allowed:
+            schema = TRIAGE_SCHEMA
+        else:
+            schema = REVIEW_SCHEMA
+        if set(data) != set(schema["required"]):
+            raise Paused("Invalid decision receipt: unexpected or missing fields")
+        for key, spec in schema["properties"].items():
+            if spec["type"] == "array" and (
+                    not isinstance(data[key], list) or
+                    not all(isinstance(item, str) and item.strip() for item in data[key])):
+                raise Paused(f"Invalid decision receipt: expected an array of non-empty strings for {key}")
+        if data["decision"] in ("changes_requested", "revise", "repair", "stop") and not data["findings"].strip():
+            raise Paused("Invalid decision receipt: missing explanation")
+        if data["decision"] == "changes_requested" and not data["blocked_criteria"]:
+            raise Paused("Invalid decision receipt: no blocked criteria")
+        if data["decision"] == "approve" and data.get("amendments"):
+            raise Paused("Invalid decision receipt: approval contradicts plan amendments")
         return data
 
     def init_state(self) -> dict:
         branch = self.git("rev-parse", "--abbrev-ref", "HEAD")
         expected = self.cfg.get("branch")
-        if expected and branch != expected:
+        if branch == "HEAD" or (expected and branch != expected):
             raise OrchestratorError(f"Expected branch {expected!r}, found {branch!r}")
         base_commit = self.git("rev-parse", "HEAD")
         base_tree = self.snapshot_tree()
@@ -682,7 +810,7 @@ class Harness:
             "advisor_attempt": 0,
             "phase_cli_calls": 0,
             "previous_tree": base_tree,
-            "last_green_tree": base_tree,
+            "last_green_tree": None,
             "candidate": base_tree,
             "feedback": "",
             "history": [],
@@ -693,6 +821,7 @@ class Harness:
         return state
 
     def promote_state(self, state: dict, candidate: str, policy: str):
+        self.assert_candidate(state, candidate)
         phase = state["phase"]
         state["history"].append(
             {
@@ -708,6 +837,7 @@ class Harness:
         self.save_ref("state-previous-tree", candidate)
         idx = self.phase_ids.index(phase)
         state.pop("final_rejection", None)
+        state.update(retryable=False, pause_reason=None)
         if idx + 1 >= len(self.phase_ids):
             state.update(stage="completed", candidate=candidate, previous_tree=candidate, last_green_tree=candidate)
         else:
@@ -755,18 +885,39 @@ class Harness:
         self.ensure_baseline(state)
         return state
 
+    @contextlib.contextmanager
+    def record_run(self, state):
+        state.update(retryable=False, pause_reason=None)
+        self.save_state(state)
+        try:
+            yield
+        except (Paused, OrchestratorError, KeyboardInterrupt) as err:
+            state["retryable"] = isinstance(err, RetryableTimeout)
+            state["pause_reason"] = str(err)[:1000] or "Interrupted"
+            self.save_state(state)
+            raise
+
     def run_loop(self, fresh: bool = False):
-        with self.locked():
-            state = self.open_state(fresh)
+        with self.locked(), self.record_run(state := self.open_state(fresh)):
             if state["stage"] != "completed":
                 self.assert_harness_intact(state, self.snapshot_tree())
+                for phase_cfg in self.phases:
+                    if "builders" in phase_cfg:
+                        try:
+                            parallel.validate(self, phase_cfg, phase_cfg["builders"])
+                        except ValueError as err:
+                            raise OrchestratorError(str(err)) from err
             while state["stage"] != "completed":
+                self.assert_checkout(state)
                 # Re-read each step: auto-checking edits TASKS.md, and later
                 # phases must see the boxes earlier phases have ticked.
                 spec, tasks = self.read_project_context()
                 phase = state["phase"]
                 stage = state["stage"]
 
+                if stage == "build_in_flight":
+                    raise Paused("Builder outcome unknown. Inspect the checkout and receipts, then use "
+                                 "`recover --retry` or `recover --verify`. No automatic replay.")
                 if stage == "advisor_build_in_flight":
                     raise Paused(
                         "Advisor repair outcome unknown (the previous run was interrupted mid-repair); "
@@ -788,12 +939,9 @@ class Harness:
                         "1" if self.cfg.get("budgets", {}).get("auto_accept_on_green_cap", False) else "0",
                     ) == "1"
                     if int(state.get("advisor_attempt", 0)) >= max_adv:
-                        cur_tree = self.snapshot_tree()
                         if auto_green:
-                            ok_green, green_out = self.verify_isolated(state, cur_tree, phase, mode="all-suites")
+                            cur_tree, ok_green, green_out = self.acceptance(state)
                             if ok_green:
-                                if self.auto_check_tasks(phase):
-                                    cur_tree = self.snapshot_tree()
                                 warnings = self.gate_warnings(state, cur_tree)
                                 if state.get("final_rejection"):
                                     # Green tests do not answer the advisor's final findings.
@@ -868,24 +1016,37 @@ class Harness:
 
                 if stage in ("build", "advisor_build"):
                     escalated = stage == "advisor_build"
-                    if escalated:
-                        state["stage"] = "advisor_build_in_flight"
-                        self.save_state(state)
+                    phase_cfg = self.phases[self.phase_ids.index(phase)]
+                    builders = phase_cfg.get("builders") if not (
+                        escalated or state.get("build_sessions") or state.get("feedback")) else None
+                    self.check_cli_budget(state, len(builders) if builders else 1)
+                    before = self.snapshot_tree()
+                    self.assert_harness_intact(state, before)
+                    state["stage"] = stage + "_in_flight"
+                    self.save_state(state)
                     run_id = uuid.uuid4().hex[:16]
+                    test_goal = ("Run checks relevant to your partition. The coordinator verifies the combined work."
+                                 if builders else f"Pass `.auto_dev/verify.sh {phase} --suite-only`.")
                     build_prompt = (
-                        f"Implement Phase {phase} according to the plan and pass `.auto_dev/verify.sh {phase} --suite-only` (TASKS.md boxes are checked automatically once tests pass).\n"
+                        f"Implement Phase {phase} according to the plan. {test_goal} Leave checklist updates to the harness.\n"
                         f"{BUILDER_GATE_RULE}\n"
                         f"Plan:\n{state['brief']}\n"
                         f"Investigation notes:\n{state.get('context', '')}\n"
                         f"Feedback:\n{state.get('feedback', '')}\nTASKS:\n{tasks}"
                     )
                     try:
-                        self.invoke_role(state, "builder", build_prompt, run_id=run_id)
+                        if builders:
+                            def dispatch(jobs):
+                                return self.invoke_batch(state, "builder", jobs)
+                            print(parallel.run(self, state, builders, build_prompt, dispatch), flush=True)
+                        else:
+                            self.invoke_role(state, "builder", build_prompt, run_id=run_id)
+                    except (ValueError, RuntimeError, OSError) as err:
+                        raise Paused(f"Builder integration paused: {err}") from err
                     except (Paused, OrchestratorError):
-                        # The CLI failed, timed out or was never started: the outcome is
-                        # known (no finished repair), so the same repair can be replayed.
-                        if escalated:
-                            state["stage"] = "advisor_build"
+                        # Uncertain or partially written output must be explicitly recovered.
+                        if not builders and self.snapshot_tree() == before:
+                            state["stage"] = stage
                             self.save_state(state)
                         raise
                     state["build_sessions"] = int(state.get("build_sessions", 0)) + 1
@@ -912,16 +1073,7 @@ class Harness:
 
                 if stage in ("verify", "advisor_verify"):
                     escalated = stage == "advisor_verify"
-                    candidate = self.snapshot_tree()
-                    suites_ok, verify_out = self.verify_isolated(state, candidate, phase, mode="all-suites")
-                    if suites_ok:
-                        if self.auto_check_tasks(phase):
-                            candidate = self.snapshot_tree()
-                        state["last_green_tree"] = candidate
-                        self.save_ref(f"p{phase}-last-green", candidate)
-                        ok, verify_out = self.verify_isolated(state, candidate, phase, mode="checklist")
-                    else:
-                        ok = False
+                    candidate, ok, verify_out = self.acceptance(state)
                     if not ok:
                         feedback = f"Isolated verification failed:\n{verify_out[-1200:]}"
                         if escalated:
@@ -943,6 +1095,7 @@ class Harness:
                         self.save_state(state)
                         continue
 
+                    _, tasks = self.read_project_context()
                     state["verify_failures"] = 0
                     state["candidate"] = candidate
                     self.save_ref(f"p{phase}-candidate-{state['reviews'] + 1}", candidate)
@@ -975,7 +1128,9 @@ class Harness:
                             f"Diff stat vs previous_tree:\n{diff_stat}\n"
                             f"Isolated verifier output:\n{verify_out[-1000:]}\nTASKS:\n{tasks}"
                         )
+                    self.assert_candidate(state, candidate)
                     raw = self.invoke_role(state, role, review_prompt, schema=REVIEW_SCHEMA)
+                    self.assert_candidate(state, candidate)
                     decision = self.parse_json_decision(raw, ("approve", "changes_requested"))
                     state["reviews"] = int(state.get("reviews", 0)) + 1
                     receipt = {
@@ -1032,17 +1187,15 @@ class Harness:
         phase = state["phase"]
         if "context" not in state:
             investigate_prompt = (
-                f"Investigate the repository for Phase {phase}. Do NOT write code, do NOT modify files and "
-                "do NOT write an implementation plan. Report concise notes only: the files and modules "
-                "that are relevant, existing interfaces and conventions to follow, how the tests are "
-                "organised and run, and constraints or risks stated in the SPEC for this phase.\n"
+                f"Investigate the repository for Phase {phase}. Return concise read-only notes on relevant "
+                "interfaces, conventions, tests and spec risks. Leave planning to the planner.\n"
                 f"SPEC:\n{spec}\nTASKS:\n{tasks}"
             )
             state["context"] = self.invoke_role(state, "coordinator", investigate_prompt)
             self.save_state(state)
         if "plan_draft" not in state:
             plan_prompt = (
-                f"Write the implementation plan for Phase {phase} only. Do NOT write code or modify files. "
+                f"Write the implementation plan for Phase {phase} only. Stay read-only. "
                 f"Cover every Phase {phase} checklist item and nothing beyond it: the changes per file, "
                 "the tests to add, and how each acceptance criterion will be shown to pass.\n"
                 f"Investigation notes:\n{state['context']}\nSPEC:\n{spec}\nTASKS:\n{tasks}"
@@ -1052,11 +1205,9 @@ class Harness:
         brief = state["plan_draft"]
         if self.gate_enabled("plan"):
             gate_prompt = (
-                f"Gate the implementation plan for Phase {phase} before it closes. You are the advisor: "
-                "do NOT write code. Approve if the plan covers every Phase checklist item and SPEC "
-                "acceptance criterion for this phase without expanding scope. Otherwise return `revise` "
-                "with concrete `amendments`; each amendment must fix a missing or wrong step tied to an "
-                "explicit criterion or a clear correctness risk. Do not add scope or polish.\n"
+                f"Gate the implementation plan for Phase {phase}. Stay read-only. Approve exact coverage of "
+                "the phase checklist and SPEC. Otherwise return `revise` with concrete amendments tied to "
+                "missing criteria or clear correctness risks. Exclude polish and scope additions.\n"
                 f"Plan:\n{brief}\nInvestigation notes:\n{state['context']}\nSPEC:\n{spec}\nTASKS:\n{tasks}"
             )
             raw = self.invoke_role(state, "advisor_plan", gate_prompt, schema=PLAN_SCHEMA)
@@ -1105,7 +1256,7 @@ class Harness:
         )
         prompt = (
             f"Final review of the whole work before the run completes (all phases, candidate tree {candidate}). "
-            "You are the advisor: do NOT write code. Approve unless the work as a whole violates an explicit "
+            "Stay read-only. Approve unless the work as a whole violates an explicit "
             "acceptance criterion in SPEC.md or TASKS.md, with a concrete reproducible failure and direct "
             "evidence in the candidate tree, or earlier phases were regressed or their tests weakened. "
             "Put everything else in `backlog`. For every blocking item, cite the criterion in `blocked_criteria`.\n"
@@ -1115,6 +1266,7 @@ class Harness:
             f"SPEC:\n{spec}\nTASKS:\n{tasks}"
         )
         raw = self.invoke_role(state, "advisor_final", prompt, schema=REVIEW_SCHEMA)
+        self.assert_candidate(state, candidate)
         decision = self.parse_json_decision(raw, ("approve", "changes_requested"))
         receipt = {
             "phase": phase,
@@ -1176,6 +1328,8 @@ class Harness:
                 "build_sessions",
                 "advisor_attempt",
                 "phase_cli_calls",
+                "pause_reason",
+                "retryable",
                 "last_green_tree",
                 "candidate",
                 "harness_baseline",
@@ -1186,6 +1340,17 @@ class Harness:
         problem = self.state_problem(state)
         if problem:
             summary["state_problem"] = f"State does not belong to this repository: {problem}"
+        # Status must never import an unpinned helper from a changed checkout.
+        baseline = state.get("harness_baseline")
+        if not problem and baseline:
+            expected = self.git("rev-parse", "--verify", f"{baseline}:.auto_dev/usage.py", check=False)
+            actual = self.git("hash-object", "--no-filters", str(SELF_DIR / "usage.py"), check=False)
+            if expected and expected == actual:
+                limit = self.token_limit()
+                totals = usage.summary(state, limit)
+                totals["remaining_tokens"] = (max(0, limit - totals["total_tokens"])
+                                              if limit and totals["complete"] else None)
+                summary["usage"] = totals
         print(json.dumps(summary, indent=2, ensure_ascii=False))
 
     def require_state(self) -> dict:
@@ -1202,12 +1367,7 @@ class Harness:
                 raise OrchestratorError("All configured phases are already completed; nothing to promote.")
             self.ensure_baseline(state)
             phase = state["phase"]
-            candidate = self.snapshot_tree()
-            ok, out = self.verify_isolated(state, candidate, phase, mode="all-suites")
-            if ok:
-                if self.auto_check_tasks(phase):
-                    candidate = self.snapshot_tree()
-                ok, out = self.verify_isolated(state, candidate, phase, mode="checklist")
+            candidate, ok, out = self.acceptance(state)
             if not ok:
                 raise OrchestratorError(f"Cannot manually promote: Phase {phase} checklist failed:\n{out}")
             for warning in self.gate_warnings(state, candidate):
@@ -1231,7 +1391,9 @@ class Harness:
         with self.locked():
             state = self.require_state()
             stage = state["stage"]
-            if stage == "advisor_build_in_flight":
+            if stage == "build_in_flight":
+                new_stage = "build" if action == "retry" else "verify"
+            elif stage == "advisor_build_in_flight":
                 new_stage = "advisor_build" if action == "retry" else "advisor_verify"
             elif stage == "advisor_stopped" and action == "retry":
                 new_stage = "handoff"
@@ -1325,9 +1487,9 @@ def main() -> int:
                            help="Start from the first phase even if state for this repository exists under another path")
     p_prom = sub.add_parser("promote")
     p_prom.add_argument("--manual", required=True, help="Audit reason for owner conditional promotion")
-    p_rec = sub.add_parser("recover", help="Leave the advisor_build_in_flight / advisor_stopped stage")
+    p_rec = sub.add_parser("recover", help="Recover interrupted builders or stopped triage")
     rec_mode = p_rec.add_mutually_exclusive_group(required=True)
-    rec_mode.add_argument("--retry", action="store_true", help="Replay the advisor repair (or request a new triage)")
+    rec_mode.add_argument("--retry", action="store_true", help="Replay the build or repair, or request a new triage")
     rec_mode.add_argument("--verify", action="store_true", help="Treat the working tree as the finished repair")
     p_rec.add_argument("--reason", default="", help="Audit note")
     p_pin = sub.add_parser("pin", help="Accept current harness.json/.auto_dev/.codex as the protected baseline")
diff --git a/.auto_dev/parallel.py b/.auto_dev/parallel.py
new file mode 100644
index 0000000000000000000000000000000000000000..26c2e1e63dbf8cabbea6e9aae1e6dd7f3853f044
--- /dev/null
+++ b/.auto_dev/parallel.py
@@ -0,0 +1,192 @@
+"""Isolate one explicitly partitioned build. Only the coordinator owns state and review."""
+from __future__ import annotations
+
+import json
+import os
+from pathlib import Path
+import re
+import subprocess
+import sys
+import tempfile
+import unicodedata
+
+
+def _overlap(left: str, right: str) -> bool:
+    return left == right or left.startswith(right + "/") or right.startswith(left + "/")
+
+
+def _fold(path: str) -> str:
+    # Also reject ambiguous ownership on case-insensitive and normalizing filesystems.
+    return unicodedata.normalize("NFC", path).casefold()
+
+
+def validate(h, phase, builders):
+    """Validate the optional phase partition before any CLI calls are made."""
+    if not isinstance(builders, list) or not 2 <= len(builders) <= 4:
+        raise ValueError("Parallel builds require two to four builders")
+    phase_id = int(phase["id"] if isinstance(phase, dict) else phase)
+    blocked = [".git", ".auto_dev", ".codex", "harness.json",
+               h.cfg.get("spec_file", "docs/SPEC.md"), h.cfg.get("tasks_file", "TASKS.md")]
+    for earlier in h.cfg["phases"]:
+        if int(earlier["id"]) < phase_id:
+            blocked.extend(earlier.get("test_paths", []))
+    occupied = [_fold(Path(p).as_posix()) for p in blocked]
+    names = set()
+    for spec in builders:
+        if not isinstance(spec, dict) or set(spec) != {"id", "task", "paths"}:
+            raise ValueError("Each builder needs exactly id, task and paths")
+        name = spec["id"]
+        if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,47}", name)
+                or name.lower() in names):
+            raise ValueError("Builder IDs must be unique short identifiers")
+        names.add(name.lower())
+        if not isinstance(spec["task"], str) or not spec["task"].strip():
+            raise ValueError(f"{name}: missing task")
+        if not isinstance(spec["paths"], list) or not spec["paths"]:
+            raise ValueError(f"{name}: missing paths")
+        for raw in spec["paths"]:
+            if not isinstance(raw, str) or not raw or not raw.isprintable():
+                raise ValueError(f"{name}: invalid path")
+            path = raw.removesuffix("/")
+            if (not path or path.startswith("/") or any(c in path for c in "\\*?[]")
+                    or any(part.casefold() in ("", ".", "..", ".git") for part in path.split("/"))):
+                raise ValueError(f"{name}: paths must be literal repository-relative paths")
+            key = _fold(path)
+            if any(_overlap(key, other) for other in occupied):
+                raise ValueError(f"{name}: overlapping or protected path {path!r}")
+            occupied.append(key)
+
+
+def _git(cwd, *args, data=None, index=None, allowed=(0,)):
+    env = os.environ.copy()
+    for var in ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE"):
+        env.pop(var, None)
+    if index is not None:
+        env["GIT_INDEX_FILE"] = str(index)
+    result = subprocess.run(["git", "-c", "core.hooksPath=/dev/null", *args], cwd=cwd,
+                            input=data, capture_output=True, env=env)
+    if result.returncode not in allowed:
+        detail = result.stderr.decode(errors="replace").strip()[-1000:]
+        raise RuntimeError(f"git {args[0]} failed: {detail}")
+    return result.stdout
+
+
+def _branch(cwd):
+    # symbolic-ref returns 1 for a detached HEAD.
+    return os.fsdecode(_git(cwd, "symbolic-ref", "-q", "HEAD", allowed=(0, 1))).strip()
+
+
+def _patch(repo, base, tree, spec):
+    # Disable rename detection so that both ends must be owned by the same job.
+    diff = ("diff-tree", "-r", "--no-renames", "--no-ext-diff", "--no-textconv")
+    raw = _git(repo, *diff, "--raw", "-z", base, tree, "--")
+    records = iter(raw.split(b"\0")[:-1])
+    roots = [p.removesuffix("/") for p in spec["paths"]]
+    for header in records:
+        path = os.fsdecode(next(records))
+        if not any(path == root or path.startswith(root + "/") for root in roots):
+            raise ValueError(f"{spec['id']}: out-of-scope change {path!r}")
+        if header.split()[1] not in (b"000000", b"100644", b"100755"):
+            raise ValueError(f"{spec['id']}: unsupported file type at {path!r}")
+    return _git(repo, *diff, "-p", "--full-index", "--binary", "--src-prefix=a/", "--dst-prefix=b/",
+                base, tree, "--")
+
+
+def _record(directory, manifest):
+    temporary = directory / "manifest.tmp"
+    temporary.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
+    temporary.replace(directory / "manifest.json")
+
+
+def _capture(h, directory, manifest, job):
+    cwd = job["cwd"]
+    _git(cwd, "add", "-A")
+    tree = _git(cwd, "write-tree").strip().decode()
+    h.save_ref(f"{directory.name}-job-{job['id']}", tree)
+    manifest["trees"][job["id"]] = tree
+    _record(directory, manifest)
+
+
+def run(h, state, builders, prompt, dispatch) -> str:
+    """Dispatch once under the caller's lock. The caller controls retries and budgets."""
+    phase = state["phase"]
+    validate(h, phase, builders)
+    if h.state_dir.resolve().is_relative_to(h.repo.resolve()):
+        raise ValueError("Parallel build state must be outside the checkout")
+    base = h.snapshot_tree()
+    h.assert_harness_intact(state, base)
+    head = _git(h.repo, "rev-parse", "HEAD").strip().decode()
+    branch = _branch(h.repo)
+    directory = Path(tempfile.mkdtemp(prefix=f"p{phase}-parallel-", dir=h.state_dir.resolve()))
+    manifest = {"base": base, "head": head, "branch": branch, "builders": builders,
+                "trees": {}, "status": "preparing"}
+    _record(directory, manifest)
+    h.save_ref(directory.name + "-base", base)
+    jobs = []
+    try:
+        for spec in builders:
+            cwd = directory / ("work-" + spec["id"])
+            _git(h.repo, "worktree", "add", "--detach", "--no-checkout", str(cwd), head)
+            jobs.append({"id": spec["id"], "cwd": cwd, "prompt": (
+                f"{prompt}\n\nYou own only partition {spec['id']}: {spec['task']}\n"
+                f"Only change these literal paths or their descendants: {json.dumps(spec['paths'])}. "
+                "Do not edit checklists, Git metadata or other partitions. Do not commit, switch branches or push. "
+                "Other partitions are built separately. The coordinator tests the combined tree."
+            )})
+            # Earlier phases may have been promoted without committing their work.
+            _git(cwd, "read-tree", "--reset", "-u", base)
+        manifest["status"] = "dispatched"
+        _record(directory, manifest)
+        results = dispatch(jobs)
+        if not isinstance(results, list) or len(results) != len(jobs) or not all(
+                isinstance(result, str) for result in results):
+            raise RuntimeError("Incomplete parallel builder results")
+        for job in jobs:
+            _capture(h, directory, manifest, job)
+            if (_branch(job["cwd"]) or _git(job["cwd"], "rev-parse", "HEAD").strip().decode() != head):
+                raise RuntimeError(f"{job['id']}: worker committed or switched branches")
+        combined = b"".join(_patch(h.repo, base, manifest["trees"][spec["id"]], spec)
+                            for spec in builders)
+        index = directory / "merge.index"
+        _git(h.repo, "read-tree", base, index=index)
+        if combined:
+            _git(h.repo, "apply", "--cached", "--whitespace=nowarn", "-", data=combined, index=index)
+        candidate = _git(h.repo, "write-tree", index=index).strip().decode()
+        index.unlink()
+        h.assert_harness_intact(state, candidate)
+        h.save_ref(directory.name + "-candidate", candidate)
+        manifest.update(status="ready", candidate=candidate)
+        _record(directory, manifest)
+        if (_git(h.repo, "rev-parse", "HEAD").strip().decode() != head
+                or _branch(h.repo) != branch
+                or h.snapshot_tree() != base):
+            raise RuntimeError("Original checkout changed during parallel build")
+        if combined:
+            # Plain git apply checks the whole patch and leaves the user's index untouched.
+            _git(h.repo, "apply", "--whitespace=nowarn", "-", data=combined)
+        if h.snapshot_tree() != candidate:
+            raise RuntimeError("Applied tree differs from the combined candidate; inspect before recovery")
+        manifest["status"] = "applied"
+        _record(directory, manifest)
+        return f"Combined {len(jobs)} builders into {candidate}; evidence: {directory / 'manifest.json'}"
+    except BaseException as exc:
+        # Dispatch has stopped all workers. Preserve partial trees for inspection,
+        # never as proof of success or as input to an automatic retry.
+        if manifest["status"] == "dispatched":
+            for job in jobs:
+                if job["id"] not in manifest["trees"]:
+                    try:
+                        _capture(h, directory, manifest, job)
+                    except Exception as failure:
+                        manifest.setdefault("capture_errors", {})[job["id"]] = str(failure)
+        manifest.update(status="failed", error=str(exc) or type(exc).__name__)
+        _record(directory, manifest)
+        if isinstance(exc, (OSError, RuntimeError, ValueError)):
+            raise RuntimeError(f"{exc}; inspect {directory / 'manifest.json'}") from exc
+        raise
+    finally:
+        for job in jobs:
+            try:
+                _git(h.repo, "worktree", "remove", "--force", str(job["cwd"]))
+            except (RuntimeError, OSError) as cleanup:
+                print(f"Could not clean worktree {job['cwd']}: {cleanup}", file=sys.stderr)
diff --git a/.auto_dev/queue_runner.py b/.auto_dev/queue_runner.py
new file mode 100644
index 0000000000000000000000000000000000000000..b6de025b25b370dabf4bdb47853e59f6823dab74
--- /dev/null
+++ b/.auto_dev/queue_runner.py
@@ -0,0 +1,288 @@
+#!/usr/bin/env python3
+"""Opt-in, local queue for explicitly enrolled Harness checkouts."""
+from __future__ import annotations
+
+import argparse
+import contextlib
+import fcntl
+import hashlib
+import json
+import math
+import os
+from pathlib import Path
+import re
+import subprocess
+import sys
+import tempfile
+import time
+
+ORCHESTRATOR = Path(__file__).resolve().with_name("orchestrator.py")
+ROOT = Path(os.environ.get("CODEX_HARNESS_STATE_ROOT", Path.home() / ".local/state/codex-autodev-harness")).resolve()
+QUEUE = ROOT / "queue"
+
+
+def read_object(path):
+    value = json.loads(path.read_text(encoding="utf-8"))
+    if not isinstance(value, dict):
+        raise ValueError(f"Expected a JSON object in {path}")
+    return value
+
+
+def pin_tree(digest, repo, path):
+    """Pin verifier and hook sources, including untracked files and executable bits."""
+    if path.is_symlink():
+        raise ValueError(f"Symlink in protected inputs: {path}")
+    if path.is_dir():
+        for child in sorted(path.iterdir()):
+            if child.name != "__pycache__" and child.suffix not in (".pyc", ".pyo"):
+                pin_tree(digest, repo, child)
+    elif path.is_file():
+        digest.update(os.fsencode(path.relative_to(repo)) + b"\0")
+        digest.update((path.stat().st_mode & 0o111).to_bytes(2, "big"))
+        digest.update(hashlib.sha256(path.read_bytes()).digest())
+    else:
+        raise ValueError(f"Unexpected protected input: {path}")
+
+
+def identity(repo):
+    def git(*args):
+        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()
+
+    if Path(git("rev-parse", "--show-toplevel")).resolve() != repo or ROOT.is_relative_to(repo):
+        raise ValueError("Use a Git root and an external state directory")
+    branch = git("symbolic-ref", "--short", "HEAD")
+    head = git("rev-parse", "--verify", "HEAD^{commit}")
+    config_path = (repo / "harness.json").resolve()
+    if not config_path.is_relative_to(repo):
+        raise ValueError("harness.json must stay inside the project")
+    config = read_object(config_path)
+    phases = config.get("phases")
+    if branch != config.get("branch") or not isinstance(phases, list) or not phases:
+        raise ValueError("Expected the configured branch and at least one phase")
+    if any(not isinstance(p, dict) or not str(p.get("test_cmd") or "").strip() for p in phases):
+        raise ValueError("Each phase must have a test command")
+    digest = hashlib.sha256(json.dumps(config, sort_keys=True).encode())
+    for field, default in (("spec_file", "docs/SPEC.md"), ("tasks_file", "TASKS.md")):
+        path = (repo / config.get(field, default)).resolve()
+        if not path.is_relative_to(repo):
+            raise ValueError(f"{field} must stay inside the project")
+        body = path.read_text(encoding="utf-8")
+        if not body.strip():
+            raise ValueError(f"Empty {field}")
+        if field == "tasks_file":
+            # Auto-checking completed phases must not invalidate a retry.
+            body = re.sub(r"(?m)^([ \t]*(?:[-*+]|\d+[.)])[ \t]+\[)[xX]\]", r"\1 ]", body)
+        digest.update(hashlib.sha256(body.encode()).digest())
+    for protected in (repo / ".auto_dev", repo / ".codex"):
+        if protected.exists() or protected.is_symlink():
+            pin_tree(digest, repo, protected)
+    return dict(repo=str(repo), branch=branch, head=head, inputs=digest.hexdigest())
+
+
+def state_path(repo):
+    key = hashlib.sha256(os.fsencode(repo)).hexdigest()[:24]
+    return ROOT / key / "state.json"
+
+
+def checkpoint(task):
+    repo = Path(task["repo"])
+    if repo.resolve() != repo or identity(repo) != task:
+        raise ValueError("Queued checkout, branch, HEAD or project inputs changed")
+    path = state_path(repo)
+    if not path.exists():
+        return {}, None
+    stat = path.stat()
+    state = read_object(path)
+    if (state.get("repo_path"), state.get("branch"), state.get("base")) != (
+        str(repo), task["branch"], task["head"]
+    ) or not state.get("stage"):
+        raise ValueError("Harness state belongs to another checkout or base")
+    return state, (stat.st_ino, stat.st_mtime_ns)
+
+
+def check_resumable(state):
+    stage = state.get("stage", "")
+    if stage.endswith("_in_flight") or stage == "advisor_stopped":
+        raise ValueError("Interrupted or stopped work needs manual recovery")
+    if state.get("pause_reason") and state.get("retryable") is not True:
+        raise ValueError("Paused work needs manual inspection")
+
+
+@contextlib.contextmanager
+def lock():
+    QUEUE.mkdir(mode=0o700, parents=True, exist_ok=True)
+    with (QUEUE / "queue.lock").open("a") as handle:
+        fcntl.flock(handle, fcntl.LOCK_EX)
+        yield
+
+
+def save(path, item):
+    item["updated"] = time.time()
+    fd, name = tempfile.mkstemp(dir=QUEUE)
+    try:
+        with os.fdopen(fd, "w", encoding="utf-8") as handle:
+            json.dump(item, handle, sort_keys=True)
+            handle.flush()
+            os.fsync(handle.fileno())
+        os.replace(name, path)
+    finally:
+        Path(name).unlink(missing_ok=True)
+
+
+def entries():
+    return sorted(QUEUE.glob("*.json"), key=lambda path: read_object(path)["created"])
+
+
+def enqueue(repo):
+    task = identity(repo.resolve())
+    state, _ = checkpoint(task)
+    if state.get("stage") == "completed":
+        raise ValueError("This checkout already completed")
+    check_resumable(state)
+    job_id = hashlib.sha256(json.dumps(task, sort_keys=True).encode()).hexdigest()[:24]
+    path = QUEUE / (job_id + ".json")
+    with lock():
+        if path.exists():
+            if read_object(path)["status"] != "pending":
+                raise ValueError(f"Inspect job {job_id} and archive it before enrolling the same checkout again")
+        else:
+            for other in entries():
+                item = read_object(other)
+                if item["task"]["repo"] == task["repo"] and item["status"] in ("pending", "running"):
+                    raise ValueError("Checkout already has a pending or running job")
+            save(path, dict(task=task, status="pending", created=time.time(), attempts=0))
+    print(job_id)
+
+
+def archive(job_id):
+    """Retain the receipt without re-dispatching a completed or interrupted job."""
+    if not re.fullmatch(r"[0-9a-f]{24}", job_id):
+        raise ValueError("Expected the job ID printed by enqueue")
+    path = QUEUE / (job_id + ".json")
+    with lock():
+        item = read_object(path)
+        if item["status"] == "running":
+            try:
+                os.kill(item["worker"], 0)
+            except ProcessLookupError:
+                pass
+            else:
+                raise ValueError("Cannot archive a running worker")
+        if item["status"] == "pending":
+            raise ValueError("Pending jobs are still eligible for dispatch")
+        directory = QUEUE / "archive"
+        directory.mkdir(exist_ok=True, mode=0o700)
+        path.rename(directory / f"{job_id}-{time.time_ns()}.json")
+
+
+def dispatch(path, retries):
+    with lock():
+        item = read_object(path)
+        if item["status"] != "pending":
+            return True
+        # Claims survive process death. An uncertain outcome requires inspection.
+        item.update(status="running", worker=os.getpid())
+        save(path, item)
+    task = item["task"]
+    try:
+        for attempt in range(retries + 1):
+            state, before = checkpoint(task)
+            if state.get("stage") == "completed":
+                item.update(status="completed")
+                break
+            check_resumable(state)
+            if attempt and (state.get("retryable") is not True or before != last):
+                raise ValueError("Retry authorization changed")
+            item["attempts"] += 1
+            save(path, item)
+            result = subprocess.run(
+                [sys.executable, "-I", str(ORCHESTRATOR), "resume" if state else "run"],
+                cwd=task["repo"], env=dict(os.environ, CODEX_HARNESS_STATE_ROOT=str(ROOT)),
+            )
+            state, last = checkpoint(task)
+            item["exit"] = result.returncode
+            if result.returncode == 0 and state.get("stage") == "completed":
+                item.update(status="completed")
+                break
+            if (result.returncode != 2 or not state or last == before
+                    or state.get("retryable") is not True or attempt == retries):
+                item.update(status="attention", reason=state.get("pause_reason") or "Check Harness state")
+                break
+            time.sleep(2 ** attempt)
+    except (OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
+        item.update(status="attention", reason=str(exc))
+    except KeyboardInterrupt:
+        item.update(status="attention", reason="Interrupted; inspect before resuming")
+        raise
+    finally:
+        save(path, item)
+    return item["status"] == "completed"
+
+
+def watch(once, interval):
+    if not math.isfinite(interval) or interval <= 0:
+        raise ValueError("--interval must be positive")
+    while True:
+        rows = []
+        for path in entries():
+            item = read_object(path)
+            task = item["task"]
+            row = dict(id=path.stem, repo=task["repo"], status=item["status"], attempts=item["attempts"],
+                       updated=item["updated"], reason=item.get("reason"))
+            state_file = state_path(task["repo"])
+            if item["status"] == "running":
+                try:
+                    os.kill(item["worker"], 0)
+                except ProcessLookupError:
+                    row.update(status="attention", reason="Worker exited; inspect Harness state")
+            try:
+                state = read_object(state_file)
+            except FileNotFoundError:
+                state = {}
+            if state.get("base") == task["head"] and state.get("repo_path") == task["repo"]:
+                row.update(stage=state.get("stage"), phase=state.get("phase"),
+                           phase_cli_calls=state.get("phase_cli_calls"))
+            rows.append(row)
+        print(json.dumps(rows, ensure_ascii=False), flush=True)
+        if once:
+            return
+        time.sleep(interval)
+
+
+def main():
+    parser = argparse.ArgumentParser(description=__doc__)
+    commands = parser.add_subparsers(dest="command", required=True)
+    add = commands.add_parser("enqueue", help="Enroll one checkout at its current HEAD and print the job ID")
+    add.add_argument("repo", type=Path)
+    done = commands.add_parser("archive", help="File a reviewed job receipt without resuming it")
+    done.add_argument("job_id")
+    run = commands.add_parser("run", help="Dispatch the current pending snapshot once, in order")
+    run.add_argument("--retries", type=int, choices=(0, 1, 2), default=1,
+                     help="Extra attempts for explicitly retryable pauses only (default 1)")
+    view = commands.add_parser("watch", help="Print read-only JSON snapshots without starting work")
+    view.add_argument("--once", action="store_true")
+    view.add_argument("--interval", type=float, default=5)
+    args = parser.parse_args()
+    try:
+        if args.command == "enqueue":
+            enqueue(args.repo)
+        elif args.command == "archive":
+            archive(args.job_id)
+        elif args.command == "watch":
+            watch(args.once, args.interval)
+        else:
+            attention = False
+            for path in entries():
+                if not dispatch(path, args.retries):
+                    attention = True
+            return 2 if attention else 0
+    except (OSError, ValueError, TypeError, subprocess.CalledProcessError) as exc:
+        print(f"Queue error: {exc}", file=sys.stderr)
+        return 1
+    except KeyboardInterrupt:
+        return 130
+    return 0
+
+
+if __name__ == "__main__":
+    sys.exit(main())
diff --git a/.auto_dev/tests/test_harness.py b/.auto_dev/tests/test_harness.py
index 5389fe4f05f1444126e4e654594500cc70e3a31f..69b521f8b1b2a815b238358978f4ee8e3fcafb5e 100644
--- a/.auto_dev/tests/test_harness.py
+++ b/.auto_dev/tests/test_harness.py
@@ -36,7 +36,7 @@ with log_file.open("a") as f:
         "hook_env": sorted(k for k in os.environ if k in (
             "AUTO_DEV_RUN_ID", "AUTO_DEV_PHASE", "AUTO_DEV_STATE_DIR", "AUTO_DEV_MAX_HOOK_BLOCKS", "AUTO_DEV_TEST_TIMEOUT")),
         "prompt_head": prompt[:160],
-        "markers": [m for m in ("GATE INTEGRITY WARNINGS", "Do NOT modify harness.json", "- [ ] Implement core module",
+        "markers": [m for m in ("GATE INTEGRITY WARNINGS", "Keep harness.json", "- [ ] Implement core module",
                                 "AMEND-MARKER", "FINAL-MARKER", "NOTES: tests live")
                     if m in prompt],
     }) + "\n")
@@ -58,6 +58,9 @@ if sleep_for:
     time.sleep(sleep_for)
 
 def emit(text):
+    if os.environ.get("FAKE_USAGE"):
+        print(json.dumps({"type": "turn.completed", "usage": {
+            "input_tokens": 10, "cached_input_tokens": 6, "output_tokens": 5}}))
     if os.environ.get("FAKE_CODEX_STDOUT_ONLY"):
         # Ignores -o: the answer is only on stdout, with noise on stderr.
         sys.stdout.write(text + "\r\nsecond line\r\n")
@@ -98,7 +101,7 @@ elif "Review Phase" in prompt or "Re-review Phase" in prompt:
     if mode == "always_reject":
         emit(json.dumps({"decision": "changes_requested", "findings": "Needs repair", "blocked_criteria": ["P1-1"], "backlog": ["polish"]}))
     elif mode == "reject_once":
-        if "DELTA-ONLY RE-REVIEW" in prompt:
+        if "Round 2+ review" in prompt:
             emit(json.dumps({"decision": "approve", "findings": "Round-1 blocker verified fixed.", "blocked_criteria": [], "backlog": []}))
         else:
             emit(json.dumps({"decision": "changes_requested", "findings": "Fix R1-ONLY-MARKER", "blocked_criteria": ["P1-1"], "backlog": []}))
@@ -243,6 +246,16 @@ def _make_repo(tmp: Path, prepare=None) -> tuple[Path, Path, Path]:
     """Create a committed repo from the template; `prepare(repo)` edits it before the commit."""
     repo = tmp / "repo"
     shutil.copytree(TEMPLATE_ROOT, repo, ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".git"))
+    # The exported template fails until the user supplies project acceptance tests.
+    for phase in (1, 2):
+        smoke = repo / f"tests/phase_{phase:02d}/test_smoke.py"
+        smoke.write_text(
+            "import unittest\nfrom pathlib import Path\n\n"
+            "class FixtureSmoke(unittest.TestCase):\n"
+            "    def test_phase_exists(self):\n"
+            f"        self.assertIn('## Phase {phase}', Path('TASKS.md').read_text())\n",
+            encoding="utf-8",
+        )
     if prepare:
         prepare(repo)
     subprocess.run(["git", "init", "-b", "feat/auto-dev"], cwd=str(repo), check=True, capture_output=True)
@@ -417,7 +430,7 @@ class HarnessRegressionTests(unittest.TestCase):
             )
             self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
             calls = [json.loads(ln) for ln in (state_root / "calls.jsonl").read_text().splitlines()]
-            rereviews = [c for c in calls if "DELTA-ONLY RE-REVIEW" in c.get("prompt_head", "")]
+            rereviews = [c for c in calls if "Round 2+ review" in c.get("prompt_head", "")]
             self.assertGreaterEqual(len(rereviews), 1, calls)
             receipts = list(state_root.rglob("p1-r1-*.json"))
             self.assertEqual(len(receipts), 1)
@@ -567,7 +580,7 @@ class HarnessRegressionTests(unittest.TestCase):
             receipt = json.loads(next(state_root.rglob("p2-r1-*.json")).read_text())
             self.assertIn("tests/phase_01/test_smoke.py", receipt["gate_warnings"][0])
             builders = [c for c in self._calls(state_root) if c["prompt_head"].startswith("Implement Phase")]
-            self.assertTrue(all("Do NOT modify harness.json" in c["markers"] for c in builders))
+            self.assertTrue(all("Keep harness.json" in c["markers"] for c in builders))
 
     def test_green_cap_auto_accept_refuses_when_earlier_tests_changed(self):
         with tempfile.TemporaryDirectory() as td:
@@ -970,8 +983,7 @@ class HarnessRegressionTests(unittest.TestCase):
 
     def test_harness_sources_stay_python39_compatible(self):
         sources = [
-            TEMPLATE_ROOT / ".auto_dev/orchestrator.py",
-            TEMPLATE_ROOT / ".auto_dev/verify.py",
+            *sorted((TEMPLATE_ROOT / ".auto_dev").glob("*.py")),
             TEMPLATE_ROOT / ".codex/stop_gate.py",
             Path(__file__).resolve(),
         ]
@@ -1097,10 +1109,10 @@ class HarnessRegressionTests(unittest.TestCase):
             expected = {
                 "investigate": ("gpt-6-luna", "low", "read-only"),
                 "plan": ("gpt-6.2-sol", "medium", "read-only"),
-                "plan_gate": ("gpt-6.2-astra", "high", "read-only"),
+                "plan_gate": ("gpt-6.3-astra", "high", "read-only"),
                 "build": ("gpt-6.2-sol", "medium", "workspace-write"),
                 "review": ("gpt-6.2-sol", "high", "read-only"),
-                "final": ("gpt-6.2-astra", "high", "read-only"),
+                "final": ("gpt-6.3-astra", "high", "read-only"),
             }
             for c in calls:
                 self.assertEqual(self._cli_flags(c), expected[self._role_of(c)], c["prompt_head"])
@@ -1162,8 +1174,8 @@ class HarnessRegressionTests(unittest.TestCase):
             self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
             flags = {self._role_of(c): self._cli_flags(c) for c in self._calls(state_root)}
             self.assertEqual(flags["plan"], ("gpt-6.2-sol", "medium", "read-only"))        # builder's model
-            self.assertEqual(flags["plan_gate"], ("gpt-6.2-astra", "high", "read-only"))   # advisor_triage's model
-            self.assertEqual(flags["final"], ("gpt-6.2-astra", "high", "read-only"))
+            self.assertEqual(flags["plan_gate"], ("gpt-6.3-astra", "high", "read-only"))   # advisor_triage's model
+            self.assertEqual(flags["final"], ("gpt-6.3-astra", "high", "read-only"))
 
     def test_planning_steps_are_not_paid_for_twice_after_a_pause(self):
         with tempfile.TemporaryDirectory() as td:
@@ -1212,7 +1224,7 @@ class HarnessRegressionTests(unittest.TestCase):
             repair_build, advisor_review = calls[len(roles) - 3], calls[len(roles) - 2]
             self.assertIn("FINAL-MARKER", repair_build["markers"])
             self.assertTrue(advisor_review["prompt_head"].startswith("Re-review Phase 2"))
-            self.assertEqual(self._cli_flags(advisor_review), ("gpt-6.2-astra", "medium", "read-only"))
+            self.assertEqual(self._cli_flags(advisor_review), ("gpt-6.3-astra", "medium", "read-only"))
             state = self._full_state(state_root)
             self.assertEqual(state["stage"], "completed")
             self.assertEqual(state["history"][-1]["policy"], "advisor_reviewer-approved+advisor-final")
@@ -1386,3 +1398,117 @@ class HarnessRegressionTests(unittest.TestCase):
             self.assertTrue(reviews[0]["prompt_head"].startswith("Re-review Phase 2"), reviews[0]["prompt_head"])
             self.assertIn("FINAL-MARKER", reviews[0]["markers"])
             self.assertEqual(self._full_state(state_root)["stage"], "completed")
+
+    def test_wrong_branch_and_moved_head_stop_before_new_calls(self):
+        with tempfile.TemporaryDirectory() as td:
+            repo, fake, root = _make_repo(Path(td))
+            paused = self._run_orch(repo, fake, root, "run", extra_env={"AUTO_DEV_MAX_PHASE_CLI_CALLS": "2"})
+            self.assertEqual(paused.returncode, 2)
+            _git(repo, "switch", "-c", "another-branch")
+            for command in (("resume",), ("promote", "--manual", "wrong branch")):
+                result = self._run_orch(repo, fake, root, *command)
+                self.assertEqual(result.returncode, 2)
+                self.assertIn("Checkout changed", result.stdout)
+            _git(repo, "switch", "feat/auto-dev")
+            _git(repo, "commit", "--allow-empty", "-m", "unrelated HEAD change")
+            self.assertEqual(self._run_orch(repo, fake, root, "resume").returncode, 2)
+            self.assertEqual(len(self._calls(root)), 2)
+
+    def test_empty_checklist_never_marks_green_or_promotes(self):
+        def empty(repo):
+            (repo / "TASKS.md").write_text("## Phase 1\n\n## Phase 2\n- [ ] Other\n")
+
+        with tempfile.TemporaryDirectory() as td:
+            repo, fake, root = _make_repo(Path(td), empty)
+            res = self._run_orch(repo, fake, root, "run", extra_env={
+                "AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP": "1", "AUTO_DEV_MAX_ADVISOR_ATTEMPTS": "0",
+                "AUTO_DEV_MAX_VERIFY_FAILURES": "1"})
+            self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
+            self.assertIn("Reached max advisor", res.stdout)
+            self.assertIsNone(self._full_state(root)["last_green_tree"])
+            self.assertFalse(_git(repo, "for-each-ref", "refs/codex-harness/*/p1-last-green").strip())
+            self.assertEqual(self._run_orch(repo, fake, root, "promote", "--manual", "empty").returncode, 1)
+            self.assertEqual(self._full_state(root)["phase"], 1)
+
+    def test_review_cannot_promote_changed_candidate(self):
+        for marker in ("Review Phase 1", "Final review of the whole work"):
+            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as td:
+                repo, fake, root = _make_repo(Path(td))
+                fake.write_text(FAKE_CODEX.replace('prompt = sys.stdin.read()',
+                    'prompt = sys.stdin.read()\n'
+                    f'if prompt.startswith({marker!r}): pathlib.Path("extra.txt").touch()'))
+                res = self._run_orch(repo, fake, root, "run")
+                self.assertEqual(res.returncode, 2, res.stdout + res.stderr)
+                self.assertIn("Working tree changed", res.stdout)
+                self.assertNotEqual(self._full_state(root)["stage"], "completed")
+                self.assertEqual(self._run_orch(repo, fake, root, "resume").returncode, 0)
+
+    def test_token_checkpoint_preserves_plan_and_cache_accounting(self):
+        with tempfile.TemporaryDirectory() as td:
+            repo, fake, root = _make_repo(Path(td))
+            env = {"FAKE_USAGE": "1", "AUTO_DEV_MAX_PHASE_TOKENS": "30"}
+            res = self._run_orch(repo, fake, root, "run", extra_env=env)
+            self.assertEqual(res.returncode, 2)
+            self.assertIn("Reached max phase tokens", res.stdout)
+            self.assertTrue(all("--json" in call["args"] for call in self._calls(root)))
+            totals = json.loads(self._run_orch(repo, fake, root, "status", extra_env=env).stdout)["usage"]
+            self.assertEqual((totals["total_tokens"], totals["cached_input_tokens"], totals["remaining_tokens"]),
+                             (30, 12, 0))
+            self.assertEqual(totals["by_role"]["planner"]["calls"], 1)
+            self.assertEqual(self._run_orch(repo, fake, root, "resume", extra_env=env).returncode, 2)
+            self.assertEqual(len(self._calls(root)), 2)
+            env["AUTO_DEV_MAX_PHASE_TOKENS"] = "100"
+            self.assertEqual(self._run_orch(repo, fake, root, "resume", extra_env=env).returncode, 0)
+            self.assertEqual(len(self._full_state(root)["usage"]), 11)
+            self.assertEqual(self._status(repo, fake, root)["usage"]["total_tokens"], 90)
+
+    def test_unmetered_response_pauses_with_token_limit(self):
+        with tempfile.TemporaryDirectory() as td:
+            repo, fake, root = _make_repo(Path(td))
+            result = self._run_orch(repo, fake, root, "run", extra_env={"AUTO_DEV_MAX_PHASE_TOKENS": "500"})
+            self.assertEqual(result.returncode, 2)
+            self.assertEqual(len(self._calls(root)), 1)
+            self.assertEqual(self._status(repo, fake, root)["usage"]["unknown_calls"], 1)
+            self.assertFalse(self._full_state(root)["retryable"])
+
+    def test_unchanged_checked_tree_runs_suites_once(self):
+        def count(repo):
+            cfg = json.loads((repo / "harness.json").read_text())
+            cfg["phases"] = cfg["phases"][:1]
+            cfg["phases"][0]["test_cmd"] = 'echo test >> "$FAKE_CODEX_LOG.suites"'
+            (repo / "harness.json").write_text(json.dumps(cfg))
+
+        for mode, runs in (("happy", 1), ("no_tasks_edit", 2)):
+            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as td:
+                repo, fake, root = _make_repo(Path(td), count)
+                res = self._run_orch(repo, fake, root, "run", extra_env={"FAKE_CODEX_MODE": mode})
+                self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
+                self.assertEqual((root / "calls.jsonl.suites").read_text().splitlines(), ["test"] * runs)
+
+    def test_local_schema_rejects_missing_or_malformed_fields(self):
+        orch = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "orch_receipts")
+        for data in ({"decision": "approve", "findings": "ok"},
+                     {"decision": "approve", "findings": "ok", "blocked_criteria": {}, "backlog": []},
+                     {"decision": "changes_requested", "findings": "fix", "blocked_criteria": [], "backlog": []}):
+            with self.subTest(data=data), self.assertRaises(orch.Paused):
+                orch.Harness.parse_json_decision(None, json.dumps(data), ("approve", "changes_requested"))
+
+    def test_slow_parallel_reader_gets_the_entire_prompt(self):
+        import threading
+        orch = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "orch_worker")
+        result = orch.run_bounded(
+            [sys.executable, "-c", "import sys,time\ntime.sleep(0.4)\nprint(len(sys.stdin.buffer.read()))"],
+            cwd=TEMPLATE_ROOT, timeout=4, input_text="x" * 1048576, cancel=threading.Event())
+        self.assertEqual(result, (0, "1048576\n", "", False))
+
+    def test_invalid_token_threshold_cannot_silently_disable_accounting(self):
+        for value in (False, -0.5, 0.5):
+            with self.subTest(value=value), tempfile.TemporaryDirectory() as td:
+                repo, fake, root = _make_repo(Path(td))
+                config = json.loads((repo / "harness.json").read_text())
+                config["budgets"]["max_phase_tokens"] = value
+                (repo / "harness.json").write_text(json.dumps(config))
+                result = self._run_orch(repo, fake, root, "run")
+                self.assertEqual(result.returncode, 1)
+                self.assertIn("must be an integer", result.stderr)
+                self.assertFalse((root / "calls.jsonl").exists())
diff --git a/.auto_dev/tests/test_integration.py b/.auto_dev/tests/test_integration.py
new file mode 100644
index 0000000000000000000000000000000000000000..0b4f7a950c938bdbbe5d81b5a30bb101a4c1210b
--- /dev/null
+++ b/.auto_dev/tests/test_integration.py
@@ -0,0 +1,116 @@
+"""Exercise the real orchestration loop with two cooperating fake CLI processes."""
+from __future__ import annotations
+
+import json
+from pathlib import Path
+import tempfile
+import unittest
+
+import test_harness
+
+
+FAKE_PARTITIONS = r'''
+if "You own only partition " in prompt:
+    name = prompt.split("You own only partition ", 1)[1].split(":", 1)[0]
+    assert name in ("api", "web")
+    peer = "web" if name == "api" else "api"
+    barrier = log_file.parent
+    (barrier / (name + ".started")).write_text(str(pathlib.Path.cwd()))
+    deadline = time.monotonic() + 8
+    while not (barrier / (peer + ".started")).exists():
+        if time.monotonic() > deadline:
+            sys.exit("the other partition never started concurrently")
+        time.sleep(0.02)
+    pathlib.Path(name + ".txt").write_text(name)
+    if name == "web" and os.environ.get("FAKE_PARTITION_ESCAPE"):
+        pathlib.Path("unowned.txt").write_text("outside")
+    emit("Finished " + name)
+    sys.exit(0)
+
+if prompt.startswith("Review Phase"):
+    assert (log_file.parent / "verified").exists(), "review preceded isolated tests"
+    assert pathlib.Path("api.txt").read_text() == "api"
+    assert pathlib.Path("web.txt").read_text() == "web"
+    (log_file.parent / "reviewed").touch()
+'''
+
+
+COMBINED_TEST = '''
+import os
+from pathlib import Path
+import unittest
+
+
+class Combined(unittest.TestCase):
+    def test_both_partitions_visible(self):
+        self.assertEqual(Path("api.txt").read_text(), "api")
+        self.assertEqual(Path("web.txt").read_text(), "web")
+        Path(os.environ["FAKE_CODEX_LOG"]).with_name("verified").touch()
+'''
+
+
+def prepare(repo):
+    config_path = repo / "harness.json"
+    config = json.loads(config_path.read_text())
+    config["phases"] = config["phases"][:1]
+    config["phases"][0]["builders"] = [
+        {"id": "api", "task": "Write api.txt", "paths": ["api.txt"]},
+        {"id": "web", "task": "Write web.txt", "paths": ["web.txt"]},
+    ]
+    config_path.write_text(json.dumps(config))
+    (repo / "tests/phase_01/test_both.py").write_text(COMBINED_TEST)
+
+
+class ParallelIntegrationTests(unittest.TestCase):
+    def setUp(self):
+        self.helpers = test_harness.HarnessRegressionTests()
+        temporary = tempfile.TemporaryDirectory()
+        self.addCleanup(temporary.cleanup)
+        self.repo, self.fake, self.state_root = test_harness._make_repo(Path(temporary.name), prepare)
+        marker = 'if prompt.startswith("Investigate the repository"):'
+        script = self.fake.read_text()
+        self.assertEqual(script.count(marker), 1)
+        self.fake.write_text(script.replace(marker, FAKE_PARTITIONS + "\n" + marker))
+
+    def invoke(self, command="run", **env):
+        return self.helpers._run_orch(self.repo, self.fake, self.state_root, command, extra_env=env)
+
+    def test_parallel_workers_join_before_verification_and_review(self):
+        result = self.invoke()
+        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
+        directories = {(self.state_root / (name + ".started")).read_text() for name in ("api", "web")}
+        self.assertEqual(len(directories), 2)
+        self.assertNotIn(str(self.repo), directories)
+        calls = self.helpers._calls(self.state_root)
+        builders = [c for c in calls if "workspace-write" in c["args"]]
+        self.assertEqual(len(builders), 2)
+        self.assertTrue(all(c["hook_env"] == [] for c in builders))
+        self.assertTrue((self.state_root / "reviewed").exists())
+        self.assertEqual(sum(c["prompt_head"].startswith("Review Phase") for c in calls), 1)
+        self.assertEqual(sum(c["prompt_head"].startswith("Final review") for c in calls), 1)
+        state = self.helpers._full_state(self.state_root)
+        self.assertEqual(state["stage"], "completed")
+        self.assertEqual(state["phase_cli_calls"], len(calls))
+
+    def test_out_of_scope_requires_recovery_before_replay(self):
+        result = self.invoke(FAKE_PARTITION_ESCAPE="1")
+        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
+        self.assertIn("out-of-scope", result.stdout + result.stderr)
+        self.assertEqual(self.helpers._full_state(self.state_root)["stage"], "build_in_flight")
+        for name in ("api.txt", "web.txt", "unowned.txt"):
+            self.assertFalse((self.repo / name).exists())
+        before = self.helpers._calls(self.state_root)
+        result = self.invoke("resume")
+        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
+        self.assertEqual(self.helpers._calls(self.state_root), before)
+        self.assertFalse((self.state_root / "reviewed").exists())
+
+    def test_partial_budget_never_launches_one_worker(self):
+        # Three planning calls fit, but two concurrent builders cannot share the last slot.
+        result = self.invoke(AUTO_DEV_MAX_PHASE_CLI_CALLS="4")
+        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
+        calls = self.helpers._calls(self.state_root)
+        self.assertEqual(len(calls), 3)
+        self.assertFalse(any("workspace-write" in c["args"] for c in calls))
+        self.assertEqual(self.helpers._full_state(self.state_root)["phase_cli_calls"], 3)
+        self.assertFalse(list(self.state_root.glob("*.started")))
diff --git a/.auto_dev/tests/test_parallel.py b/.auto_dev/tests/test_parallel.py
new file mode 100644
index 0000000000000000000000000000000000000000..993ea6cb7f7212fa657dca7dd5f420fcd55ec0a9
--- /dev/null
+++ b/.auto_dev/tests/test_parallel.py
@@ -0,0 +1,166 @@
+"""Offline parallel-builder tests. Each test owns a temporary Git repository."""
+from __future__ import annotations
+
+from concurrent.futures import ThreadPoolExecutor
+import json
+from pathlib import Path
+import tempfile
+import threading
+import unittest
+
+from test_harness import _git, _load_source, _make_repo, TEMPLATE_ROOT
+
+
+orchestrator = _load_source(TEMPLATE_ROOT / ".auto_dev/orchestrator.py", "parallel_test_harness")
+parallel = _load_source(TEMPLATE_ROOT / ".auto_dev/parallel.py", "parallel_test_module")
+
+
+class ParallelTests(unittest.TestCase):
+    def setUp(self):
+        temporary = tempfile.TemporaryDirectory()
+        self.addCleanup(temporary.cleanup)
+        self.repo, _, state_root = _make_repo(Path(temporary.name))
+        self.h = orchestrator.Harness(self.repo, state_root=state_root)
+        self.state = self.h.init_state()
+        self.builders = [
+            {"id": "api", "task": "Create API", "paths": ["api"]},
+            {"id": "web", "task": "Create web", "paths": ["web/"]},
+        ]
+
+    def build(self, dispatch):
+        with self.h.locked():
+            return parallel.run(self.h, self.state, self.builders, "Implement Phase 1", dispatch)
+
+    def manifest(self):
+        path, = self.h.state_dir.glob("p1-parallel-*/manifest.json")
+        return json.loads(path.read_text())
+
+    def assert_worktrees_removed(self):
+        listing = _git(self.repo, "worktree", "list", "--porcelain")
+        self.assertEqual(listing.count("worktree "), 1, listing)
+
+    def test_parallel_dispatch_preserves_uncommitted_base_and_index(self):
+        source = self.repo / "existing"
+        source.write_text("staged")
+        _git(self.repo, "add", "existing")
+        source.write_text("later phase work")
+        (self.repo / "untracked").write_text("from earlier phase")
+        before_index = _git(self.repo, "write-tree")
+        before_head = _git(self.repo, "rev-parse", "HEAD")
+        base = self.h.snapshot_tree()
+        barrier = threading.Barrier(2, timeout=10)
+
+        def fake(job):
+            cwd, name = job["cwd"], job["id"]
+            self.assertEqual(_git(cwd, "rev-parse", "--abbrev-ref", "HEAD").strip(), "HEAD")
+            self.assertEqual((cwd / "existing").read_text(), "later phase work")
+            self.assertEqual((cwd / "untracked").read_text(), "from earlier phase")
+            self.assertIn("partition " + name, job["prompt"])
+            (cwd / name).mkdir()
+            (cwd / name / "item").write_bytes(name.encode() + b"\0\x01")
+            barrier.wait()
+            self.assertFalse((cwd / ("web" if name == "api" else "api")).exists())
+            self.assertFalse((self.repo / name).exists())
+            return "done"
+
+        def dispatch(jobs):
+            self.assertEqual(len({j["cwd"] for j in jobs}), 2)
+            with ThreadPoolExecutor(max_workers=2) as executor:
+                return list(executor.map(fake, jobs))
+
+        self.assertIn("Combined 2 builders", self.build(dispatch))
+        for name in ("api", "web"):
+            self.assertEqual((self.repo / name / "item").read_bytes(), name.encode() + b"\0\x01")
+        self.assertEqual(source.read_text(), "later phase work")
+        self.assertEqual(_git(self.repo, "write-tree"), before_index)
+        self.assertEqual(_git(self.repo, "rev-parse", "HEAD"), before_head)
+        manifest = self.manifest()
+        self.assertEqual(manifest["base"], base)
+        self.assertEqual(manifest["candidate"], self.h.snapshot_tree())
+        self.assertEqual(manifest["status"], "applied")
+        self.assert_worktrees_removed()
+
+    def test_partition_validation_before_dispatch(self):
+        for invalid in ("api", "api/sub", "API", "harness.json", ".auto_dev/verifier",
+                        ".codex", ".git/index", "TASKS.md", "docs", "/outside", ".", "../sibling"):
+            with self.subTest(invalid=invalid):
+                self.builders[1]["paths"] = [invalid]
+                with self.assertRaises(ValueError):
+                    self.build(lambda jobs: self.fail("invalid configuration reached the dispatcher"))
+        self.builders[1]["paths"] = ["tests/phase_01"]
+        with self.assertRaises(ValueError):
+            parallel.validate(self.h, 2, self.builders)
+        self.assert_worktrees_removed()
+
+    def test_out_of_scope_discards_whole_batch_with_evidence(self):
+        def dispatch(jobs):
+            (jobs[0]["cwd"] / "api").write_text("legitimate change")
+            (jobs[1]["cwd"] / "harness.json").unlink()
+            return ["one", "two"]
+
+        original = self.h.snapshot_tree()
+        with self.assertRaisesRegex(RuntimeError, "out-of-scope"):
+            self.build(dispatch)
+        self.assertEqual(self.h.snapshot_tree(), original)
+        self.assertEqual(set(self.manifest()["trees"]), {"api", "web"})
+        self.assert_worktrees_removed()
+
+    def test_concurrent_owner_edit_is_never_overwritten(self):
+        def dispatch(jobs):
+            (jobs[0]["cwd"] / "api").write_text("builder")
+            (self.repo / "api").write_text("owner")
+            return ["one", "two"]
+
+        with self.assertRaisesRegex(RuntimeError, "checkout changed"):
+            self.build(dispatch)
+        self.assertEqual((self.repo / "api").read_text(), "owner")
+        self.assertEqual(self.manifest()["status"], "failed")
+        self.assert_worktrees_removed()
+
+    def test_failed_dispatch_leaves_main_checkout_alone(self):
+        def dispatch(jobs):
+            (jobs[0]["cwd"] / "api").write_text("unfinished")
+            raise RuntimeError("worker timed out")
+
+        original = self.h.snapshot_tree()
+        with self.assertRaisesRegex(RuntimeError, "worker timed out"):
+            self.build(dispatch)
+        self.assertEqual(self.h.snapshot_tree(), original)
+        self.assertEqual(self.manifest()["status"], "failed")
+        partial_tree = self.manifest()["trees"]["api"]
+        self.assertEqual(_git(self.repo, "show", partial_tree + ":api"), "unfinished")
+        self.assert_worktrees_removed()
+
+    def test_owner_branch_switch_pauses_even_with_same_head(self):
+        def dispatch(jobs):
+            (jobs[0]["cwd"] / "api").write_text("builder")
+            _git(self.repo, "checkout", "-b", "new-owner-branch")
+            return ["one", "two"]
+
+        with self.assertRaisesRegex(RuntimeError, "checkout changed"):
+            self.build(dispatch)
+        self.assertFalse((self.repo / "api").exists())
+        self.assert_worktrees_removed()
+
+    def test_symlink_is_never_applied(self):
+        def dispatch(jobs):
+            (jobs[0]["cwd"] / "api").symlink_to("TASKS.md")
+            return ["one", "two"]
+
+        with self.assertRaisesRegex(RuntimeError, "unsupported file type"):
+            self.build(dispatch)
+        self.assertFalse((self.repo / "api").is_symlink())
+        self.assert_worktrees_removed()
+
+    def test_worker_commit_or_branch_change_rejects_batch(self):
+        for action in (("commit", "--allow-empty", "-m", "unexpected"), ("checkout", "-b", "worker")):
+            with self.subTest(action=action):
+                def dispatch(jobs):
+                    _git(jobs[0]["cwd"], *action)
+                    (jobs[1]["cwd"] / "web").write_text("valid")
+                    return ["one", "two"]
+
+                with self.assertRaisesRegex(RuntimeError, "committed or switched"):
+                    self.build(dispatch)
+                self.assertFalse((self.repo / "web").exists())
+                self.assert_worktrees_removed()
diff --git a/.auto_dev/tests/test_queue_runner.py b/.auto_dev/tests/test_queue_runner.py
new file mode 100644
index 0000000000000000000000000000000000000000..0d6d7e835514f27878a92957eaa73713dcd10425
--- /dev/null
+++ b/.auto_dev/tests/test_queue_runner.py
@@ -0,0 +1,218 @@
+"""Offline queue tests using a fake orchestrator or a fake Codex CLI."""
+from __future__ import annotations
+
+import hashlib
+import json
+import os
+from pathlib import Path
+import runpy
+import shlex
+import shutil
+import subprocess
+import sys
+import tempfile
+import unittest
+
+
+FAKE = r"""
+import hashlib, json, os, pathlib, subprocess, sys, time
+repo = pathlib.Path.cwd().resolve()
+root = pathlib.Path(os.environ["CODEX_HARNESS_STATE_ROOT"])
+path = root / hashlib.sha256(os.fsencode(repo)).hexdigest()[:24] / "state.json"
+path.parent.mkdir(parents=True, exist_ok=True)
+log = root / "calls"
+with log.open("a") as out:
+    out.write(sys.argv[1] + "\n")
+mode = os.environ.get("QUEUE_FAKE", "ok")
+if mode == "stale":
+    sys.exit(2)
+if mode == "slow":
+    time.sleep(.25)
+state = dict(repo_path=str(repo), branch="feat/test",
+             base=subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip(),
+             phase=1, stage="completed")
+exit_code = 0
+if mode in ("pause", "retry", "interrupt", "unclear") or (mode == "once" and sys.argv[1] == "run"):
+    state.update(stage="verify", pause_reason="simulated pause", retryable=mode != "pause")
+    exit_code = {"interrupt": 130, "unclear": 0}.get(mode, 2)
+    (repo / "TASKS.md").write_text("## Phase 1\n- [x] Test\n")
+if mode == "wrong":
+    state["repo_path"] = str(repo.parent)
+path.write_text(json.dumps(state))
+sys.exit(exit_code)
+"""
+
+
+class QueueTests(unittest.TestCase):
+    def setUp(self):
+        tmp = tempfile.TemporaryDirectory()
+        self.addCleanup(tmp.cleanup)
+        self.work = Path(tmp.name).resolve()
+        self.repo = self.work / "example project"
+        self.repo.mkdir()
+        self.runner = self.work / "queue_runner.py"
+        shutil.copyfile(Path(__file__).resolve().parents[1] / self.runner.name, self.runner)
+        (self.work / "orchestrator.py").write_text(FAKE)
+        self.root = self.work / "state"
+        self.state = self.root / hashlib.sha256(os.fsencode(self.repo)).hexdigest()[:24] / "state.json"
+        self.env = dict(os.environ, CODEX_HARNESS_STATE_ROOT=str(self.root), GIT_CONFIG_GLOBAL=os.devnull)
+        self.git("init", "-b", "feat/test")
+        (self.repo / "docs").mkdir()
+        (self.repo / "docs/SPEC.md").write_text("Test project")
+        (self.repo / "TASKS.md").write_text("## Phase 1\n- [ ] Test\n")
+        config = dict(branch="feat/test", phases=[dict(id=1, test_cmd="true")])
+        (self.repo / "harness.json").write_text(json.dumps(config))
+        self.git("add", ".")
+        self.commit()
+
+    def git(self, *args):
+        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.env, text=True).strip()
+
+    def commit(self):
+        self.git("-c", "user.name=Fixture", "-c", "user.email=test@example.org",
+                 "commit", "-m", "fixture", "--allow-empty")
+
+    def cli(self, *args, mode="ok", expected=0):
+        result = subprocess.run([sys.executable, "-I", str(self.runner), *args], cwd=self.work,
+                                env=dict(self.env, QUEUE_FAKE=mode), text=True, capture_output=True, timeout=60)
+        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
+        return result.stdout.strip()
+
+    def rows(self):
+        return json.loads(self.cli("watch", "--once"))
+
+    def calls(self):
+        return (self.root / "calls").read_text().splitlines()
+
+    def test_observe_is_read_only_and_pending_job_is_dispatched_once(self):
+        self.assertEqual(self.rows(), [])
+        self.assertFalse(self.root.exists())
+        job = self.cli("enqueue", self.repo)
+        self.assertEqual(job, self.cli("enqueue", self.repo / "docs/.."))
+        self.assertEqual(self.rows()[0]["status"], "pending")
+        self.assertFalse((self.root / "calls").exists())
+        self.cli("run")
+        self.cli("run")
+        self.assertEqual(self.calls(), ["run"])
+        self.assertEqual(self.rows()[0]["status"], "completed")
+
+    def test_terminal_job_must_be_reviewed_before_queueing_again(self):
+        job = self.cli("enqueue", self.repo)
+        self.cli("archive", job, expected=1)
+        self.cli("run")
+        self.state.unlink()
+        self.cli("enqueue", self.repo, expected=1)
+        self.cli("archive", job)
+        self.assertEqual(self.rows(), [])
+        self.assertEqual(self.cli("enqueue", self.repo), job)
+        self.assertEqual(self.calls(), ["run"])
+
+    def test_duplicate_workers_claim_only_once(self):
+        self.cli("enqueue", self.repo)
+        cmd = [sys.executable, "-I", str(self.runner), "run"]
+        with subprocess.Popen(cmd, cwd=self.work, env=dict(self.env, QUEUE_FAKE="slow")) as worker:
+            self.cli("run", mode="slow")
+            self.assertEqual(worker.wait(timeout=10), 0)
+        self.assertEqual(self.calls(), ["run"])
+
+    def test_changed_branch_head_inputs_and_nonroot_are_rejected(self):
+        self.cli("enqueue", self.repo / "docs", expected=1)
+        self.git("checkout", "-q", "-b", "other")
+        self.cli("enqueue", self.repo, expected=1)
+        self.git("checkout", "-q", "feat/test")
+        self.cli("enqueue", self.repo)
+        self.commit()
+        self.cli("run", expected=2)
+        self.assertFalse((self.root / "calls").exists())
+        self.cli("enqueue", self.repo)
+        (self.repo / "docs/SPEC.md").write_text("New task")
+        self.cli("run", expected=2)
+        self.assertFalse((self.root / "calls").exists())
+
+    def test_retry_can_complete_after_checkbox_changes(self):
+        self.cli("enqueue", self.repo)
+        self.cli("run", mode="once")
+        self.assertEqual(self.calls(), ["run", "resume"])
+        self.assertEqual(self.rows()[0]["stage"], "completed")
+
+    def test_changed_verifier_or_hooks_block_dispatch_but_caches_do_not(self):
+        for target in (".auto_dev/verify.py", ".codex/hooks.json"):
+            path = self.repo / target
+            path.parent.mkdir()
+            path.write_text("original")
+            self.cli("enqueue", self.repo)
+            path.write_text("replacement")
+            self.cli("run", expected=2)
+            self.assertFalse((self.root / "calls").exists())
+        self.cli("enqueue", self.repo)
+        cache = self.repo / ".auto_dev/__pycache__"
+        cache.mkdir()
+        (cache / "ignored").touch()
+        (self.repo / ".codex/generated.pyc").touch()
+        (self.repo / ".auto_dev/generated.pyo").touch()
+        self.cli("run")
+        self.assertEqual(self.calls(), ["run"])
+
+    def test_real_orchestrator_resumes_one_read_only_timeout_within_budget(self):
+        fixture = runpy.run_path(str(Path(__file__).with_name("test_harness.py")))
+        repo, fake_codex, root = fixture["_make_repo"](self.work)
+        self.runner = repo / ".auto_dev/queue_runner.py"
+        log = root / "calls.jsonl"
+        fake_codex.write_text(
+            "import os, pathlib\n"
+            "if not pathlib.Path(os.environ['FAKE_CODEX_LOG']).exists():\n"
+            "    os.environ['FAKE_CODEX_SLEEP'] = '5'\n" + fake_codex.read_text()
+        )
+        self.env.update(CODEX_CLI_BIN=shlex.join([sys.executable, str(fake_codex)]),
+                        FAKE_CODEX_LOG=str(log), FAKE_USAGE="1", FAKE_CODEX_SLEEP="0",
+                        AUTO_DEV_CLI_TIMEOUT="1", AUTO_DEV_MAX_PHASE_CLI_CALLS="6")
+        self.cli("enqueue", repo)
+        self.cli("run", "--retries", "1")
+        row, = self.rows()
+        self.assertEqual((row["attempts"], row["status"], row["stage"]), (2, "completed", "completed"))
+        calls = [json.loads(line) for line in log.read_text().splitlines()]
+        for call in calls[:2]:
+            self.assertIn("read-only", call["args"])
+            self.assertTrue(call["prompt_head"].startswith("Investigate the repository"))
+        self.assertEqual((len(calls), row["phase_cli_calls"]), (12, 6))
+        self.assertEqual([call["phase"] for call in calls if call["phase"]], ["1", "2"])
+
+    def test_retry_cap_survives_rerun(self):
+        self.cli("enqueue", self.repo)
+        self.cli("run", "--retries", "3", expected=2)
+        self.cli("run", "--retries", "2", mode="retry", expected=2)
+        self.cli("run", mode="retry")
+        self.assertEqual(self.calls(), ["run", "resume", "resume"])
+        self.assertEqual(self.rows()[0]["status"], "attention")
+
+    def test_no_retry_on_stale_pause_receipt(self):
+        self.state.parent.mkdir(parents=True)
+        self.state.write_text(json.dumps(dict(repo_path=str(self.repo), branch="feat/test",
+                                              base=self.git("rev-parse", "HEAD"), stage="verify", retryable=True)))
+        self.cli("enqueue", self.repo)
+        self.cli("run", mode="stale", expected=2)
+        self.assertEqual(self.calls(), ["resume"])
+
+    def test_existing_pause_or_unknown_builder_requires_manual_recovery(self):
+        self.state.parent.mkdir(parents=True)
+        state = dict(repo_path=str(self.repo), branch="feat/test", base=self.git("rev-parse", "HEAD"))
+        for evidence in (dict(stage="advisor_build_in_flight"), dict(stage="advisor_stopped"),
+                         dict(stage="verify", pause_reason="Budget exhausted", retryable=False)):
+            self.state.write_text(json.dumps({**state, **evidence}))
+            self.cli("enqueue", self.repo, expected=1)
+        self.assertEqual(self.rows(), [])
+        self.assertFalse((self.root / "calls").exists())
+
+    def test_unclassified_interrupt_incomplete_success_and_wrong_state_need_attention(self):
+        for mode in ("pause", "interrupt", "unclear", "wrong"):
+            with self.subTest(mode=mode):
+                self.state.unlink(missing_ok=True)
+                self.commit()
+                self.cli("enqueue", self.repo)
+                self.cli("run", mode=mode, expected=2)
+                self.assertEqual(self.rows()[-1]["status"], "attention")
+        self.assertEqual(self.calls(), ["run"] * 4)
+
+
+if __name__ == "__main__":
+    unittest.main()
diff --git a/.auto_dev/tests/test_usage.py b/.auto_dev/tests/test_usage.py
new file mode 100644
index 0000000000000000000000000000000000000000..f1f74499c9fa5684c106c527db013a411b168768
--- /dev/null
+++ b/.auto_dev/tests/test_usage.py
@@ -0,0 +1,115 @@
+"""Offline CLI event fixtures. No model or repository checkout is needed."""
+from __future__ import annotations
+
+import json
+from pathlib import Path
+import tempfile
+import types
+import unittest
+
+
+source = Path(__file__).resolve().parents[1] / "usage.py"
+usage = types.ModuleType("usage_under_test")
+exec(compile(source.read_text(encoding="utf-8"), str(source), "exec"), usage.__dict__)
+
+
+def turn(inputs=100, cached=25, outputs=10):
+    return {"type": "turn.completed", "usage": {
+        "input_tokens": inputs, "cached_input_tokens": cached, "output_tokens": outputs,
+    }}
+
+
+class UsageTests(unittest.TestCase):
+    def setUp(self):
+        scratch = tempfile.TemporaryDirectory()
+        self.addCleanup(scratch.cleanup)
+        self.stdout = Path(scratch.name) / "stdout"
+        self.state = {"phase": 1, "phase_cli_calls": 0}
+
+    def start(self, call="one", role="builder", model="test-model"):
+        self.state["phase_cli_calls"] += 1
+        usage.start(self.state, call, role, model, "medium")
+
+    def finish(self, *events, call="one", success=True):
+        self.stdout.write_text("\n".join(json.dumps(event) for event in events), encoding="utf-8")
+        return usage.finish(self.state, call, self.stdout, success)
+
+    def test_multiple_turns_and_last_agent_message(self):
+        self.start()
+        result = self.finish(
+            {"type": "thread.started"}, {"type": "turn.started"},
+            {"type": "item.completed", "item": {"type": "agent_message", "text": "draft"}},
+            turn(), {"type": "turn.started"},
+            {"type": "item.completed", "item": {"type": "agent_message", "text": '{"decision":"approve"}'}},
+            {"type": "item.completed", "item": {"type": "command_execution", "text": "noise"}},
+            turn(50, 5, 20),
+        )
+        self.assertEqual(json.loads(result), {"decision": "approve"})
+        totals = usage.summary(self.state, 180)
+        self.assertEqual(totals["total_tokens"], 180)
+        self.assertEqual(totals["cached_input_tokens"], 30)
+        self.assertTrue(totals["complete"])
+        usage.guard(self.state, 181)
+        with self.assertRaisesRegex(ValueError, "180"):
+            usage.guard(self.state, 180)
+
+    def test_recovery_recounts_once_and_keeps_phase_history(self):
+        self.start()
+        self.finish(turn())
+        self.state = json.loads(json.dumps(self.state))
+        self.finish(turn())
+        self.start("two", "reviewer")
+        self.finish(turn(20, 5, 4), call="two")
+        totals = usage.summary(self.state, 0)
+        self.assertEqual(totals["by_model"]["test-model"]["total_tokens"], 134)
+        self.assertEqual(totals["by_role"]["reviewer"]["calls"], 1)
+        self.assertEqual(totals["by_role"]["builder"]["input_tokens"], 100)
+        self.state.update(phase=2, phase_cli_calls=0)
+        usage.guard(self.state, 1)
+        self.assertEqual(usage.summary(self.state, 1)["total_tokens"], 0)
+        self.assertIn("one", self.state["usage"])
+
+    def test_legacy_in_flight_and_failed_calls_block_only_an_enabled_cap(self):
+        self.state["phase_cli_calls"] = 1
+        self.start()
+        self.assertEqual(usage.summary(self.state, 0)["unknown_calls"], 2)
+        self.finish(turn(), success=False)
+        totals = usage.summary(self.state, 1)
+        self.assertEqual((totals["unknown_calls"], totals["total_tokens"]), (2, 110))
+        usage.guard(self.state, 0)
+        with self.assertRaisesRegex(ValueError, "incomplete"):
+            usage.guard(self.state, 1000)
+
+    def test_missing_or_invalid_counts_are_not_free_calls(self):
+        self.start()
+        for bad in ({"type": "turn.completed"}, turn(-1), turn(True), turn(outputs=1.25)):
+            with self.subTest(event=bad):
+                self.assertEqual(self.finish(bad), "")
+                with self.assertRaises(ValueError):
+                    usage.guard(self.state, 1000)
+        self.finish(turn(0, 0, 0))
+        usage.guard(self.state, 1)
+        self.assertEqual(usage.summary(self.state, 1)["cached_input_tokens"], 0)
+
+    def test_missing_cache_detail_keeps_the_known_input_total(self):
+        self.start()
+        data = turn()
+        del data["usage"]["cached_input_tokens"]
+        self.finish(data)
+        self.assertIsNone(usage.summary(self.state, 0)["cached_input_tokens"])
+        with self.assertRaisesRegex(ValueError, "110"):
+            usage.guard(self.state, 110)
+
+    def test_fallback_preserves_plain_text_and_schema_without_exporting_events(self):
+        self.start()
+        self.stdout.write_bytes(b"first\r\nsecond\r\n")
+        self.assertEqual(usage.finish(self.state, "one", self.stdout, True), "first\nsecond")
+        self.assertEqual(json.loads(self.finish({"decision": "approve"})), {"decision": "approve"})
+        self.assertEqual(self.finish({"type": "thread.started"}, turn()), "")
+        self.stdout.write_text(json.dumps(turn()) + '\n{"type":', encoding="utf-8")
+        self.assertEqual(usage.finish(self.state, "one", self.stdout, True), "")
+        self.assertFalse(usage.summary(self.state, 1)["complete"])
+
+
+if __name__ == "__main__":
+    unittest.main()
diff --git a/.auto_dev/usage.py b/.auto_dev/usage.py
new file mode 100644
index 0000000000000000000000000000000000000000..68e281be1391cea6e3d1162631f19f3857550346
--- /dev/null
+++ b/.auto_dev/usage.py
@@ -0,0 +1,113 @@
+"""Phase-local Codex CLI usage. The orchestrator owns locking and persistence."""
+from __future__ import annotations
+
+import json
+from pathlib import Path
+
+
+def start(state: dict, call_id: str, role: str, model: str, effort: str):
+    calls = state.setdefault("usage", {})
+    if call_id in calls:
+        raise ValueError(f"Duplicate CLI call id: {call_id}")
+    calls[call_id] = {
+        "phase": state["phase"], "role": role, "model": model, "effort": effort,
+        "status": "pending", "complete": False,
+    }
+
+
+def _count(value) -> bool:
+    return type(value) is int and value >= 0
+
+
+def finish(state: dict, call_id: str, stdout_path: Path, success: bool) -> str:
+    """Replace one pending record. Return only the fallback answer when -o is absent."""
+    try:
+        raw = stdout_path.read_text(encoding="utf-8", errors="replace")
+    except OSError:
+        raw = ""
+    events = False
+    answer = ""
+    inputs = outputs = cached = 0
+    starts = turns = 0
+    complete = success
+    cache_known = True
+    for line in raw.split("\n"):
+        if not line.strip():
+            continue
+        try:
+            event = json.loads(line)
+        except (ValueError, RecursionError):
+            complete = False
+            continue
+        if not isinstance(event, dict) or not isinstance(event.get("type"), str):
+            complete = False
+            continue
+        events = True
+        kind = event["type"]
+        if kind == "item.completed":
+            item = event.get("item")
+            if isinstance(item, dict) and item.get("type") == "agent_message" and isinstance(item.get("text"), str):
+                answer = item["text"]
+        elif kind == "turn.started":
+            starts += 1
+        elif kind == "turn.failed":
+            complete = False
+        elif kind == "turn.completed":
+            usage = event.get("usage")
+            if not isinstance(usage, dict) or not all(_count(usage.get(k)) for k in ("input_tokens", "output_tokens")):
+                complete = False
+                continue
+            turns += 1
+            inputs += usage["input_tokens"]
+            outputs += usage["output_tokens"]
+            hit = usage.get("cached_input_tokens")
+            if _count(hit) and hit <= usage["input_tokens"]:
+                cached += hit
+            else:
+                cache_known = False
+    # The CLI counts cached input within input_tokens. Cache detail is optional.
+    state["usage"][call_id].update(
+        status="finished" if success else "failed",
+        complete=complete and turns > 0 and (not starts or starts == turns),
+        input_tokens=inputs if turns else None, output_tokens=outputs if turns else None,
+        cached_input_tokens=cached if turns and cache_known else None,
+    )
+    return (answer if events else raw).strip()
+
+
+def _totals(records: list[dict], legacy: int = 0) -> dict:
+    unknown = legacy + sum(not row["complete"] for row in records)
+    inputs = sum(row.get("input_tokens") or 0 for row in records)
+    outputs = sum(row.get("output_tokens") or 0 for row in records)
+    hits = [row.get("cached_input_tokens") for row in records]
+    return {
+        "calls": len(records) + legacy, "unknown_calls": unknown, "complete": not unknown,
+        "input_tokens": inputs, "output_tokens": outputs, "total_tokens": inputs + outputs,
+        "cached_input_tokens": None if legacy or None in hits else sum(hits),
+    }
+
+
+def summary(state: dict, limit: int) -> dict:
+    """Known subtotals for this phase. Old unmetered calls have no role/model."""
+    records = [r for r in state.get("usage", {}).values() if r["phase"] == state["phase"]]
+    legacy = max(0, int(state.get("phase_cli_calls", 0)) - len(records))
+    result = {"phase": state["phase"], "limit": limit, **_totals(records, legacy)}
+    for field in ("role", "model"):
+        groups = {}
+        for record in records:
+            groups.setdefault(record[field], []).append(record)
+        result["by_" + field] = {name: _totals(rows) for name, rows in groups.items()}
+    return result
+
+
+def guard(state: dict, limit: int):
+    """Stop before the next CLI call. A single invocation can overshoot this threshold."""
+    if not limit:
+        return
+    totals = summary(state, limit)
+    if totals["unknown_calls"]:
+        raise ValueError(f"Phase {state['phase']} token usage is incomplete for "
+                         f"{totals['unknown_calls']} CLI call(s). Inspect status before resuming.")
+    if totals["total_tokens"] >= limit:
+        raise ValueError(f"Reached max phase tokens ({limit}) for Phase {state['phase']}. "
+                         "Inspect status before raising AUTO_DEV_MAX_PHASE_TOKENS.")
diff --git a/README.en.md b/README.en.md
index 68cac13edf1b0e262318a9cca99f7f3cc87d963e..d83620756ac5b1406ce0ee4aa8704ac41335787f 100644
--- a/README.en.md
+++ b/README.en.md
@@ -4,7 +4,7 @@
 
 An outer harness that drives the official **Codex CLI** through fully automated development. You write a spec (`docs/SPEC.md`) and a phased task list (`TASKS.md`); the harness then plans, builds, tests, reviews and promotes one phase after another until everything is done. It is language-agnostic: Python, Go, TypeScript, Swift and Rust all work, as long as each phase's tests run with a single command.
 
-**Design principle: cheap models do most of the work; the strongest model only makes decisions.**
+**v1.4.0-dev prerelease.** These defaults apply to new templates. Existing projects keep their own `harness.json`.
 
 | Role | Default model | What it does |
 | --- | --- | --- |
@@ -12,35 +12,38 @@ An outer harness that drives the official **Codex CLI** through fully automated
 | `planner` | `gpt-6.2-sol` medium | Writes the implementation plan for the phase |
 | `builder` | `gpt-6.2-sol` medium | Writes code and tests — **the only role allowed to change files** |
 | `reviewer` | `gpt-6.2-sol` high | Reviews each phase's result |
-| `advisor_*` | `gpt-6.2-astra` | Never writes code; appears at exactly three moments: **gating the plan before it closes**, **triaging repeated failures**, and **a final review before the run completes** |
+| `advisor_*` | `gpt-6.3-astra` | Gates plans, triages failures, reviews repairs and makes the final assessment. Repair review uses medium effort, the other three use high |
 
-The orchestrator triggers these three moments itself; it does not rely on a model deciding when to ask for help.
+The orchestrator triggers advisor gates according to the project configuration. Only the builder writes code.
 
 Other safeguards:
 
 - **The harness verifies tests itself**: every candidate runs all accumulated test suites in an isolated temporary checkout. A model saying "tests pass" is never taken at its word.
 - **Gate files are protected**: if `harness.json`, `.auto_dev/` or `.codex/` changes, the run pauses, so the builder cannot pass by rewriting the test command.
-- **Bounded spending**: each phase has caps on CLI calls and repair attempts; reaching one pauses the run for you to decide.
-- **Interrupt and resume at any time**: state lives outside the repository, so `Ctrl+C`, crashes and reboots are all recoverable, and finished steps are never paid for twice.
+- **Budgets.** Each phase has limits on CLI calls and repairs, plus an optional token threshold.
+- **Recovery.** State lives outside the repository. The harness checks the branch and HEAD on resume and checks the candidate tree before promotion. Each phase needs at least one valid checklist item.
 
 ## Requirements
 
 - macOS or Linux, Python 3.9+, Git
 - The official [Codex CLI](https://github.com/openai/codex), signed in with a ChatGPT subscription
 
-> Validated setup: Linux in a UTM VM on macOS, Codex CLI v0.172.0, running the bundled two-phase sample project to completion. Not yet validated on large projects or directly on a macOS host; see [Validation status](#validation-status).
+> v1.3 passed a real Codex CLI v0.172.0 run on Linux in a UTM VM. This prerelease has only been tested offline with a fake CLI.
 
 ## Quick start
 
 ### 1. Create your project
 
+Use a fresh directory. If the default branch still has an older version, check out the reviewed v1.4.0-dev commit after cloning and before exporting.
+
 ```bash
 git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/codex-autodev-harness
-mkdir -p ~/src/my-project && git -C ~/tmp/codex-autodev-harness archive HEAD | tar -xf - -C ~/src/my-project
+mkdir -p ~/src
+mkdir ~/src/my-project && git -C ~/tmp/codex-autodev-harness archive HEAD | tar -xf - -C ~/src/my-project
 cd ~/src/my-project && git init -b master
 ```
 
-Only the harness and three template files (`docs/SPEC.md`, `TASKS.md`, `harness.json`) are exported; the READMEs and harness documentation stay out of your project. Keep `.auto_dev/LICENSE` (required by the MIT License).
+Export into a new directory and keep `.auto_dev/LICENSE` (required by the MIT License). **Before the first run, replace the placeholders in `tests/phase_01/test_smoke.py` and `tests/phase_02/test_smoke.py` with real acceptance tests.** The placeholders deliberately fail. When upgrading an existing project, compare files first and preserve its tests.
 
 ### 2. Write the spec, task list and config
 
@@ -80,7 +83,7 @@ codex -c 'forced_login_method="chatgpt"' login
 codex -c 'forced_login_method="chatgpt"'
 ```
 
-Inside Codex, trust the working directory, run `/hooks` to trust `.codex/hooks.json`, then `/exit`. When the builder tries to finish, the Stop Hook runs the phase's tests first and asks it to keep fixing if they fail.
+Inside Codex, trust the working directory, run `/hooks` to trust `.codex/hooks.json`, then `/exit`. Before a serial builder stops, the Stop Hook runs the phase tests and requests fixes if they fail.
 
 ### 5. Start
 
@@ -110,7 +113,7 @@ git diff master -- harness.json .auto_dev .codex
 
 This should print nothing (the gate files were not touched). Then read the tests the builder wrote and check they really cover the spec before committing and merging yourself.
 
-**First time?** Run the bundled two-phase todo-list sample from the [guide, section 3](docs/HARNESS_GUIDE.md). It takes about 15–30 minutes and around a dozen Codex calls, and confirms your setup works.
+For a first run, try the two-phase todo project in [section 3 of the guide](docs/HARNESS_GUIDE.md).
 
 ## Commands
 
@@ -118,11 +121,11 @@ Run from the project root as `python3 -I .auto_dev/orchestrator.py <command>`.
 
 | Command | Purpose |
 | --- | --- |
-| `status` | Current phase, stage, call counts and state directory |
+| `status` | Current phase, stage, call counts, `usage` and state directory |
 | `run` / `resume` | Start, or continue from where it stopped |
 | `pin "<reason>"` | Accept your own changes to `harness.json`, `.auto_dev/` or `.codex/` |
 | `promote --manual "<reason>"` | Tests pass and you decide to accept the phase and move on |
-| `recover --retry` / `recover --verify` | Continue from "repair outcome unknown" or "advisor stopped" |
+| `recover --retry` / `recover --verify` | After an interruption in `build_in_flight` or `advisor_build_in_flight`, inspect the tree, retry or verify it, then `resume`. Only `--retry` applies to `advisor_stopped` |
 | `reset --yes` | Archive this path's state (nothing is deleted) and start again from phase 1 |
 | `adopt <old state dir>` | Take over the progress after the repository was moved or renamed |
 
@@ -132,6 +135,10 @@ Raise a cap for one run with an environment variable instead of editing `harness
 AUTO_DEV_MAX_PHASE_CLI_CALLS=30 AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto_dev/orchestrator.py resume
 ```
 
+The `usage` field in `status` groups this phase’s input, output and cached tokens by role and model. `budgets.max_phase_tokens` defaults to `0` (off). Override it with `AUTO_DEV_MAX_PHASE_TOKENS`. Checks run before dispatch. One call or a whole batch can overshoot the threshold. Missing usage pauses dispatch when the limit is on. `remaining_tokens` is `null` when usage is unknown or the limit is off.
+
+An optional phase `builders` list assigns disjoint paths to 2–4 parallel builders on the first pass. Their worktrees share Git refs. The Stop Hook is disabled for these workers. The harness verifies the combined tree and runs repairs serially. Use `.auto_dev/queue_runner.py` to queue projects manually. See the [guide](docs/HARNESS_GUIDE.md#44-並行實作與專案佇列).
+
 ## When it pauses
 
 | Message | What to do |
@@ -139,12 +146,12 @@ AUTO_DEV_MAX_PHASE_CLI_CALLS=30 AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto
 | `Reached max CLI calls (N)` | The phase's call budget is used up. Check the latest review receipt for progress, then raise `AUTO_DEV_MAX_PHASE_CLI_CALLS` and `resume` |
 | `Reached max advisor attempts (N)` | Repair attempts are used up. Run `.auto_dev/verify.sh <phase> --suite-only` to see the tests, then raise `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` or use `promote --manual` |
 | `Protected harness files differ ...` | A gate file changed. If the builder changed it, restore it as the message says; if you did, `pin` it |
-| `<role> CLI exited N` / `timed out` | Codex itself failed (quota, network, sign-in). Check the `cli.log` named in the message, fix it, then `resume` |
+| `<role> CLI exited N` / `timed out` | Check `cli.log` and `status`. Recover interrupted writes as above. Otherwise fix the cause and `resume` |
 
 ## Validation status
 
-- **Self-test**: `python3 -m unittest discover -s .auto_dev/tests` runs 52 tests against a fake Codex CLI (state machine, budgets, gate protection, timeouts, resume) without using any quota.
-- **Real Codex CLI**: the two-phase sample project ran to completion with Codex CLI v0.172.0 on Linux in a UTM VM. The plan gate, the final review (including one rejection and repair), the Stop Hook, and resuming after `Ctrl+C` were all exercised. The acceptance steps are in the [VM test guide](docs/HARNESS_VM_TEST_GUIDE.md).
+- **Offline prerelease tests.** `python3 -m unittest discover -s .auto_dev/tests` uses a fake Codex CLI and consumes no model quota.
+- **v1.3 real CLI validation.** The two-phase sample project ran to completion with Codex CLI v0.172.0 on Linux in a UTM VM. The plan gate, the final review (including one rejection and repair), the Stop Hook, and resuming after `Ctrl+C` were all exercised. The acceptance steps are in the [VM test guide](docs/HARNESS_VM_TEST_GUIDE.md).
 - **Not yet exercised**: large or non-Python projects, projects with more than two phases, the advisor's repeated-failure triage, and running directly on a macOS host.
 
 ## Documentation
diff --git a/README.md b/README.md
index 285c4f06479d22a57b2bce3bf0b30ff374ebfcc3..123a9943fe1a9f5145eeabb2568a33e4d9d10c78 100644
--- a/README.md
+++ b/README.md
@@ -4,7 +4,7 @@
 
 用官方 **Codex CLI** 全自動開發軟體的外層 harness：你寫好規格（`docs/SPEC.md`）和分期任務清單（`TASKS.md`），它就一期一期地規劃、實作、測試、審查並升階，直到全部完成。harness 與語言無關，Python、Go、TypeScript、Swift、Rust 都能用，只要每期能用一行指令跑測試。
 
-**設計重點：便宜的模型做大部分工作，最強的模型只做決策。**
+**v1.4.0-dev 預發版**。下表列出新範本的預設值，既有專案繼續使用自己的 `harness.json`。
 
 | 角色 | 預設模型 | 做什麼 |
 | --- | --- | --- |
@@ -12,35 +12,38 @@
 | `planner` | `gpt-6.2-sol` medium | 寫本期的實作計畫 |
 | `builder` | `gpt-6.2-sol` medium | 寫程式與測試，**唯一能修改檔案的角色** |
 | `reviewer` | `gpt-6.2-sol` high | 審查每期成果 |
-| `advisor_*` | `gpt-6.2-astra` | 只在三個時刻出場、永遠不寫程式：**計畫定案前把關**、**重複出錯時分診**、**全部完成前終審** |
+| `advisor_*` | `gpt-6.3-astra` | 負責計畫把關、分診、修補複審和終審。修補複審用 medium，其餘用 high |
 
-這三個時刻由程式強制觸發，不靠模型自己判斷何時該求助。
+Orchestrator 依設定觸發計畫把關和終審。顧問只做決策，寫入由 Builder 負責。
 
 其他防線：
 
 - **測試由 harness 自己驗**：每個候選版本都在臨時目錄獨立跑全部累積測試，不採信模型「我測過了」的說法。
 - **閘門檔案受保護**：`harness.json`、`.auto_dev/`、`.codex/` 一旦被改動就暫停，Builder 無法靠改測試指令過關。
-- **不會燒光額度**：每期有 CLI 呼叫次數與修補次數上限，達到就暫停等你決定。
-- **隨時可中斷、可續跑**：狀態存在 repo 外，`Ctrl+C`、當機、重開機後都能接著跑，已完成的步驟不重複付費。
+- **預算**。每期有 CLI 呼叫與修補次數上限，可另設 token 門檻。
+- **續跑**。狀態保存在 repo 外。續跑時核對分支和 HEAD，升階前核對候選樹。每期至少要有一個有效的核取項。
 
 ## 需求
 
 - macOS 或 Linux、Python 3.9 以上、Git
 - 官方 [Codex CLI](https://github.com/openai/codex)，以 ChatGPT 訂閱登入
 
-> 已驗證的組合：macOS 上 UTM VM 內的 Linux，搭配 Codex CLI v0.172.0，跑完內建的兩期範例專案。尚未在大型專案或 macOS 主機上直接驗證，詳見[驗證狀態](#驗證狀態)。
+> v1.3 在 UTM Linux VM 通過真實 Codex CLI v0.172.0 驗收。本預發版目前只用假 CLI 做離線驗證。
 
 ## 快速上手
 
 ### 1. 建立專案
 
+請使用新目錄，先確認來源是要驗收的 v1.4.0-dev 提交。若預設分支仍為舊版，clone 後先切換到已核對的提交，再匯出。
+
 ```bash
 git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/codex-autodev-harness
-mkdir -p ~/src/my-project && git -C ~/tmp/codex-autodev-harness archive HEAD | tar -xf - -C ~/src/my-project
+mkdir -p ~/src
+mkdir ~/src/my-project && git -C ~/tmp/codex-autodev-harness archive HEAD | tar -xf - -C ~/src/my-project
 cd ~/src/my-project && git init -b master
 ```
 
-匯出的只有 harness 本身與三個範本檔（`docs/SPEC.md`、`TASKS.md`、`harness.json`），本 README 與說明文件不會帶進你的專案。`.auto_dev/LICENSE` 請保留（MIT 授權要求）。
+請匯出到新目錄，保留 `.auto_dev/LICENSE`（MIT 授權要求）。匯出內容包括兩期的測試範本。**首次執行前，先把 `tests/phase_01/test_smoke.py` 和 `tests/phase_02/test_smoke.py` 的佔位測試換成實際驗收測試**，否則會刻意失敗。套用到既有專案時，先比對檔案並保留原有測試。
 
 ### 2. 寫規格、任務清單與設定
 
@@ -80,7 +83,7 @@ codex -c 'forced_login_method="chatgpt"' login
 codex -c 'forced_login_method="chatgpt"'
 ```
 
-進入 Codex 後確認信任工作目錄，輸入 `/hooks` 信任 `.codex/hooks.json`，然後 `/exit`。Stop Hook 會在 Builder 想結束時先跑當期測試，沒過就請它繼續修。
+進入 Codex 後確認信任工作目錄，輸入 `/hooks` 信任 `.codex/hooks.json`，然後 `/exit`。串行 Builder 結束前，Stop Hook 會先跑當期測試，失敗時要求修正。
 
 ### 5. 開始自動開發
 
@@ -110,7 +113,7 @@ git diff master -- harness.json .auto_dev .codex
 
 這行應該沒有輸出（閘門檔案沒被動過）。接著抽讀 Builder 寫的測試是否真的對應規格，確認沒問題再自行提交與合併。完整的審閱清單見[使用指南 3.7](docs/HARNESS_GUIDE.md)。
 
-**第一次使用建議**：先照[使用指南第 3 節](docs/HARNESS_GUIDE.md)跑內建的兩期待辦清單範例，約 15–30 分鐘、十幾次 Codex 呼叫，就能確認你的環境可用。
+首次使用可依[使用指南第 3 節](docs/HARNESS_GUIDE.md)試跑兩期的待辦清單範例。
 
 ## 常用指令
 
@@ -118,11 +121,11 @@ git diff master -- harness.json .auto_dev .codex
 
 | 指令 | 用途 |
 | --- | --- |
-| `status` | 目前的期別、階段、呼叫次數與 state 目錄 |
+| `status` | 目前期別、階段、呼叫次數、`usage` 與 state 目錄 |
 | `run` / `resume` | 開始，或從上次停下的地方接著跑 |
 | `pin "<原因>"` | 你自己改了 `harness.json`、`.auto_dev/` 或 `.codex/` 後，接受新版本 |
 | `promote --manual "<原因>"` | 測試全過、你決定直接接受當期並進入下一期 |
-| `recover --retry` / `recover --verify` | 從「修補結果未知」或「顧問建議停止」的狀態繼續 |
+| `recover --retry` / `recover --verify` | `build_in_flight` 或 `advisor_build_in_flight` 中斷時，檢查工作樹後選重試或直接驗證，再 `resume`。`advisor_stopped` 只適用 `--retry` |
 | `reset --yes` | 封存此路徑的 state（不刪除），下次從第一期重新開始 |
 | `adopt <舊 state 目錄>` | repo 搬家或改名後，接手原本的進度 |
 
@@ -132,6 +135,10 @@ git diff master -- harness.json .auto_dev .codex
 AUTO_DEV_MAX_PHASE_CLI_CALLS=30 AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto_dev/orchestrator.py resume
 ```
 
+`status` 的 `usage` 按角色、模型彙總本期輸入、輸出和快取。`budgets.max_phase_tokens` 預設 `0`（停用），可用 `AUTO_DEV_MAX_PHASE_TOKENS` 覆寫。上限在派工前檢查，單次或整批可超額。啟用後用量不明會暫停。停用或用量不明時 `remaining_tokens` 為 `null`。
+
+各期可選填 `builders` 讓 2–4 位 Builder 以互斥路徑並行做首輪實作。分片共用 Git refs、停用 Stop Hook，整合後統一驗收，後續修補串行。多專案可用 `.auto_dev/queue_runner.py` 手動排隊，詳見[分工與佇列](docs/HARNESS_GUIDE.md#44-並行實作與專案佇列)。
+
 ## 暫停時怎麼辦
 
 | 訊息 | 處置 |
@@ -139,14 +146,14 @@ AUTO_DEV_MAX_PHASE_CLI_CALLS=30 AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto
 | `Reached max CLI calls (N)` | 該期呼叫次數用完。看最新的審查收據確認有進展，再用 `AUTO_DEV_MAX_PHASE_CLI_CALLS` 調高後 `resume` |
 | `Reached max advisor attempts (N)` | 顧問修補次數用完。先跑 `.auto_dev/verify.sh <期別> --suite-only` 看測試狀態，再決定調高 `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` 或 `promote --manual` |
 | `Protected harness files differ ...` | 閘門檔案被改了。Builder 改的就照訊息還原；你自己改的就 `pin` |
-| `<role> CLI exited N` / `timed out` | Codex 本身出錯（額度、網路、登入）。看訊息裡的 `cli.log`，排除後 `resume` |
+| `<role> CLI exited N` / `timed out` | 先檢查 `cli.log` 與 `status`。有未完成的寫入時按上表復原，其餘排除原因後 `resume` |
 
 完整的訊息與處置表見[使用指南第 5 節](docs/HARNESS_GUIDE.md)。
 
 ## 驗證狀態
 
-- **自檢**：`python3 -m unittest discover -s .auto_dev/tests`，52 項，用假 Codex CLI 驗證狀態機、預算、閘門保護、逾時與續跑，不消耗額度。
-- **真實 Codex CLI**：在 macOS 上 UTM VM 內的 Linux、Codex CLI v0.172.0 跑完兩期範例專案；計畫把關、終審（包含一次終審退修與修補）、Stop Hook、`Ctrl+C` 後續跑都已實測。驗收步驟見 [VM 測試指南](docs/HARNESS_VM_TEST_GUIDE.md)。
+- **預發版離線自檢**。`python3 -m unittest discover -s .auto_dev/tests` 使用假 CLI，不消耗額度。
+- **v1.3 歷史實測**：在 macOS 上 UTM VM 內的 Linux、Codex CLI v0.172.0 跑完兩期範例專案；計畫把關、終審（包含一次終審退修與修補）、Stop Hook、`Ctrl+C` 後續跑都已實測。驗收步驟見 [VM 測試指南](docs/HARNESS_VM_TEST_GUIDE.md)。
 - **尚未實測**：大型或非 Python 專案、超過兩期的專案、重複出錯時的 advisor 分診、直接在 macOS 主機上執行。
 
 ## 文件
diff --git a/docs/CHANGELOG.md b/docs/CHANGELOG.md
index c9e29c4c1332505f19b43d24d2039651649f3e17..9996797c8309e882554d8a33c44487872a3fcadc 100644
--- a/docs/CHANGELOG.md
+++ b/docs/CHANGELOG.md
@@ -2,6 +2,14 @@
 
 各版本的完整改動報告與審查紀錄見 [`CHANGES-v1.3.md`](CHANGES-v1.3.md)、[`CHANGES-v1.2.3.md`](CHANGES-v1.2.3.md)。
 
+## v1.4.0-dev（預發版）
+
+- 新範本的四個 advisor 採用 `gpt-6.3-astra`，沿用原有 effort。舊設定繼續生效。
+- 驗證分支、HEAD、候選樹及非空清單。一般 Builder 在 `build_in_flight` 中斷後也可用 `recover --retry` 或 `recover --verify`。兩期佔位測試須先換成實際測試。
+- `status.usage` 按角色與模型彙總 token。`budgets.max_phase_tokens` 預設關閉，派工前檢查，單次或整批可超額。
+- 各期可選 2–4 位 Builder 並行首輪實作，合併驗收後串行修補。新增手動專案佇列及唯讀監看。
+- 目前僅用假 CLI 離線測試。下方真實 VM 驗收紀錄屬 v1.3。
+
 ## v1.3
 
 1. **角色重新分工**：`coordinator` 改做調查（不再寫計畫）；新增 `planner` 角色寫計畫，預設與 builder 同模型。
diff --git a/docs/HARNESS_GUIDE.md b/docs/HARNESS_GUIDE.md
index 04959892a5210b20f5f683411289559e2c8b57c5..635ef656f21c004ad5dd8184d2a3128cfb34ee70 100644
--- a/docs/HARNESS_GUIDE.md
+++ b/docs/HARNESS_GUIDE.md
@@ -1,32 +1,33 @@
-# Codex AutoDev Harness（v1.3）｜接手使用指南與 Sample Project 實戰測試手冊
+# Codex AutoDev Harness（v1.4.0-dev）｜使用指南與 Sample Project
 
-適用套件：`codex-autodev-harness-v1.3`｜需求環境：macOS 或 Linux、Python 3.9+、Git、官方 Codex CLI（ChatGPT 訂閱登入）
+本預發版適用於 macOS 或 Linux，需 Python 3.9+、Git 及以 ChatGPT 訂閱登入的官方 Codex CLI。新增功能目前僅有離線假 CLI 測試，真實 VM 驗收紀錄屬 v1.3。
 
 ## 1. 這套 Harness 是甚麼
 
-`codex-autodev-harness` 是一套與業務邏輯完全解耦的全自動 Codex CLI 開發框架，可套用到任何語言或專案（Python、Go、TypeScript、Swift、Rust 等）。它把原本散落的提示詞與人工盯場流程收斂成四個元件：
+Harness 依專案設定規劃、實作和驗證各期工作。
 
 | 檔案／目錄 | 職責 |
 | ----- | ----- |
 | `harness.json` | 專案唯一設定檔：定義分支、階段（`phases`）、各期測試指令（`test_cmd`）與測試路徑（`test_paths`）、角色模型、防空轉預算、逾時上限與 `auto_accept_on_green_cap`。 |
 | `.auto_dev/orchestrator.py` | 外層狀態機：管理 `state.json`（存於 repo 外的 `~/.local/state/codex-autodev-harness/<key>/`）、獨佔鎖、Git tree 快照、閘門完整性檢查、隔離驗證、自動勾選 `TASKS.md`、派工、升階與復原指令。 |
 | `.auto_dev/verify.sh` / `verify.py` | 通用驗證器：`--suite-only` 跑單期測試、`--all-suites` 跑所有累積期測試、`--checklist` 同時檢查 `TASKS.md` 與累積測試；也是 `TASKS.md` 解析規則的唯一來源。 |
-| `.codex/hooks.json` / `stop_gate.py` | 內層 Stop Hook：在單次 Builder 會話試圖停止時直接跑 `--suite-only`（有逾時上限），最多阻擋 `max_hook_blocks`（預設 3）次並回傳具體失敗輸出與綁定收據。 |
+| `.codex/hooks.json` / `stop_gate.py` | 內層 Stop Hook：在串行 Builder 會話試圖停止時直接跑 `--suite-only`（有逾時上限），最多阻擋 `max_hook_blocks`（預設 3）次並回傳具體失敗輸出與綁定收據。 |
+| `.auto_dev/queue_runner.py` | 管理明確加入本機佇列的專案，見 4.4。 |
 
-### 角色分工（v1.3）
+### 角色分工（v1.4.0-dev）
 
-v1.3 採用「advisor 只做決策、便宜模型做其餘工作」的分工：最強的模型永遠不寫程式，只在三個時刻出場，而且這三個時刻由 orchestrator 的程式強制觸發，不靠模型自己判斷何時該求助。
+新範本四個 advisor 角色使用 `gpt-6.3-astra`，沿用原有 effort。既有專案繼續使用 `harness.json` 指定的模型。
 
 | 角色（`harness.json` 的 `models` 鍵） | 預設模型 | 做什麼 | 何時 |
 | ----- | ----- | ----- | ----- |
 | `coordinator` | `gpt-6-luna` low | 調查：整理相關檔案、既有介面、測試方式與規格限制，只出筆記，**不寫計畫** | 每期開頭一次 |
 | `planner` | `gpt-6.2-sol` medium | 依調查筆記寫本期實作計畫，唯讀 | 每期開頭一次 |
-| `advisor_plan` | `gpt-6.2-astra` high | **advisor 時刻 1：計畫定案前把關**，核准或附上必須遵守的修正條款 | 每期開頭一次 |
+| `advisor_plan` | `gpt-6.3-astra` high | **advisor 時刻 1：計畫定案前把關**，核准或附上必須遵守的修正條款 | 每期開頭一次 |
 | `builder` | `gpt-6.2-sol` medium | 寫程式與測試（唯一可寫入的角色） | 每次實作或修補 |
 | `reviewer` | `gpt-6.2-sol` **high** | 審查候選，比 builder 多一級推理強度 | 每輪審查 |
-| `advisor_triage` | `gpt-6.2-astra` high | **advisor 時刻 2：重複出錯時**分診並指定修補方向 | 審查退修達上限、Stop Hook 擋滿、或隔離驗證連續失敗 `max_verify_failures` 次 |
-| `advisor_reviewer` | `gpt-6.2-astra` medium | 審查顧問修補後的候選 | 每次顧問修補後 |
-| `advisor_final` | `gpt-6.2-astra` high | **advisor 時刻 3：工作結束前**對整份工作（從起點到最終候選）終審 | 只在最後一期審查通過後一次 |
+| `advisor_triage` | `gpt-6.3-astra` high | **advisor 時刻 2：重複出錯時**分診並指定修補方向 | 審查退修達上限、Stop Hook 擋滿、或隔離驗證連續失敗 `max_verify_failures` 次 |
+| `advisor_reviewer` | `gpt-6.3-astra` medium | 審查顧問修補後的候選 | 每次顧問修補後 |
+| `advisor_final` | `gpt-6.3-astra` high | **advisor 時刻 3：工作結束前**對整份工作（從起點到最終候選）終審 | 最後一期審查通過後，退修完成後重審 |
 
 * `advisor_gates` 可關閉計畫把關（`"plan": false`）或終審（`"final": false`）。關閉屬於擁有人在設定檔中的明確選擇，此時對應的 advisor 時刻就不會發生。
 * 終審不通過時走既有的顧問修補流程（builder 修、`advisor_reviewer` 驗證終審意見是否修完、再終審一次），次數受 `max_advisor_attempts` 限制；用完時暫停，由擁有人決定。
@@ -35,10 +36,15 @@ v1.3 採用「advisor 只做決策、便宜模型做其餘工作」的分工：
 * **預算**：計畫把關與終審計入 `max_phase_cli_calls`，不計入 `max_advisor_attempts`；後者只限制顧問修補的次數。
 * 舊的 `harness.json` 沒有 `planner`、`advisor_plan`、`advisor_final` 時，分別沿用 `builder`、`advisor_triage`、`advisor_triage` 的設定；沒有 `advisor_gates` 時兩道把關都開啟。
 
-**額度估算**：一切順利時，每期 5 次 CLI 呼叫（調查、計畫、計畫把關、實作、審查），整個工作最後再加 1 次終審；v1.2.3 是每期 3 次。其中 advisor（astra）每期 1 次、全程多 1 次。`max_phase_cli_calls` 也要相應留足：最後一期若終審退修，會再多出約 3 次（修補、advisor 複審、再次終審），範例因此設 14。UTM VM 實測中最後一期用了 10 次（含一次被中斷的呼叫與一次終審退修）。
+**額度估算**：串行且一切順利時，每期 5 次 CLI 呼叫（調查、計畫、計畫把關、實作、審查），整個工作最後再加 1 次終審；v1.2.3 是每期 3 次。其中 advisor（astra）每期 1 次、全程多 1 次。`max_phase_cli_calls` 也要相應留足：最後一期若終審退修，會再多出約 3 次（修補、advisor 複審、再次終審），範例因此設 14。v1.3 的 UTM VM 實測中最後一期用了 10 次（含一次被中斷的呼叫與一次終審退修）。
 
 ### 內建防線
 
+**v1.4.0-dev**
+
+* 在續跑與升階時核對專案分支、HEAD 和受審候選樹。進行中請保留原分支與 HEAD，若候選內容已變，重新驗證與審查。
+* 每期的 `TASKS.md` 區段都要有能解析的核取項。空白清單無法通過驗收。
+
 **v1.3 新增**
 
 * **advisor 三個時刻**：計畫定案前把關、重複出錯時分診、工作結束前終審（見上方角色分工）。
@@ -51,21 +57,21 @@ v1.3 採用「advisor 只做決策、便宜模型做其餘工作」的分工：
 * **前期測試與驗收條款警示**：已升階各期的 `test_paths`、規格書，以及 `TASKS.md` 的文字（不含勾選狀態）在本期被改動時，會以 `GATE INTEGRITY WARNINGS` 標示給 Reviewer，並阻擋綠燈達上限自動升階。
 * **單一 `TASKS.md` 解析器**：自動勾選與 `--checklist` 共用同一套規則，巢狀項目不再造成測試全綠卻空轉，`## Hardening`、`## Backlog` 等非 Phase 區段也不再被誤勾（規則見 4.2）。
 * **state 與 repo 綁定**：載入時驗證 state 的 base commit 與 tree 確實存在於此 repo，同路徑重建的 repo 不會再直接印出「全部完成」；並提供 `reset`、`adopt`、`run --fresh`。
-* **可復原，不必手改 `state.json`**：Builder CLI 在顧問修補中途失敗或逾時，直接 `resume` 即可重跑；orchestrator 本身被中斷時用 `recover`。分診 CLI 失敗不消耗顧問次數。
-* **逾時上限**：CLI（`cli_timeout_seconds`，預設 1800 秒）與每次驗證（`test_timeout_seconds`，預設 900 秒）都有上限，逾時會終止整個行程群組；CLI 逾時改為 `Paused`，`cli.log` 會保留且改為即時寫入。
+* **顧問修補復原**。修補中斷時，先看 `status`。寫入結果不明時使用 `recover`，詳見 5.1。分診 CLI 失敗不消耗顧問修補次數。
+* **逾時上限**：CLI（`cli_timeout_seconds`，預設 1800 秒）與每次驗證（`test_timeout_seconds`，預設 900 秒）都有上限，逾時會終止整個行程群組；CLI 逾時改為 `Paused`，即時輸出分別保留在 `cli.stdout.log` 和 `cli.stderr.log`。
 
 **沿用 v1.2 / v1.1**
 
 * **測試全綠自動勾選 `TASKS.md`**：只要外層隔離測試（`--all-suites`）全過，就由 `orchestrator.py` 自動勾選對應 Phase 的核取方塊，Builder 不需要手動打勾。
 * **Stop Hook 只驗 `--suite-only`**：失敗時附帶實際測試錯誤摘要，不會被未勾選文字阻擋。
 * **綠燈達上限自動升階（`auto_accept_on_green_cap`，預設關閉）**：開啟後，當 `advisor_attempt` 達上限、累積隔離測試全綠且沒有閘門警示時，自動補勾 `TASKS.md`、寫入 `auto-accept-on-green-cap` 審計收據並升階；否則嚴格 `Paused`。可用 `AUTO_DEV_AUTO_ACCEPT_ON_GREEN_CAP=1` 臨時開啟（`=0` 臨時關閉）。
-* **雙重預算熔斷**：每次呼叫模型前檢查 `max_advisor_attempts`（預設 `5`）與 `max_phase_cli_calls`（預設 `20`）。
+* **呼叫預算**。每期最多執行 `max_phase_cli_calls` 次 CLI（預設 20），其中顧問修補受 `max_advisor_attempts` 限制（預設 5）。
 * **`r2+` 複審封頂（Delta-Only Re-review）與條款綁定**：第 1 輪凍結阻擋清單（`r1_findings`）並綁定 `blocked_criteria`；第 2 輪起只驗證 `r1` 清單是否修完與有無回歸（閘門警示除外）。
 * **最後全綠基準（`last_green_tree`）**：每次測試全綠即記錄 `refs/codex-harness/<key>/p<N>-last-green`，升階時另記 `p<N>-promoted`；`promote --manual` 供擁有人條件升階。
 
 ## 2. 第一步：零額度離線自檢（不呼叫任何雲端模型）
 
-先在臨時目錄驗證環境與 Harness 本身（全程使用假 Codex CLI，零模型額度消耗）：
+先在新目錄取得要驗收的提交，再執行離線測試。若預設分支尚未包含預發版，請先切換至已核對的 v1.4.0-dev 提交。
 
 ```bash
 mkdir -p ~/tmp/harness-selftest
@@ -75,12 +81,7 @@ bash -n .auto_dev/verify.sh
 python3 -m unittest discover -s .auto_dev/tests -v
 ```
 
-預期 **52 項回歸測試全部 `ok`**，最後一行是 `OK`，約需 1–2 分鐘（其中幾項刻意等待逾時）。涵蓋範圍：
-
-* 沿用的 10 項：兩期升階、紅燈熔斷、CLI 呼叫上限、Stop Hook 有限預算、`promote --manual`、`r2+` Delta-Only、自動勾選、綠燈達上限升階與預設暫停、自相矛盾的 `approve` 拒絕。
-* v1.2.3 新增的 25 項：Builder 改動受保護檔案、`pin`、前期測試警示、在工作區外執行可信副本、`TASKS.md` 解析規則、同路徑殘留 state、repo 搬移與 `adopt`、`recover`、CLI／測試／Stop Hook 逾時、預算預設值、Python 3.9 相容性、Stop Hook 只作用於 Builder、`export-ignore` 無法藏測試、同模板 clone 不誤判搬移、後續 Phase 看到已勾選的 `TASKS.md` 等。
-* v1.3 新增的 8 項：各角色的模型與 sandbox、計畫把關的修正條款會傳給 Builder、關閉把關、舊設定沿用既有角色、規劃步驟暫停後不重複付費、連續驗證失敗升級給 advisor、終審退修走顧問修補、終審退修但顧問次數用完時暫停。
-* v1.3 發布前補強的 9 項：綠燈達上限自動升階也要通過終審、終審意見在續跑後仍交給 advisor reviewer、終審暫停後工作樹被改會重新驗證、新角色設定在啟動時驗證、v1.2.3 設定與 state 可直接續跑、CLI 結果檔缺少時只讀 stdout、所有輸出 schema 符合嚴格模式等。
+預期最後一行是 `OK`。記錄實際測試數和略過項。離線測試涵蓋角色、預算、驗收、故障復原及舊設定相容性。
 
 ## 3. 第二步：用 Sample Project 做端對端實戰測試
 
@@ -88,12 +89,11 @@ python3 -m unittest discover -s .auto_dev/tests -v
 
 ### 3.1 建立 Sample Project 並初始化 Git
 
-`master` 只放乾淨基準，自動開發在 `feat/auto-dev` 進行（與 `harness.json` 的 `branch` 一致）：
+使用新目錄，避免覆寫舊專案。`master` 放乾淨基準，開發在 `feat/auto-dev` 進行。下例沿用第 2 節的來源，匯出前請確認已在要驗收的 v1.4.0-dev 提交。
 
 ```bash
-mkdir -p ~/src/sample-todo-autodev
-git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/harness-src
-git -C ~/tmp/harness-src archive HEAD | tar -xf - -C ~/src/sample-todo-autodev
+mkdir -p ~/src
+mkdir ~/src/sample-todo-autodev && git -C ~/tmp/harness-selftest archive HEAD | tar -xf - -C ~/src/sample-todo-autodev
 cd ~/src/sample-todo-autodev
 git init -b master
 ```
@@ -146,16 +146,17 @@ cat << 'EOF' > harness.json
     "planner": {"model": "gpt-6.2-sol", "effort": "medium"},
     "builder": {"model": "gpt-6.2-sol", "effort": "medium"},
     "reviewer": {"model": "gpt-6.2-sol", "effort": "high"},
-    "advisor_plan": {"model": "gpt-6.2-astra", "effort": "high"},
-    "advisor_triage": {"model": "gpt-6.2-astra", "effort": "high"},
-    "advisor_reviewer": {"model": "gpt-6.2-astra", "effort": "medium"},
-    "advisor_final": {"model": "gpt-6.2-astra", "effort": "high"}
+    "advisor_plan": {"model": "gpt-6.3-astra", "effort": "high"},
+    "advisor_triage": {"model": "gpt-6.3-astra", "effort": "high"},
+    "advisor_reviewer": {"model": "gpt-6.3-astra", "effort": "medium"},
+    "advisor_final": {"model": "gpt-6.3-astra", "effort": "high"}
   },
   "budgets": {
     "max_review_rounds": 2,
     "max_verify_failures": 2,
     "max_advisor_attempts": 3,
     "max_phase_cli_calls": 14,
+    "max_phase_tokens": 0,
     "max_hook_blocks": 3,
     "cli_timeout_seconds": 900,
     "test_timeout_seconds": 300,
@@ -180,6 +181,8 @@ cat << 'EOF' > harness.json
 EOF
 ```
 
+**交付前先準備測試。** 在這份全新範例內，把 `tests/phase_01/test_smoke.py` 的佔位測試換成「空資料庫的 `list` 回傳 `[]`」，把 `tests/phase_02/test_smoke.py` 換成「空資料庫的 `summary` 回傳三個零」。以獨立暫存資料庫執行真實 CLI，核對退出碼和 JSON。這兩個範本故意令測試失敗，首次 `run` 前要完成替換。已有專案請先比對檔案，保留現有測試。
+
 `harness.json` 一定要在**第一次 `run` 之前**寫好並提交：首次 `run` 會把它連同 `.auto_dev/`、`.codex/` 釘選為受保護基準，之後再改就必須 `pin`（見 5）。
 
 ### 3.3 提交乾淨基準並開出自動開發分支
@@ -305,6 +308,29 @@ Harness 不會 commit，成果都留在 `feat/auto-dev` 的工作樹。正式提
 * **設定先定案再啟動**：首次 `run` 時釘選的基準包含 `harness.json`、`.auto_dev/`、`.codex/`。調整預算優先用環境變數（見 5.2），不需要 `pin`。
 * **需要更強隔離時**：repo 內的 `.auto_dev/orchestrator.py` 本身位於 Builder 可寫的工作區。可把 `.auto_dev/` 複製到工作區外，在 repo 根目錄執行 `python3 -I /可信路徑/.auto_dev/orchestrator.py run`。這份副本不受 Builder 影響；repo 內的 `.auto_dev/` 仍會與基準比對，所以副本請保持與 repo 內相同的版本。
 
+### 4.4 並行實作與專案佇列
+
+預設每期由一位 Builder 實作。互相獨立的工作可在該期物件加入以下 `builders` 欄位。
+
+```json
+{"builders": [
+  {"id": "core", "task": "實作資料層及其測試", "paths": ["src/core", "tests/phase_01/test_core.py"]},
+  {"id": "cli", "task": "實作指令介面及其測試", "paths": ["src/cli", "tests/phase_01/test_cli.py"]}
+]}
+```
+
+每批 2–4 位，各用唯一 ID 和互不重疊的 repo 相對路徑。不得用 glob、父子重疊路徑、規格、任務清單、閘門檔或前期測試路徑。首輪各自使用獨立工作樹，仍共享 Git refs。每個分片各佔一次 CLI 呼叫，分片不啟用 Stop Hook。合併結果由外層統一驗收與審查，後續修補串行。若失敗，核對該次 `manifest.json` 及主工作樹再決定復原方式。
+
+本機佇列只處理主動加入的專案。從可信的 harness 目錄執行，`REPO` 為已設定開發分支的專案 Git 根目錄。下列 `watch` 預設持續顯示狀態，`--once` 只取一次。
+
+```text
+python3 -I .auto_dev/queue_runner.py enqueue "$REPO"
+python3 -I .auto_dev/queue_runner.py run --retries 1
+python3 -I .auto_dev/queue_runner.py watch --once
+```
+
+`run` 依序處理啟動時已排隊的工作，預設只對標為可重試的唯讀角色逾時多試一次。`attention` 或意外中止的 `running` 需要查閱該專案的 `status` 和紀錄。`watch` 只讀取狀態。此工具在前景執行，沒有常駐服務或排程器。核對已完成或中斷的紀錄並確認相關程序均已結束後，才可用 `python3 -I .auto_dev/queue_runner.py archive JOB_ID` 封存佇列收據。封存不會重設專案狀態或自動重派。
+
 ## 5. 日常維運、熔斷恢復與故障排除
 
 ### 5.1 狀況訊息與處置
@@ -314,16 +340,17 @@ Harness 不會 commit，成果都留在 `feat/auto-dev` 的工作樹。正式提
 | `Paused: Reached max advisor attempts (N)` | 該 Phase 顧問退修達上限，且測試未全綠、`auto_accept_on_green_cap` 關閉，或有閘門警示（會先印出 `Not auto-accepting Phase N`）。 | 先跑 `.auto_dev/verify.sh <phase> --suite-only`，並查看 `$STATE_DIR/p<phase>-advisor-triage-*.json`；確認方向後用 `AUTO_DEV_MAX_ADVISOR_ATTEMPTS=8 python3 -I .auto_dev/orchestrator.py resume` 多給 3 輪。 |
 | `Paused: Reached max CLI calls (N)` | 該 Phase 總模型呼叫數達上限。 | 檢查 `$STATE_DIR` 最新審核收據確認沒有無意義重審；確認有進展再用 `AUTO_DEV_MAX_PHASE_CLI_CALLS=30 python3 -I .auto_dev/orchestrator.py resume` 續跑。 |
 | `Paused: Protected harness files differ from the pinned baseline` | `harness.json`、`.auto_dev/` 或 `.codex/` 與基準不同；訊息會列出每個檔案（`A` 新增、`M` 修改、`D` 刪除）。 | **Builder 改的**：刪除 `A` 的檔案，其餘照訊息執行 `git restore --source=<baseline> --worktree -- <path>`，再 `resume`。**你自己改的**：`python3 -I .auto_dev/orchestrator.py pin "原因"` 接受新版本，再 `resume`。 |
-| `Paused: <role> CLI exited N` | Codex CLI 非零退出（額度、網路、登入等）。 | 查看訊息中的 `cli.log`，排除原因後直接 `resume`；顧問修補中途失敗也會自動重跑同一次修補。 |
-| `Paused: <role> CLI timed out after Ns` | 超過 `cli_timeout_seconds`，整個行程群組已終止。 | 查看 `cli.log` 判斷是卡住還是單純太慢；後者用 `AUTO_DEV_CLI_TIMEOUT=3600 python3 -I .auto_dev/orchestrator.py resume`。 |
+| `<role> CLI exited N` | CLI 非零退出。 | 查 `cli.log` 及 `status`。有未完成寫入時先照下方復原，其餘修正後 `resume`。 |
+| `<role> CLI timed out after Ns` | 超過 `cli_timeout_seconds`。 | 檢查行程及 `status`，先處理未完成的寫入，再視需要調整 `AUTO_DEV_CLI_TIMEOUT`。 |
 | 審查回饋或 `feedback` 出現 `Verification timed out after Ns` | 單次驗證超過 `test_timeout_seconds`，視為驗證失敗並回饋給 Builder。 | 測試本身卡住要修測試；只是需要更久則用 `AUTO_DEV_TEST_TIMEOUT=1800` 續跑（改 `harness.json` 需要 `pin`）。 |
-| `Paused: Advisor repair outcome unknown` | orchestrator 本身在顧問修補中途被中斷（`Ctrl+C`、當機、斷電）。 | 先跑 `.auto_dev/verify.sh <phase> --all-suites` 看工作樹狀態。要重跑修補：`recover --retry`；要把目前工作樹當成修補結果直接驗證審查：`recover --verify`；之後 `resume`。 |
+| `build_in_flight` 或 `advisor_build_in_flight` | Builder 寫入結果待確認。 | 先檢查 `git diff`、新增檔及測試。用 `recover --retry` 重做，或 `recover --verify` 驗證目前工作樹，之後 `resume`。 |
+| `Reached max phase tokens` 或用量不完整 | 本期達到門檻或有未量得的呼叫。 | 查看 `status` 的 `usage` 及該次 CLI 紀錄。用量未知時調高上限仍會暫停。 |
 | `Paused: Final advisor review requested changes, but the advisor attempts … are used up` | 終審要求修改，但最後一期的顧問次數已用完。 | 查看 `$STATE_DIR/final-review-*.json` 的意見。同意就用 `AUTO_DEV_MAX_ADVISOR_ATTEMPTS=<更大的數字> python3 -I .auto_dev/orchestrator.py resume` 讓 advisor 分診修補；判斷不需要修就用 `promote --manual` 接受。 |
 | `Phase N: isolated verification failed 2 times in a row; handing off to the advisor.` | 隔離驗證連續失敗達 `max_verify_failures`，轉交 advisor 分診（不是錯誤）。 | 無須處理；若想多給 Builder 幾次自行修正的機會，調高 `AUTO_DEV_MAX_VERIFY_FAILURES`（`0` 為停用）。 |
 | `Paused: Advisor stopped: …` | 顧問分診判定應停止（例如規格矛盾）。 | 修正規格或 `TASKS.md` 後用 `recover --retry` 重新分診，或用 `promote --manual` 接受本期。 |
 | `Error: State … does not belong to this repository` | 此路徑留有另一個 repo 的 state（例如刪掉重建）。 | `python3 -I .auto_dev/orchestrator.py reset --yes`，舊 state 會封存到 `$STATE_DIR/archive/<時間>/`，不會刪除。 |
 | `Error: No state exists for this path, but … holds state for this repository` | repo 搬移或改名，state 仍記在舊路徑下。 | 要接續：`python3 -I .auto_dev/orchestrator.py adopt <訊息中的 state_dir>`；要另起一輪：`run --fresh`。 |
-| `Interrupted: child processes were terminated` | 你按了 `Ctrl+C` 或送出終止信號，所有子行程已一併終止。 | 先看 `status`；一般情況直接 `resume`，若停在 `advisor_build_in_flight` 照上面處理。 |
+| `Interrupted: child processes were terminated` | 你按了 `Ctrl+C` 或送出終止信號，所有子行程已一併終止。 | 先看 `status`；一般情況直接 `resume`，若停在 `build_in_flight` 或 `advisor_build_in_flight` 照上面處理。 |
 | 某輪修補把原本會過的舊測試改壞 | 後續修改引入回歸。 | 用 `status` 的 `last_green_tree` 執行 `git diff <last_green_tree>` 對照，或還原至 `refs/codex-harness/<key>/p<phase>-last-green`（前一期升階時的樹在 `p<phase>-promoted`）。 |
 | 離線測試全過、僅剩非關鍵意見想先升階 | 擁有人決定以條件批准進入下階段。 | `python3 -I .auto_dev/orchestrator.py promote --manual "原因說明"`：自動跑累積測試、補勾 `TASKS.md`、寫入審計收據並推進至下一 Phase；有閘門警示會印出但不阻擋。執行中的 `run` 持有鎖時會拒絕。 |
 
@@ -337,6 +364,7 @@ Harness 不會 commit，成果都留在 `feat/auto-dev` 的工作樹。正式提
 | ----- | ----- | ----- |
 | `AUTO_DEV_MAX_ADVISOR_ATTEMPTS` | `max_advisor_attempts` | 5 |
 | `AUTO_DEV_MAX_PHASE_CLI_CALLS` | `max_phase_cli_calls` | 20 |
+| `AUTO_DEV_MAX_PHASE_TOKENS` | `max_phase_tokens`（`0` 停用） | 0 |
 | `AUTO_DEV_MAX_REVIEW_ROUNDS` | `max_review_rounds` | 2 |
 | `AUTO_DEV_MAX_VERIFY_FAILURES` | `max_verify_failures`（`0` 停用） | 2 |
 | `AUTO_DEV_MAX_HOOK_BLOCKS` | `max_hook_blocks` | 3 |
@@ -346,6 +374,10 @@ Harness 不會 commit，成果都留在 `feat/auto-dev` 的工作樹。正式提
 | `CODEX_HARNESS_STATE_ROOT` | state 根目錄 | `~/.local/state/codex-autodev-harness` |
 | `CODEX_CLI_BIN` | Codex CLI 執行檔 | `codex` |
 
+`status` 的 `usage` 顯示本期按角色、模型統計的輸入、輸出及快取。`total_tokens` 為已知 input 與 output 之和，快取命中是 input 的一部分。`unknown_calls` 包括欠缺用量的舊呼叫。`remaining_tokens` 在停用或用量不明時為 `null`。啟用門檻後，每次呼叫或並行批次開始前核對，達標或總量未知會暫停。已派出的單次或整批工作可超額。
+
+升級到 v1.4.0-dev 時先核對變更，保留專案自己的測試、模型與設定。進行中的專案沿用既有 `pin` 流程，舊呼叫缺失的用量會留作未知。下列 5.3、5.4 為歷史升級步驟。
+
 ### 5.3 從 v1.2.3 升級到 v1.3
 
 1. 用 v1.3 的 `.auto_dev/`、`.codex/` 覆蓋專案內的同名目錄。`harness.json` 可以不改（新角色會沿用既有設定、兩道把關預設開啟）；要照 v1.3 的分工就補上 `planner`、`advisor_plan`、`advisor_final`，把 `reviewer` 的 `effort` 改成 `high`，並視需要加入 `max_verify_failures` 與 `advisor_gates`。
@@ -368,18 +400,18 @@ Harness 不會 commit，成果都留在 `feat/auto-dev` 的工作樹。正式提
 
 * 當期測試仍由 Builder 撰寫，覆蓋是否足夠只由 Reviewer 判斷；`test_paths` 只保護已升階各期的測試。
 * repo 內的 `orchestrator.py` 位於 Builder 可寫範圍：執行中的 orchestrator 會在每次 Builder 結束後立刻偵測改動，但若偵測到後未還原就重新啟動，跑的就是被改過的程式。需要時改用 4.3 的工作區外可信副本。
-* 實證過的組合是 v1.2.2 + 真實 Codex CLI，在 macOS 上 UTM VM 內的 Linux 執行。v1.2.3 起只用假 CLI 驗證過（Linux），與真實 CLI 的互動請依 5.7 驗收；直接在 macOS 主機上執行則從未驗證。
+* v1.3 曾在 macOS 上的 UTM Linux VM 用 Codex CLI v0.172.0 跑完兩期範例。v1.4.0-dev、直接在 macOS 宿主執行及大型專案仍待實測。
 
 ### 5.7 真實 Codex CLI 驗收清單
 
 逐步操作、可直接複製的檢查指令與結果回報表見 [`HARNESS_VM_TEST_GUIDE.md`](HARNESS_VM_TEST_GUIDE.md)。
 
-v1.2.2 已在 macOS 上 UTM VM 內的 Linux，搭配真實 Codex CLI 實測成功，這是目前唯一實證過的組合。v1.2.3 之後的版本只用假 CLI 測過，第一次在 VM 跑 Sample Project 時請逐項確認：
+請在預發版的確切提交上完整驗收，另外記錄模型、CLI 版本和用量欄位。
 
-1. **每次呼叫都有寫出結果檔**：`$STATE_DIR/p*-*/result.txt` 對每個角色的呼叫都存在。如果某些呼叫沒有，代表走了「改讀 stdout」的備援路徑；請檢查該次的 `cli.stdout.log` 是否只有模型的回答。
+1. **結果**。成功呼叫優先讀取 `result.txt`，缺檔時從 JSONL 的最後一則 `agent_message` 取答覆，舊 CLI 的純文字輸出仍可用。核對計畫沒有混入事件或 stderr。
 2. **`cli.log` 格式與 v1.2.2 相同**：stdout、`--- STDERR ---`、stderr。
-3. **Stop Hook 只作用於 Builder**：`$STATE_DIR/hook-receipts/stop-*.json` 的 run id 只對應 Builder 的呼叫（16 個字元的 id），唯讀角色沒有收據，也沒有被阻擋。
-4. **Ctrl+C 能乾淨停止**：在 CLI 呼叫進行中按 `Ctrl+C`，`codex` 行程會結束（`ps` 看不到殘留），`status` 正常，之後 `resume` 能接著跑。
+3. **Stop Hook 只作用於串行 Builder**：`$STATE_DIR/hook-receipts/stop-*.json` 的 run id 只對應 Builder 的呼叫（16 個字元的 id），唯讀角色沒有收據，也沒有被阻擋。
+4. **中斷與復原**。`Ctrl+C` 後檢查子行程及 `status`。寫入中斷依 5.1 選擇 `recover` 再續跑。
 5. **逾時**：可選。用 `AUTO_DEV_CLI_TIMEOUT=60` 跑一次，確認逾時後是 `Paused: … timed out`，且沒有殘留的 `codex` 行程。
 6. **隔離驗證**：`--all-suites` 在臨時目錄中能找到並執行所有測試（輸出中的測試數量與在 repo 內直接跑一致）。
 
diff --git a/docs/HARNESS_VM_TEST_GUIDE.md b/docs/HARNESS_VM_TEST_GUIDE.md
index a372a48c672220d78ca25ce161cfebe0797e3a82..c21227bb399f19a0b6454c5fe5409167a59c73f3 100644
--- a/docs/HARNESS_VM_TEST_GUIDE.md
+++ b/docs/HARNESS_VM_TEST_GUIDE.md
@@ -1,12 +1,12 @@
-# Codex AutoDev Harness v1.3｜UTM VM 真實 Codex CLI 驗收測試指南
+# Codex AutoDev Harness v1.4.0-dev｜UTM VM 真實 Codex CLI 驗收指南
 
-**目的**：v1.2.2 已在 macOS 上 UTM VM 內的 Linux，搭配真實 Codex CLI 實測成功。v1.2.3 與 v1.3 只用假 CLI 測過。這份指南用 Sample Project（2 期的 Python 待辦清單 CLI）在同一個 VM 環境驗證 v1.3，結果決定能不能把 `dev` 合併進 `master`。
+本預發版目前只用假 CLI 離線驗證。以下以兩期 Python 待辦清單專案記錄真實 CLI 的驗收步驟。
 
-**測試版本**：`caydendevelop/codex-autodev-harness` 的 `master` 分支（v1.3，含 v1.2.3 全部修正）。這份指南已於 2026-12-01 在 UTM VM 用真實 Codex CLI v0.172.0 跑過一次，結果記錄在 `docs/CHANGES-v1.3.md` 第 8 節。
+2026-12-01 的 UTM Linux VM 實測使用 v1.3 和 Codex CLI v0.172.0，歷史結果見 [v1.3 第 8 節](CHANGES-v1.3.md)。
 
-**預估**：約 15–30 分鐘。順利時 11 次 Codex 呼叫（每期 5 次，加 1 次終審），會用到 ChatGPT 訂閱額度；`max_phase_cli_calls` 設為 14，最壞情況每期最多 14 次。
+串行流程若一次通過，預計共 11 次模型呼叫，每期最多 14 次。真實驗收會消耗訂閱額度。
 
-> 下面所有指令都在 VM 內的 Linux 終端機執行。每段指令可以直接複製。
+> 以下在 VM 的 Linux 終端機執行。先確認範例與自檢目錄都是新路徑。已有檔案時另選新目錄，並同步調整後續指令。
 
 ---
 
@@ -40,25 +40,27 @@ codex -c 'forced_login_method="chatgpt"' login status
 ## 1. 離線自檢（不耗額度）
 
 ```bash
-rm -rf ~/tmp/harness-selftest
+mkdir -p ~/tmp
 git clone https://github.com/caydendevelop/codex-autodev-harness ~/tmp/harness-selftest
 ```
 
+切換到要驗收的 v1.4.0-dev 提交，記錄 `git -C ~/tmp/harness-selftest rev-parse HEAD`、CLI 版本及可用的模型。若這份 checkout 仍是 v1.3，先取得預發版再繼續。
+
 ```bash
 cd ~/tmp/harness-selftest && python3 -m unittest discover -s .auto_dev/tests
 ```
 
-**預期**：最後一行 `OK`（不帶 `skipped`），共 52 項（約 1–2 分鐘）。若失敗，先停在這裡，把輸出記下來。
+預期最後一行 `OK`。記錄實際測試數及略過項，失敗時先檢查輸出。
 
 ---
 
 ## 2. 建立 Sample Project
 
-如果之前在同一個路徑跑過，先整個刪掉，避免沿用舊的 state：
+匯出剛才完成自檢的提交，只在全新的範例目錄執行以下步驟。
 
 ```bash
-rm -rf ~/src/sample-todo-autodev && mkdir -p ~/src/sample-todo-autodev
-git -C ~/tmp/harness-selftest archive HEAD | tar -xf - -C ~/src/sample-todo-autodev
+mkdir -p ~/src
+mkdir ~/src/sample-todo-autodev && git -C ~/tmp/harness-selftest archive HEAD | tar -xf - -C ~/src/sample-todo-autodev
 cd ~/src/sample-todo-autodev && git init -b master
 ```
 
@@ -112,16 +114,17 @@ cat << 'EOF' > harness.json
     "planner": {"model": "gpt-6.2-sol", "effort": "medium"},
     "builder": {"model": "gpt-6.2-sol", "effort": "medium"},
     "reviewer": {"model": "gpt-6.2-sol", "effort": "high"},
-    "advisor_plan": {"model": "gpt-6.2-astra", "effort": "high"},
-    "advisor_triage": {"model": "gpt-6.2-astra", "effort": "high"},
-    "advisor_reviewer": {"model": "gpt-6.2-astra", "effort": "medium"},
-    "advisor_final": {"model": "gpt-6.2-astra", "effort": "high"}
+    "advisor_plan": {"model": "gpt-6.3-astra", "effort": "high"},
+    "advisor_triage": {"model": "gpt-6.3-astra", "effort": "high"},
+    "advisor_reviewer": {"model": "gpt-6.3-astra", "effort": "medium"},
+    "advisor_final": {"model": "gpt-6.3-astra", "effort": "high"}
   },
   "budgets": {
     "max_review_rounds": 2,
     "max_verify_failures": 2,
     "max_advisor_attempts": 3,
     "max_phase_cli_calls": 14,
+    "max_phase_tokens": 0,
     "max_hook_blocks": 3,
     "cli_timeout_seconds": 900,
     "test_timeout_seconds": 300,
@@ -146,6 +149,8 @@ cat << 'EOF' > harness.json
 EOF
 ```
 
+**交付前先準備測試。** 在這份全新範例內，把 `tests/phase_01/test_smoke.py` 的佔位測試換成「空資料庫的 `list` 回傳 `[]`」，把 `tests/phase_02/test_smoke.py` 換成「空資料庫的 `summary` 回傳三個零」。以獨立暫存資料庫執行真實 CLI，核對退出碼和 JSON。這兩個範本故意令測試失敗，首次 `run` 前要完成替換。已有專案請先比對檔案，保留現有測試。
+
 ### 2.2 提交基準並開出自動開發分支
 
 ```bash
@@ -179,7 +184,7 @@ python3 -I .auto_dev/orchestrator.py status
 python3 -I .auto_dev/orchestrator.py run
 ```
 
-`status` 應顯示 `"initialized": false` 與 `"harness_version": "1.3.0"`。若出現 `state_problem` 或 `state_for_this_repo_elsewhere`，先執行 `python3 -I .auto_dev/orchestrator.py reset --yes` 再 `run`。
+`status` 應顯示 `"initialized": false` 與 `"harness_version": "1.4.0-dev"`。若狀態屬其他專案，先核對路徑與分支。移動過的專案用 `adopt`，原路徑殘留的舊狀態才用 `reset --yes` 封存。
 
 ### 3.2 終端機 B：設定 `STATE_DIR` 並監看
 
@@ -207,11 +212,12 @@ pgrep -fa "codex exec" || echo "no codex process left"
 cd ~/src/sample-todo-autodev && python3 -I .auto_dev/orchestrator.py status
 ```
 
-**預期**：終端機 A 印出 `Interrupted: child processes were terminated. ...`，沒有殘留的 `codex exec` 行程，`status` 的 `stage` 是 `build`。
+預期終端機 A 顯示中斷，沒有殘留的 `codex exec` 行程。一般 Builder 中斷時 `stage` 為 `build_in_flight`。
 
-然後回到終端機 A 續跑：
+回到終端機 A，檢查改動與新增檔後，選 `recover --retry` 重做，或 `recover --verify` 直接驗證現有成果。`advisor_build_in_flight` 也按這個流程處理。以下示範重做。
 
 ```bash
+python3 -I .auto_dev/orchestrator.py recover --retry
 python3 -I .auto_dev/orchestrator.py resume
 ```
 
@@ -223,13 +229,13 @@ python3 -I .auto_dev/orchestrator.py resume
 
 全部完成後，在終端機 B 逐項執行。每項都寫了**預期結果**；不符的請把輸出記下來。
 
-### 第 1 項：每次呼叫都寫出結果檔
+### 第 1 項：成功呼叫的回覆來源
 
 ```bash
 total=$(ls -d "$STATE_DIR"/p*-*/ | wc -l); missing=0; for d in "$STATE_DIR"/p*-*/; do [ -f "$d/result.txt" ] || { echo "MISSING: $d"; missing=$((missing+1)); }; done; echo "calls=$total missing=$missing"
 ```
 
-**預期**：`missing=0`。若有 MISSING，代表該次呼叫走了「只讀 stdout」的備援路徑；請保留該目錄的 `cli.stdout.log` 與 `cli.stderr.log`，確認 stdout 只有模型的回答。
+逐筆檢查 `MISSING`。中斷的呼叫可能沒有結果檔。成功呼叫優先使用 `result.txt`，缺檔時檢查 JSONL 最後一則 `agent_message` 或舊版純文字備援，確保回覆沒有混入其他事件或 stderr。
 
 ### 第 2 項：`cli.log` 是 v1.2.2 格式
 
@@ -239,7 +245,7 @@ grep -L -- '--- STDERR ---' "$STATE_DIR"/p*-*/cli.log; echo "(above: files WITHO
 
 **預期**：說明行上方沒有列出任何檔案。
 
-### 第 3 項：Stop Hook 只作用於 Builder
+### 第 3 項：Stop Hook 只作用於串行 Builder
 
 ```bash
 ls "$STATE_DIR"/hook-receipts/ 2>/dev/null || echo "NO RECEIPTS"
@@ -250,7 +256,7 @@ for f in "$STATE_DIR"/hook-receipts/stop-*.json; do [ -e "$f" ] || continue; id=
 
 ### 第 4 項：Ctrl+C 能乾淨停止
 
-見 3.3。**預期**：沒有殘留的 `codex exec`、`stage` 為 `build`、`resume` 後能完成。
+見 3.3。預期子行程已結束，`build_in_flight` 完成 `recover` 及 `resume` 後可繼續。
 
 ### 第 5 項（可選）：逾時
 
@@ -317,6 +323,12 @@ cd ~/src/sample-todo-autodev && git status --short
 
 **預期**：若 Codex 在輸出開頭印出 sandbox 設定，這些角色都應是 `read-only`（沒印出就略過這部分，記為「無法從輸出確認」）。`git status` 只出現實作檔（`todo_cli.py`）、測試（`tests/phase_01/`、`tests/phase_02/`）與 `TASKS.md`，沒有其他意外檔案。
 
+### 第 11 項：用量與預發版選用功能
+
+逐期保存 `python3 -I .auto_dev/orchestrator.py status` 的 `usage`。對照本機 `cli.stdout.log` 的 `turn.completed`，確認輸入加輸出等於已知總量，快取計入輸入一次。停用上限或用量未知時，`remaining_tokens` 應為 `null`。另在新範例用 `AUTO_DEV_MAX_PHASE_TOKENS=1` 檢查派工前暫停，單次或整批可超額。用量無法判定時，啟用門檻亦應暫停。
+
+如需驗證並行與佇列，按[使用指南 4.4](HARNESS_GUIDE.md#44-並行實作與專案佇列)另建分片互斥的範例。核對首輪分片沒有 Stop Hook、整合後有驗收、修補串行。確認 `watch --once` 只讀取佇列，`run` 只自動重試可重試的唯讀逾時。未實測的項目標為略過。
+
 ---
 
 ## 5. 成品驗收
@@ -324,11 +336,11 @@ cd ~/src/sample-todo-autodev && git status --short
 ```bash
 cd ~/src/sample-todo-autodev
 .auto_dev/verify.sh 2 --checklist; echo "exit=$?"
-rm -f /tmp/demo-todo.json
-python3 todo_cli.py --db /tmp/demo-todo.json add "Buy coffee"
-python3 todo_cli.py --db /tmp/demo-todo.json add "Ship harness"
-python3 todo_cli.py --db /tmp/demo-todo.json done 1
-python3 todo_cli.py --db /tmp/demo-todo.json summary
+DEMO_DB="$(mktemp -d)/demo-todo.json"
+python3 todo_cli.py --db "$DEMO_DB" add "Buy coffee"
+python3 todo_cli.py --db "$DEMO_DB" add "Ship harness"
+python3 todo_cli.py --db "$DEMO_DB" done 1
+python3 todo_cli.py --db "$DEMO_DB" summary
 ```
 
 ```bash
@@ -351,13 +363,13 @@ diff -rq -x __pycache__ ~/tmp/harness-selftest/.auto_dev .auto_dev; diff -rq -x
 
 ## 6. 回報結果
 
-把下表填好貼回給我；有「否」的項目，請附上該項指令的輸出。
+請填寫下表。附上相關輸出前先遮蔽帳號、私人路徑、機密資料和模型提示詞。
 
 | 項目 | 結果（是／否／略過） | 備註 |
 | --- | --- | --- |
-| 1. 離線自檢 52 項全過 | | |
+| 1. 離線自檢全過 | | 實測數量、略過項 |
 | 2. 完整跑完，出現 `All configured phases completed.` | | 中途若有 `Paused:`，貼上訊息 |
-| 第 1 項：每次呼叫都有 `result.txt` | | `missing=` |
+| 第 1 項：成功呼叫可取回正確答覆 | | 結果檔與備援次數 |
 | 第 2 項：`cli.log` 都有 `--- STDERR ---` | | |
 | 第 3 項：Stop Hook 收據都屬於 Builder | | 收據張數 |
 | 第 4 項：Ctrl+C 後無殘留、可續跑 | | |
@@ -367,6 +379,8 @@ diff -rq -x __pycache__ ~/tmp/harness-selftest/.auto_dev .auto_dev; diff -rq -x
 | 第 8 項：終審 JSON 有效，最後 policy 帶 `+advisor-final` | | |
 | 第 9 項：每期呼叫次數 ≤ 14 | | Phase 1／2 的次數 |
 | 第 10 項：唯讀角色無寫入 | | |
+| 第 11 項：用量與門檻 | | 已知總量及未量得的呼叫數 |
+| 選用：並行與佇列 | | 各自列結果 |
 | 5. 成品驗收（`exit=0`、`summary` 正確、閘門無差異） | | |
 
 另外請附上這兩段輸出，方便我判斷問題：
@@ -379,16 +393,16 @@ cd ~/src/sample-todo-autodev && python3 -I .auto_dev/orchestrator.py status
 ls "$STATE_DIR"
 ```
 
-第 1–10 項都符合預期，就代表 v1.3 在實證環境中與真實 Codex CLI 相容，可以把 `dev` 合併進 `master`。
+結果只涵蓋表內實際跑過的功能、版本和平台。發布前另核對未完成項目及合併批准。
 
 ---
 
 ## 附錄 A：執行中更新 harness 後續跑
 
-harness 修正後，不必重建 Sample Project，用新版本覆蓋 harness 檔案後續跑即可，已完成的步驟不會重複付費。
+先停下執行中的工作，核對受信任的更新來源和提交。只更新 harness 檔案，保留現有專案的測試和 `harness.json`。
 
 ```bash
-git -C ~/tmp/harness-selftest pull --ff-only
+git -C ~/tmp/harness-selftest rev-parse HEAD
 ```
 
 ```bash
diff --git a/harness.json b/harness.json
index c5e97bad8bbc88334d6ead01bc3e9eedcd1857a6..7756e183dbd73b293e23d7574a8c4fc3f5d08c86 100644
--- a/harness.json
+++ b/harness.json
@@ -28,19 +28,19 @@
       "effort": "high"
     },
     "advisor_plan": {
-      "model": "gpt-6.2-astra",
+      "model": "gpt-6.3-astra",
       "effort": "high"
     },
     "advisor_triage": {
-      "model": "gpt-6.2-astra",
+      "model": "gpt-6.3-astra",
       "effort": "high"
     },
     "advisor_reviewer": {
-      "model": "gpt-6.2-astra",
+      "model": "gpt-6.3-astra",
       "effort": "medium"
     },
     "advisor_final": {
-      "model": "gpt-6.2-astra",
+      "model": "gpt-6.3-astra",
       "effort": "high"
     }
   },
@@ -49,6 +49,7 @@
     "max_verify_failures": 2,
     "max_advisor_attempts": 5,
     "max_phase_cli_calls": 20,
+    "max_phase_tokens": 0,
     "max_hook_blocks": 3,
     "cli_timeout_seconds": 1800,
     "test_timeout_seconds": 900,
diff --git a/tests/phase_01/test_smoke.py b/tests/phase_01/test_smoke.py
index 1bfe830970eb9986af6ecce6d1ad158d6979165e..4215947bf7f640e35957a307a43527d74b30bf5f 100644
--- a/tests/phase_01/test_smoke.py
+++ b/tests/phase_01/test_smoke.py
@@ -3,4 +3,4 @@ import unittest
 
 class Phase1SmokeTest(unittest.TestCase):
     def test_placeholder(self):
-        self.assertTrue(True)
+        self.fail("Replace this placeholder with a real Phase 1 acceptance test.")
diff --git a/tests/phase_02/test_smoke.py b/tests/phase_02/test_smoke.py
index 38ed82e2f8348495b33bd7d6788d65362709e112..41fc7871d5bc675303fa7119aca84148e84f3862 100644
--- a/tests/phase_02/test_smoke.py
+++ b/tests/phase_02/test_smoke.py
@@ -3,4 +3,4 @@ import unittest
 
 class Phase2SmokeTest(unittest.TestCase):
     def test_placeholder(self):
-        self.assertTrue(True)
+        self.fail("Replace this placeholder with a real Phase 2 acceptance test.")
````
