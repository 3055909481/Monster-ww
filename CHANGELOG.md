# Changelog

## v1.1.100

- Fixed the offline release workflow race: it now polls the GitHub API by HTTP status code (instead of the unreliable `gh release view` + `$LASTEXITCODE` through a PowerShell pipe), waits up to 90 minutes for the portable Release, and creates the Release itself as a fallback so the offline asset can never be lost to the race. No runtime behavior changed.

## v1.1.99

- Re-triggered the portable release. Earlier workflows were cancelled while investigating a slow build; this tag runs a clean, uninterrupted build. No code change from v1.1.98.

## v1.1.98

- Re-triggered the portable release after a GitHub Actions concurrency lock left earlier release workflows stuck. No code change from v1.1.97; this tag re-runs the build and publish steps.

## v1.1.97

- Fixed the portable release build again: the slim-tree source-stripping check still required a compiled `.pyd` for every `src/**/*.py`, including the excluded developer toolkit `src/anti/stealth`. The check now skips `src/anti`, so the build no longer fails on an uncompiled diagnostic module. No runtime behavior changed.

## v1.1.96

- Fixed the portable release build: the developer-only `src/anti/stealth` toolkit was being Cython-compiled and shipped in the slim tree, pushing it to 104.97 MB past the 100 MB cap. The workflow now excludes `src/anti` from the release tree and `setup.py` no longer compiles the stealth diagnostic modules. No runtime behavior changed.

## v1.1.95

- Reverted the experimental behavioral humanization module (`src/anti/humanize.py`, `src/anti/session.py` and its tests): it consumed `after_sleep` at the shared input layer, which could inject ~0.2s of delay into zero-delay combat inputs and disturb combo timing. Behavioral timing stays on the project's existing opt-in system (`Enable Click Jitter` / `Enable Humanized Timing`, default off).
- Kept and continued the environment/identity layer: read-only process feature audit, userland PEB stealth helpers, and the Nuitka / PyInstaller hardening build script.

## v1.1.94

- Added behavioral humanization: randomized click delays (base interval +/-35% plus a log-normal reaction time and occasional pauses), Gaussian click-coordinate jitter, and randomized key/mouse press durations, installed once at the shared `BaseWWTask.click`/`send_key` entry point.
- Added session pacing: randomized startup offset, inter-account delays, and a forced break after 55 minutes of continuous running; all waits are interruptible by the stop button.
- Added environment/fingerprint tooling: a read-only self-audit of exposed process features, userland PEB stealth (command-line scrubbing, module unlink/rename, thread-name and environment cleanup), and a hardening build script for Nuitka / PyInstaller.
- Added 81 unit tests covering the humanization distributions, idempotent installation, session pacing, and PEB structure/stealth logic without touching the real process or requiring the game.

Release history starts at v3.0.0.

## v1.1.60 (2026-12-06)

- Localized option display labels in `RoutinePlans.describe_params()` and `FlowSteps.describe_params()` (`OPTION_DISPLAY_LABELS` / `format_option_value`: `Tacet Discord Nest` → `残像聚落`, `Nightmare Purification` → `梦魇拔除`, `Shell Credit` / `Resonator EXP` / `Weapon EXP`, `Walk` / `Yolo` / `Run in Circle`, etc.) while keeping stored JSON values backward-compatible, formatted list values cleanly, and replaced `Exit After Task` in the `exit_app` step description.
- Added 15 missing `zh_CN` translations for `CharacterCodeTab` in `i18n/zh_CN/LC_MESSAGES/ok.po` and recompiled `ok.mo`.

## v1.1.59 (2026-12-06)

- Fixed 5s–30s motionless combat stalls during `CombatCheck.target_enemy()` when an enemy health bar is visible on screen but lock-on temporarily misses (out of lock range, knockback, wave spawn, or held heavy attack): after `UNLOCKED_HEALTH_RETARGET_BURST` (`1.2s`), combat resumes while unlocked with a `2.5s` retarget cooldown (`UNLOCKED_HEALTH_RETARGET_COOLDOWN`), while still enforcing the 30s continuous-unlocked budget so false-positive red pixels cannot prevent combat exit; `check_health=False` retargeting also detects newly spawned enemy health bars to resume combat early.
- Reduced `NightmareNestTask.target_enemy_time_out` from `10` to `5` seconds to cut end-of-wave idle waits while preserving post-pickup combat re-entry.

## v1.1.58 (2026-12-06)

- Fixed `GardenTask` looping for 30 minutes after reaching the weekly travel-point cap: `is_garden_done()` now recognizes localized cap-reached text (`已达到上限`, `已達到上限`, `Limit Reached`, etc.) without false-matching `累计达到最高收益`; `is_weekly_garden_completed()` (`is_weekly_garden_progress_done()`) recognizes entry-page `[6000, 游历值]` so already completed/claimed weekly gardens are skipped immediately; added `_try_exit_garden_on_abort()` before raising timeout/stall errors.
- Fixed all 5 printf-style multi-argument `Mon.Logger` calls (`CustomFlowTask.py` and `ui_i18n_patch.py`), preventing `TypeError: Logger.debug() takes 2 positional arguments but 3 were given` during post-failure recovery from aborting remaining `CustomFlowTask` steps; added AST guard tests in `tests/TestMonLoggerUsage.py`.
- Hardened `BaseWWTask.esc_world_confirm()` against interrupted domain-exit clicks: replaced the single 120s wait with a two-stage wait (25s + recovery checks for `exit_challenge_failed_screen()`, lingering confirm / `gray_confirm_exit_button` re-click, and revive popup handling + 60s wait).

## v1.1.57 (2026-12-06)

- Gated Echo Box daily activity top-up (`DailyTask.claim_daily_with_echo_box_topup` and `DailyTask.complete_daily_with_echo_box`) on confirming that the 180-Waveplate daily quest (`180/180`) is already completed while daily activity is still below `100`: avoids burning an Echo Box early when Waveplate spending is still unfinished (e.g. `120/180`) or unreadable.
- Fixed `DailyTask._read_daily_points()` clipping the bottom half of the total activity digits (`80`) at `(0.175, 0.82, 0.285, 0.885)` -> widened to `(0.17, 0.85, 0.285, 0.935)`, and guarded row-1 activity claiming (`_row1_is_proceed`) with both `boss_proceed` template matching and `前往`/`Proceed` OCR while explicitly selecting the Daily Activity sub-tab (`0.17, 0.12`).

## v1.1.56 (2026-12-06)

- Fixed nested task combat never stopping after enemies are defeated when launched from parent tasks such as `CustomFlowTask`, `MultiAccountDailyTask`, `DailyTask`, or `RoutineTask`: `TaskExecutor.sleep()` only invokes `sleep_check()` on the outer `current_task` (whose own `_in_combat` remained `False`), so inner tasks like `NightmareNestTask.combat_once()` stopped receiving periodic out-of-combat checks; added `delegate_sleep_check` (`BaseWWTask`, `BaseCombatTask.combat_once`, `CustomFlowTask._run_with_shared_info`, `MultiAccountDailyTask.run_task_by_class`) to forward both `sleep_check()` and `sleep_check_interval` to the active child task.
- Fixed `BaseChar._record_liberation_failure()` resetting the `8.0s` stuck-loop timer whenever `check_combat()` retargeting took longer than `0.6s`: `_lib_fail_last` is now recorded after `check_combat()` completes with a `2.0s` gap tolerance (`LIBERATION_FAIL_GAP_RESET`), and `AutoCombatTask.run_auto_combat()` now catches `StuckCharTurnException` to abort the stuck turn and switch characters cleanly just like `BaseCombatTask.combat_once()`.
- Added an explicit `time_out=5` bound to `Linnai.py`'s `con_both` wait in `workshop_bundle/codes/Aemeath_Lynae_Mornye_楽山_3.2.0-mon1.zip` (and updated `workshop_bundle/teams.json`) to prevent 10-second default `wait_until` stalls.

## v1.1.55 (2026-12-05)

- Fixed the Qt UI falling back to English by default: bundled valid `.qm` Qt catalogs (`zh_CN`, `zh_TW`, `ja_JP`, `ko_KR`, `es_ES`) under `i18n/qt/`, added `src/ui_i18n_patch.py` to default unconfigured UI language to `zh_CN` and load disk `.qm` catalogs instead of broken `:/i18n` resource offsets, defaulted `config['locale'] = 'zh_CN'`, routed `CharacterCodeTab.tr` through `translate_ui()`, and synced & compiled missing UI translations across all five `ok.po`/`ok.mo` catalogs (covering `Basic Options`, domain auto-latest switches, Routine/Flow configs, and `MultiAccountConfigTab`).
- Fixed `FarmEchoTask.farm_and_claim` exiting with `Boss claim dialog did not open` after transient out-of-combat breaks (e.g. `千傀重楼` phase transitions): `walk_find_echo` now skips phantom `F` presses when combat resumes, and `_open_boss_claim_dialog()` detects active combat before claim and resumes `combat_once()` cleanly instead of waiting 21s and leaving the domain.
- Guarded `BaseChar.click_liberation()` and `BaseCombatTask.combat_once()` against unbounded retry loops in imported custom character scripts (such as legacy `Aemeath` workshop rotations spinning `while not send_lib2: self.click_liberation()`): runs `check_combat()` after `1.5s` of consecutive failures and aborts the stuck turn (`StuckCharTurnException`) to switch characters after `8.0s`.

## v1.1.54 (2026-12-05)

- Hardened Weekly/Boss reward claiming (`FarmEchoTask._open_boss_claim_dialog`) after log review revealed repeated `Boss claim dialog did not open` retries: extended post-combat treasure wait (`8s`), added safe camera re-centering when `treasure_icon` is off-view, separated strict `find_f_with_claim_text` stopping from overlapped-echo `find_f_with_text` fallback, and added a second walk-and-press-F recovery attempt before exiting the domain.
- Improved Tacet Suppression reward-walk recovery (`BaseWWTask.walk_to_treasure`, `TacetTask.clear_tacet_and_reach_reward`): enabled in-combat abort checks (`_abort_walk_in_combat = True`) so false out-of-combat triggers do not stall for 30s before resuming combat, split claim/fallback walk timeouts (`15s` + `15s`), and replaced blank `WaitFailedException` errors (`claim reward failed ()`) with descriptive failure reasons.
- Skipped redundant F2 guidebook reopens in `TacetTask.farm_tacet` when post-claim remaining Waveplates recorded by `use_stamina` are already more than `gap + 1` short of a run, and prevented sub-second dual-`MainDps` ping-pong (`fallback_role_order` in `BaseCombatTask._choose_switch_target`) while support characters are in healer lockout.

## v1.1.53 (2026-12-05)

- Added **Auto (`自动`)** unlocked latest-domain selection and independent **Auto Select Latest (`自动选择最新副本`)** fallback toggles for **Simulation Challenge (`模拟领域`)**, **Forgery Challenge (`凝素领域`)**, **Tacet Suppression (`无音清剿`)**, and **Weekly Challenge (`战歌重奏`)** across standalone tasks, Daily Task (`每日任务`), Routine Plans (`日常一条龙`), and Custom Task Flows (`自定义任务流`): automatically expands collapsed F2 region headers, skips map-locked (`前往`) entries, and selects the newest directly challengeable (`直接挑战`) domain matching your selected material/weapon for multi-account compatibility.
- Fixed **Weekly Challenge (`战歌重奏`)** and **Boss Challenge (`讨伐强敌`)** reward-claiming flow (`FarmEchoTask.farm_and_claim`) to detect and absorb dropped echoes (`_pickup_boss_echo`) before opening the reward claim dialog, even when not in 4C-echo-only mode.
- Fixed a ~33-second post-claim stall before clicking `退出副本` in `FarmEchoTask._confirm_boss_claim_dialog`: on the `挑战成功` settlement screen (where no top-right Waveplate HUD is visible), remaining Waveplates (`剩余XXX`) are now read directly from below the `重新挑战` button instead of triggering three 10-second `wait_ocr` timeouts and false `stamina_error_original.png` captures.

## v1.1.52 (2026-12-05)

- Fixed full concerto-ring detection misreading `0.89`/`0.92`/`0.94` at `1600×900` and `1280×720` (`BaseCombatTask.measure_con_arc`): `CON_MIN_PIXELS_PER_BIN` (=3) was calibrated for `1080p` (`63px` box height) without scaling to smaller capture resolutions (`53px` / `42px`), which kept characters like Mornye in the `Aemeath_Lynae_Mornye` workshop rotation stuck on-field unable to trigger concerto-full switches until team wipe.
- Fixed **Team Workshop (`队伍工坊`)** and its child dialogs (`WorkshopDialog`, `ExportTeamDialog`, `ImportTeamDialog`, `TeamInfoDialog`, `VariantDeleteDialog`, and code detail dialog in `CharacterCodeTab`) getting squished to `440px` wide by `Dialog._fit()`: forwarded `width` through `TranslatedDialog.__init__` and tightened filter toolbar spacing/minimum sizes so the 8-column workshop table and controls display cleanly without overlap.
- Verified all 87 bundled workshop team archives (`CustomCharLoader`) inspect and load without error, and hardened `workshop_bundle/codes/Aemeath_Lynae_Mornye_楽山_3.2.0-mon1.zip` (`Mornye.py`) with `try/finally` `mouse_up()` release, `last_heavy` tracking, `time_out=5` concerto wait bound, and `self.click_echo()` typo cleanup.

## v1.1.51 (2026-12-05)

- Added task-specific configuration sub-forms to **Custom Task Flow (`自定义任务流`) → Run Task (`执行任务`)** (`FlowSteps`, `CustomFlowDialog`, `CustomFlowTask`): switching the selected task dynamically displays its matching settings—mirroring Daily Routine—for `梦魇巢穴` (`模式`, `刷取目标`), `领取活跃度与邮件` (`活跃度不足时使用声骸箱`), `无音清剿` (`无音区`, `刷取次数`), `凝素领域` (`地区`, `武器类型`, `刷取次数`), `模拟领域` (`地区`, `材料`, `刷取次数`), `培养目标自动补齐` (`目标角色`, `体力预算`, domain toggles), `讨伐强敌`, `战歌重奏`, and `刷取声骸` (with nested teleport sub-configs).
- Updated `visible_param_keys`, `describe_params`, and `CustomFlowDialog` live tooltip/Info-tab refresh (`_show_tab`) to support multi-level `sub_configs` and multi-selection lists cleanly.
- Fixed `CustomFlowTask._start_client` reusing a stale closed/crashed window handle (`hwnd=0` / `exists=False` with leftover `exe_full_path`), and fixed `start_game` failures in `CustomFlowTask.run` failing to skip same-server `login` / `switch_account` steps.

## v1.1.50 (2026-12-05)

- Fixed Weekly Challenge (`战歌重奏`) remaining-attempts tracking by OCRing the live `本周剩余可收取次数：X/3` counter directly on the F2 selection screen (and challenge screen), syncing it to `AccountProfileStore` (`source='game'`), short-circuiting immediately when `0/3` is detected, clamping daily farm runs to the actual in-game remaining quota, syncing initial counts from `CultivationTask.read_goals`, and guarding against zero-stamina overcounting in `_confirm_boss_claim_dialog`.
- Fixed daily-capped weekly runs (e.g. `次数=1` when `3/3` remain) and weekly carry-over scheduling (`RoutineTask`, `RoutinePlans`, `AccountProfileStore`): `WeeklyCompletionStore` now marks `weekly_boss` complete only when the weekly `0/3` quota is exhausted, cards no longer force `0/3` when an explicit count exists, and selecting a start weekday (e.g. `周五`) for weekly steps (`weekly_boss`, `weekly_garden`) automatically carries over across subsequent days (Sat/Sun) within the same game week until exhausted.

## v1.1.49 (2026-12-05)

- Fixed a 120-second `ensure_main` stall and 30-second blind treasure walk when Tacet Suppression or domain combat ended on the **Challenge Failed (`挑战失败`)** result screen (`BaseWWTask`, `TacetTask`, `DomainTask`): added dual-check OCR (`挑战失败` + `退出副本`) to exit immediately via the quit button and recover cleanly.
- Fixed Weekly Challenge (`战歌重奏`, e.g. `定序诸理之律 / 天演溯心`) failing in `click_configured_boss_level`: disambiguated `team_close` from map close buttons (`_book_click_result_is_team`), widened level OCR bounds, added closest-available level fallback and pre-selected Solo Challenge bypass, and skipped difficulty steps when already on `team_start_challenge`.
- Synced bundled framework `Mon-script` to `v3.0.19-mon1` (merging upstream `ok-script` through `d78b67e`: `find_one` search region forwarding, Windows staging ACL inheritance fix, Win32 GDI overlay pipeline refactor, unified `drag.py`, rich-text task instructions, `--resize` enforcement, and Windows Child Session support) and advanced `.upstream-anchor` to `be7c3431`.
- Hardened privacy & humanization: masked `account_key` in Kuro sync error toasts (`DailyReportTab`), masked redeem codes in task logs (`mask_redeem_code`), and added randomized keystroke/dialog timing jitter to `DailyTask.redeem_codes`.

## v1.1.48 (2026-12-05)

- Added automated multi-code gift redemption (`DailyTask.redeem_codes` + `src/task/routine/RedeemCodes.py`): navigates ESC Terminal → Settings Gear → Other Settings, scrolls to the Redemption Code row (CN/TW/EN OCR), fills each code via clipboard+paste button (preserving user clipboard and falling back to direct keyboard input), skips or records succeeded/used/expired codes per account (`configs/RedeemCodesHistory.json`), and optionally claims mailbox rewards afterwards.
- Exposed **使用兑换码 (`redeem_code`)** with multi-line code list input (`text_edit`), skip-recorded toggle, and claim-mail toggle in both Daily Routine (`RoutinePlans`/`RoutineTask`) and Custom Task Flow (`FlowSteps`/`CustomFlowTask`, both as a standalone step and under `run_task`), plus Daily Report integration (`daily_report.py`/`DailyReportTab`).

## v1.1.47 (2026-12-05)

- Fixed `TypeError: lambdaN() takes no arguments (1 given)` uncaught exceptions in Cython-compiled Portable/Offline builds when Qt signals (`clicked`, `currentIndexChanged`, `textChanged`, `refresh_requested`) emitted arguments into zero-arg `lambda:` slots across all 6 GUI modules (`DailyReportTab`, `MultiAccountConfigTab`, `CustomFlowDialog`, `RoutinePlanDialog`, `TaskMonitorTab`, `CharacterCodeTab`; 27 signal connections updated to `lambda *_: ...`), and added an AST test guard to prevent regressions.

## v1.1.46 (2026-12-05)

- Refactored the Daily Execution Statistics page (`DailyReportTab`) into a responsive multi-account card dashboard backed by `AccountProfileStore` (`configs/AccountProfiles.json`), showing server/status badges, in-game nickname, Union Level, copyable Feature Code (UID), real-time Waveplates & full-recovery countdown (estimated at 1/6 min up to 240, with optional CN KuroBBS `token` sync including Battle Pass & weekly garden status), daily activity claim status, Weekly Challenge remaining attempts (`X/3`), weekly garden completion, today's dungeon/task records, and an independent detail & 30-day history drawer.
- Added non-intrusive in-game telemetry capture across stamina probes/claims, daily activity checks/claims, weekly boss/garden checks, and first-entry overworld/login ESC snapshots (`capture_profile_if_incomplete` for CN, TW, and EN UIs).
- Added read-only Kuro PC launcher account auto-import (`discover_launcher_accounts` for CN `KR_G152` & Global `KR_G153`, reading only masked account identifiers without storing credentials/oauthCode), masked login matching (`account_key_matches`), and one-click import dialogs in both `MultiAccountConfigTab` and `DailyReportTab`.

## v1.1.45 (2026-12-05)

- Added reward claiming and verified Waveplate consumption accounting (60 per claim, including single-confirm & double-claim dialogs and stamina wait support) for Boss Challenge (`讨伐强敌`) and Weekly Challenge (`战歌重奏`) in daily routines and standalone runs (`FarmEchoTask.farm_and_claim`), and aligned `CultivationTask` claim stamina probing.
- Added a dedicated free **4C Echo Farm (`刷4C声骸`)** step to Daily Routine (`RoutinePlans`/`RoutineTask`) with combined selection across all Boss Challenge & Weekly Challenge bosses and configurable repeat count.
- Exposed **4C Echo Farm (`刷4C声骸`)** inside Custom Task Flow (`自定义任务流`) → **Run Task (`执行任务`)** with dynamic BOSS and repeat count parameters.

## v1.1.44 (2026-12-05)

- Fixed a Cython compilation decorator-order bug in `BaseCombatTask._con_polar_grid` where stacking `@staticmethod` above `@functools.lru_cache` caused Cython to apply `lru_cache` around `staticmethod`, breaking `measure_con_arc` and compiled-module tests (`TypeError` on `self` binding).

## v1.1.43 (2026-12-05)

- Fixed a missing `CharRevivedException` import in `DomainTask.py` that broke Cython native compilation during portable release packaging and would have raised `NameError` when recovering from combat deaths inside domains.

## v1.1.42 (2026-12-05)

- Removed the legacy standalone updater (`MonsterUpdate.exe` and `py7zr` dependency) in favor of PyAppify incremental updates; unified runtime initialization into `src/bootstrap.py` and migrated runtime extensions to `Mon.hooks` (`v3.0.18-mon1`).
- Hardened full-automation startup, server selection, AK accelerator, and login flows: AK now accelerates before launching Global clients and cleans up properly on failures/server switches; strict server-client window matching prevents wrong-server attachment; game update restarts and resource verification repairs are suppressed from triggering Exit-App-on-Game-Exit and automatically resume target account login (before login, during account switching, and in-game); account switching isolates per-account failures in multi-account and custom flows so subsequent accounts still run.
- Hardened auto-combat, death/revive, and runtime self-heal: fixed partial and total party-wipe revive detection ("立即复活" popup, domain vs overworld `in_realm()` tuple truthiness, `DomainTask` re-entry preserving run count, `NightmareNestTask`/`DailyTask` error isolation, `FarmEchoTask` bounded recovery retries, and focus-safe key release under `PynputInteraction`).
- Hardened stamina management and daily/weekly 04:00 resets: fixed zero/missing stamina misreads, F2 opening before stamina wait polling, unlock-run wait planning (waiting when recovery unlocks at least one additional run), `TacetTask`/`DomainTask` wait caps, Monday 04:00 weekly tracking, and `GardenTask` hang protection.

## v1.1.41 (2026-12-04)

- Fixed death being treated as a normal combat exit when the revive popup renders later than the "not in combat" check. `combat_once` now re-probes the revive popup (with a longer, team-presence-confirmed check) on the abnormal-exit path, so characters are revived and the task re-enters instead of walking into reward claim and failing with "please be in the overworld and in a team". Normal combat exits (character still in team) are unaffected.
- Fixed the login step starting account selection while the launcher is still downloading updates or showing a black transition screen, which ended in "account not found in list". When the game state reads as login, the flow now first waits (up to 600s) for a usable login/launcher screen before selecting, so watermarks or black-frame noise are not mistaken for an account list.

## v1.1.40 (2026-12-04)

- Fixed a bug where turning off "Auto Start Game When Task Starts" also blocked the `start_game` step inside custom flows. The switch now only suppresses the framework's pre-task launch; explicit in-task launches (custom flow `start_game` and update-restart recovery) always run. Previously the flow printed `Starting <server> client` but never actually launched the game, leaving OCR waiting for a frame that never appeared.

## v1.1.39 (2026-12-04)

- Replaced the v1.1.38 forced-switch rotation watchdog with non-invasive recovery so the combat rotation is no longer changed by the script: Linnai's concerto timeout is still logged with a screenshot, but the original rotation continues.
- Added runtime self-healing: after an input, a frame that stays completely unchanged for 5 seconds is treated as a stale/frozen capture; the game window is reactivated, capture is rebuilt (with cooldown) and the event is logged with a screenshot. Lost-focus input now releases any held keys/buttons before retrying.
- Added a conservative 20-second no-progress task reset: when combat shows neither a switch nor a liberation animation, the script releases held inputs and soft-resets the combat task instead of injecting a character switch or healer swap.

## v1.1.38 (2026-12-04)

- Fixed rotations that could stall after Linnai's liberation: a delayed or unreadable concerto-ring reading no longer triggers a second liberation attempt. The wait timeout now logs the measured concerto value and saves a diagnostic screenshot before handing off to the next character.
- Added a conservative 15-second rotation watchdog to auto combat. When the same character stays on the field with neither a switch nor a liberation animation, the script forces a switch and saves a screenshot instead of waiting for a manual character change.

## v1.1.37 (2026-12-04)

- Added structured diagnostic logs across custom-flow login/switch, account verification, update-restart recovery and resource-repair recovery. Logs now record the target/current account, stage, decision and exception type, so the next failure can be traced without guessing.
- Diagnostic screenshots now log their saved path. Empty-frame capture logs include the duration and frame-resume event; skipped game pre-launch logs record the task and flow; auto-combat errors log the exception type and traceback without disabling the user's switch.

## v1.1.36 (2026-12-04)

- Fixed custom-flow login/switch-account steps failing since v1.1.33 with `AttributeError: 'CustomFlowTask' object has no attribute '_login_target_account_once'`. CustomFlowTask now delegates that helper to RoutineTask, so account selection actually runs.
- A failed login/switch step now cancels all remaining steps instead of continuing daily tasks under whatever account happens to be logged in. `run_task` also checks the feature-code account against the flow target before executing.

## v1.1.35 (2026-12-04)

- Added a Basic Options switch "Auto Start Game When Task Starts" (Game group, default on) to control whether F9 / Run Task pre-launches Wuthering Waves. With the switch off, every task-run entry skips framework pre-launch; the client must then be started by the custom flow's `start_game` step or manually. This switch takes priority over "Auto Start Game When App Starts"; when off, app-startup auto launch is skipped as well.

## v1.1.34 (2026-12-04)

- Fixed custom flows that put AK steps before `start_game`: F9/task run no longer pre-launches the game through the framework, so AK really starts first and the flow's `start_game` step launches the client. Flows with non-AK steps before `start_game` keep the original framework pre-launch behavior.
- Clarified the distinction between "Auto Start Game When App Starts" (app startup only) and the separate F9/task-run launch path.

## v1.1.33 (2026-12-03)

- Fixed the v1.1.32 build failure: the resource-recovery guard test called `inspect.getsource` on classes loaded from compiled `.pyd` modules, where source is unavailable. It now reads the retained source file and extracts the class definition with AST, so offline and portable builds pass again. No functional change.

## v1.1.32 (2026-12-03)

- Detect the in-game "resource verification failed, restart to repair" dialog: confirm it, wait for the launcher to repair and restart the game (never force-launch or kill it), verify the target account by feature code, then retry the interrupted flow/routine step once.
- Add a foreground-focus guard: restore the game window before clicks/keys when an AK or update window steals focus; log both windows and save a desktop screenshot if recovery fails.
- Add throttled diagnostics for empty/invalid frames, missing OCR frames, capture rebuilds and lost focus; screenshots are written to `screenshots/diagnostics/`.
- Remove two script-side triggers for repeated resource checks: pass `-krqlv` only when the launcher UI state agrees with its download manifest (no guessed `hd` fallback), and close the game window gracefully before switching clients.
- Limit OpenCV/OpenBLAS to a single thread in CI tests to avoid intermittent native access violations.

## v1.1.31 (2026-12-03)

- Fixed the v1.1.30 build failure: after the update-restart retry refactor, launcher login-gate handling moved to `_login_target_account`, while a source-guard test still checked its old location in `_login_step`, failing the offline and portable builds. The guard now follows the new method; no functional change.

## v1.1.30 (2026-12-03)

- Refined the update-restart login fix: if the client restarts into the game world and the feature-code association confirms the current account is the target account, the account switch is skipped entirely. Only when the account cannot be identified, or it is a different account, does the client return to the login screen to reselect.
- Fixed auto combat turning itself off: an unhandled runtime error in a trigger task made the executor disable it, which persists the switch as off. Auto combat now logs the error, resets its combat state and keeps the user's switch setting.

## v1.1.29 (2026-12-03)

- Fixed login when a game update restarts the client mid-login: the stale login view is discarded (detected from the update dialog or a changed login window), then the flow re-runs "select directly from the account box if present, otherwise go through switch-account" before confirming any account. If the restart auto-logs into the world, the client is taken back to the login screen instead of being accepted; repeated restarts are retried with a bounded count and reported explicitly rather than treated as a login failure.

## v1.1.28 (2026-12-03)

- Added the same "Start AK Accelerator" / "Stop AK Accelerator" steps to Custom Task Flows. Place them anywhere around start/login/run-task steps to control acceleration per flow; each step can be limited to Global, CN, or any server. The server chosen by a flow's start-game/login step takes priority, and a running acceleration is never started twice.

## v1.1.27 (2026-12-03)

- Added two optional steps to the daily routine plan: "Start AK Accelerator" and "Stop AK Accelerator". Place them anywhere in the plan to control when Wuthering Waves Global is accelerated (gameid 4642) and when acceleration/timing stops and AK exits. Each step can be limited to Global, CN, or any server; failures are logged only and never interrupt the plan. The existing global auto-acceleration switch remains unchanged; already-active acceleration is not started twice.

## v1.1.26 (2026-12-03)

- Added an optional "Auto Accelerate Global Server with AK" switch (default off): when running a global-server task, the bot auto-starts AK accelerator and one-click accelerates Wuthering Waves Global (gameid 4642) via the `ak://-oneaccel` protocol; on task end it stops acceleration and timing, then exits AK. Failures are logged only and never interrupt the task.

## v1.1.25 (2026-12-02)

- Added an optional "Fallback Domain Region If Not Found" switch (default off): when a Simulation/Forgery dungeon is missing in the selected region (e.g. its map is locked), the bot tries the same material/weapon type in every other region in catalog order, and skips the step only when none of them can be entered.

## v1.1.24 (2026-12-02)

- Fixed scheduled tasks inheriting the previous task's flow/server: schedule extras are reset when a dialog opens and consumed once when XML is generated, so a 21:30 task can no longer silently run the earlier "国服清体力" flow with "国服" server.

## v1.1.23 (2026-12-02)

- Game update restart no longer launches a second client: after confirming “update complete, restarting”, the bot waits for the game window/process to come back and only starts the game manually if no client process remains.

## v1.1.22 (2026-12-02)

- Build fix for v1.1.21: the run-count fix no longer extracts the retry loop into a helper, so the source-level recovery guards keep passing and both release archives build again.

## v1.1.21 (2026-12-02)

- Fixed domain steps running twice the configured count: recovery re-entries (missing F / failed claim / death) now keep the runs already completed, so the final run uses single reward instead of another double.
- Routine plan results are reset per run, so custom flows reusing the same routine no longer accumulate three copies or report 12/12 for five steps.

## v1.1.20 (2026-12-02)

- Daily tasks now fall back to Tacet Suppression when Cultivation Target is unavailable in non-Simplified-Chinese game locales.
- Daily activity above 100 is no longer clamped, so Echo box top-up and reward checks stay correct on over-completed days.
- Monthly card detection now ignores mail-screen false matches.
- Quest dialog skipping and combat cleanup no longer interfere with the revive confirmation prompt; persistent revive popups now trigger proper recovery.
- Open-world echo farming resumes at the boss after revival, without spending extra rounds or aborting when teleport-to-boss is disabled.
- Multi-account login opens the account panel from the title screen once and ignores the build-string star when detecting the account dropdown.
- Bundled framework is pinned to Mon-script 3.0.17-mon1, matching the rebranded fork tag.

## v3.8.2 (2026-11-21)

- Upgraded the bundled framework to Mon-script 3.0.7-mon1 (ok-script 3.0.7) and switched OCR from PP-OCRv5 to PP-OCRv6.
- Restored cloud-game support with Edge/Chrome priority at 1080p, gold-ring target lock detection, and automatic re-login on disconnect.
- Fixed revive teleport getting stuck when the nearest waypoint icon overlaps another icon; now tries candidates by distance.
- Fixed Tacet Suppression misjudging the end of combat when the reward pick is unavailable while enemies remain.
- Added a dedicated "Version Events" group with the 3.8 GalGame and Rahai Blocks automations.

## v3.8.1 (2026-11-14)

- Fixed tasks started from the command line (`-t`/`-e`) not running after the game launches.
- Smoother dropdown menus and task list filtering.

## v3.8.0-beta.1 (2026-11-12)

- Added combat automation for Lily.
- Added Hiyuki's alternate skin recognition.
- Automatically dismiss optional Abyss character introductions when restarting a challenge.
- Show patch notes in the selected interface language, with English fallback.
- Added the standalone PyAppify update manager.

## v3.7.20 (2026-11-11)

- Added portable application archives.
- Limit update repositories to the 30 newest releases.
- Added per-account options in the integrated multi-account interface.
- Fixed issues with combat automation for Zani.
- Fixed issues with starting challenges from the team screen.
- Distribute portable releases without setup installers or code signing.

## v3.7.20-beta.8 (2026-11-11)

- Distribute portable releases without setup installers or code signing.

## v3.7.20-beta.7 (2026-11-11)

- Make China portable archives available through MirrorChyan.

## v3.7.20-beta.6 (2026-11-11)

- Added per-account options in the integrated multi-account interface.
- Fixed issues with combat automation for Zani.
- Fixed issues with starting challenges from the team screen.

## v3.7.20-beta.5 (2026-11-10)

- Limit update repositories to the 30 newest releases.

## v3.7.20-beta.4 (2026-11-10)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.20-beta.3 (2026-11-10)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.20-beta.2 (2026-11-10)

- Added portable application archives.

## v3.7.20-beta.1 (2026-11-06)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.19 (2026-11-05)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.18 (2026-11-04)

- Check for application updates only after the game exits.

## v3.7.17 (2026-11-04)

- Removed the legacy multi-account configuration tab.
- Removed sponsorship links.

## v3.7.16 (2026-11-04)

- Removed download and community links in the interface.
- Updated source installation instructions.

## v3.7.15 (2026-11-04)

- Removed the legacy character-code tab.

## v3.7.14 (2026-11-04)

- Improved character combat automation.
- Improved character recognition.
- Fixed issues with avoiding Heart Key interactions during auto-pickup.
- Updated download links.
- Added the Qt interface with grouped tasks and themed game icons.
- Updated the dialogue-skip icon.

## v3.7.14-beta.7 (2026-11-03)

- Updated the dialogue-skip icon.

## v3.7.14-beta.6 (2026-11-03)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.14-beta.5 (2026-11-03)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.14-beta.4 (2026-11-03)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.14-beta.3 (2026-11-03)

- Added the Qt interface with grouped tasks and themed game icons.

## v3.7.14-beta.2 (2026-11-01)

- Updated download links.

## v3.7.14-beta.1 (2026-11-01)

- Improved character combat automation.
- Improved character recognition.
- Fixed issues with avoiding Heart Key interactions during auto-pickup.

## v3.7.13 (2026-10-30)

- Added automatically challenging the Tacet Elimination finale for a higher score.
- Fixed issues with Abyss combat detection after the start prompt disappears.

## v3.7.13-beta.1 (2026-10-29)

- Fixed issues with Abyss combat detection after the start prompt disappears.

## v3.7.12 (2026-10-28)

- Added Tacet Elimination automation.
- Fixed issues with Suisui's HUD recognition on ultrawide displays.
- Fixed issues with resetting one-time combat tasks before restarting.
- Fixed issues with avoiding Heart Key interactions during auto-pickup.
- Added viewing team descriptions after import.
- Added detecting and exporting the current team.
- Improved combat automation for Roccia.

## v3.7.12-beta.2 (2026-10-28)

- Fixed issues with resetting one-time combat tasks before restarting.
- Fixed issues with avoiding Heart Key interactions during auto-pickup.
- Added viewing team descriptions after import.
- Added detecting and exporting the current team.
- Improved combat automation for Roccia.

## v3.7.12-beta.1 (2026-10-27)

- Added Tacet Elimination automation.
- Fixed issues with Suisui's HUD recognition on ultrawide displays.

## v3.7.11 (2026-10-25)

- Added automatic game asset-quality detection.
- Fixed issues with damage-dealer selection in teams with two healers.
- Added separate task settings for each account.
- Added combat automation for Lingyang, Aalto, Lumi, Yangyang.
- Fixed issues with tinted skip icons and ultrawide quest confirmations.

## v3.7.11-beta.3 (2026-10-25)

- Fixed issues with tinted skip icons and ultrawide quest confirmations.

## v3.7.11-beta.2 (2026-10-24)

- Added separate task settings for each account.
- Added combat automation for Lingyang, Aalto, Lumi, Yangyang.

## v3.7.11-beta.1 (2026-10-23)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.10 (2026-10-23)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.9 (2026-10-23)

- Fixed issues with Workshop access errors and obsolete download links.

## v3.7.8 (2026-10-23)

- Updated the custom team Workshop.

## v3.7.7 (2026-10-22)

- Added combat automation for Suoming.

## v3.7.6 (2026-10-21)

- Added HDR and Auto HDR capture methods.
- Improved releasing Buling's enhanced heavy attack according to the divination bar.
- Fixed issues with resetting auto-combat state after disabling or restarting.
- Updated translated character and task labels.
- Improved healer field time and switch priority.
- Added scrolling long team descriptions.

## v3.7.5 (2026-10-08)

- Improved centering the camera before moving to collect Echoes.
- Fixed issues with Aemeath taking the field without an Intro in two-support teams.
- Fixed issues with Mornye's airborne state being mistaken for a knockback.
- Improved combat targeting, cooldown checks, and switching.
- Improved combat automation for Hsin.

## v3.7.4 (2026-10-05)

- Fixed issues with 4-cost boss farming.
- Added combat automation for Rover's Electro form.
- Fixed issues with Echo-per-hour statistics after daily tasks.

## v3.7.3 (2026-10-03)

- Updated batch Echo upgrading.
- Fixed issues with resuming farming after character death.
- Added direct teleportation to special Nightmare bosses.
- Fixed issues with Nightmare settlement farming.

## v3.7.2 (2026-10-03)

- Maintenance release; no additional user-facing changes recorded.

## v3.7.1 (2026-10-01)

- Updated configured game launch arguments.
- Updated Tacet Field farming.
- Added combat automation for Hsin.

## v3.7.0 (2026-10-01)

- Updated compatibility with game version 3.7.
- Fixed issues with multi-account login and switching.
- Fixed issues with combat automation for Ciaccona.
- Added switching between imported and built-in team code.
- Fixed issues with dialogue confirmation button detection.
- Added browsing, searching, and importing Workshop teams.
- Fixed issues with completion status after all accounts finish daily tasks.

## v3.6.9-beta.1 (2026-09-25)

- Fixed issues with dialogue confirmation button detection.
- Added browsing, searching, and importing Workshop teams.
- Fixed issues with completion status after all accounts finish daily tasks.

## v3.6.8 (2026-09-11)

- Added combat automation for JingRan.
- Updated combat automation for Zani, Phoebe, Rover.

## v3.6.7 (2026-09-06)

- Improved combat automation for Lucy, Rebecca, Mornye.
- Fixed issues with opening and navigating the Guidebook.
- Improved avoiding unwanted mouse movement.
- Added combat automation for Lingyang.
- Added character recognition.
- Improved automatic login.

## v3.6.7-beta.2 (2026-09-05)

- Added combat automation for Lingyang.
- Added character recognition.

## v3.6.7-beta.1 (2026-08-29)

- Improved combat automation for Lucy, Rebecca, Mornye.
- Fixed issues with opening and navigating the Guidebook.
- Improved avoiding unwanted mouse movement.

## v3.6.6 (2026-08-27)

- Fixed issues with Workshop team URL handling.

## v3.6.6-beta.1 (2026-08-25)

- Fixed issues with Workshop team URL handling.

## v3.6.5 (2026-08-24)

- Fixed issues with opening and navigating the Guidebook.
- Improved combat automation for Qingxiao, Zani, Phoebe, Rover.

## v3.6.4 (2026-08-21)

- Maintenance release; no additional user-facing changes recorded.

## v3.6.3 (2026-08-21)

- Maintenance release; no additional user-facing changes recorded.

## v3.6.2 (2026-08-20)

- Maintenance release; no additional user-facing changes recorded.

## v3.6.1 (2026-08-20)

- Maintenance release; no additional user-facing changes recorded.

## v3.6.0 (2026-08-20)

- Updated compatibility with game version 3.6.
- Added combat automation for Qingxiao.
- Improved custom team management.
- Added deleting custom teams.
- Fixed issues with unreadable custom team folders.
- Fixed issues with Rover's Aero form initialization.
- Updated batch Echo merging.
- Improved starting challenges from the team screen.

## v3.5.32 (2026-08-18)

- Added the custom team Workshop.
- Added retrying Nightmare settlements when an Echo is not collected.
- Updated download links.
- Improved custom team management.
- Fixed issues with startup failures caused by missing DLLs.

## v3.5.32-beta.2 (2026-08-18)

- Improved custom team management.

## v3.5.32-beta.1 (2026-08-18)

- Added the custom team Workshop.
- Added retrying Nightmare settlements when an Echo is not collected.
- Updated download links.

## v3.5.31 (2026-08-17)

- Updated the launcher.
- Fixed issues with application startup.

## v3.5.30 (2026-08-17)

- Improved the application interface.

## v3.5.29 (2026-08-17)

- Stop checking for updates through the legacy launcher.

## v3.5.28 (2026-08-17)

- Added level-90 weekly boss selection.
- Improved combat automation for Zani, Phoebe, Rover.
- Added Echo upgrading at multiple resolutions.
- Added Echo merging on 21:9 displays.
- Fixed issues with Aemeath getting stuck waiting for a healer Intro.
- Added custom tasks enabled by default.
- Updated download links.
- Updated source installation instructions.
- Improved combat automation for Zani, Phoebe.
- Improved the portable download size.
- Added the website link in the launcher.

## v3.5.28-beta.9 (2026-08-16)

- Added the website link in the launcher.

## v3.5.28-beta.8 (2026-08-16)

- Improved the portable download size.

## v3.5.28-beta.7 (2026-08-16)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.28-beta.6 (2026-08-16)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.28-beta.5 (2026-08-10)

- Improved combat automation for Zani, Phoebe.

## v3.5.28-beta.4 (2026-08-09)

- Added custom tasks enabled by default.
- Updated download links.
- Updated source installation instructions.

## v3.5.28-beta.3 (2026-08-08)

- Fixed issues with Aemeath getting stuck waiting for a healer Intro.

## v3.5.28-beta.2 (2026-08-08)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.28-beta.1 (2026-08-08)

- Added level-90 weekly boss selection.
- Improved combat automation for Zani, Phoebe, Rover.
- Added Echo upgrading at multiple resolutions.
- Added Echo merging on 21:9 displays.

## v3.5.27 (2026-08-06)

- Added Garden automation on ultrawide displays.
- Improved combat automation for Aemeath, Denia, Chisa.
- Improved combat automation for Aemeath, Denia, Suisui.
- Added switching to a healer before combat.

## v3.5.27-beta.5 (2026-08-05)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.27-beta.4 (2026-08-05)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.27-beta.3 (2026-08-05)

- Added Garden automation on ultrawide displays.
- Improved combat automation for Aemeath, Denia, Chisa.
- Improved combat automation for Aemeath, Denia, Suisui.
- Added switching to a healer before combat.

## v3.5.26-beta.1 (2026-08-04)

- Added Garden automation on ultrawide displays.
- Improved combat automation for Aemeath, Denia, Chisa.

## v3.5.25 (2026-08-03)

- Improved combat automation for Suisui.
- Added 21:9 display support.
- Improved 21:9 display support.
- Added login on 21:9 displays.
- Fixed issues with Aemeath heavy-attack loops caused by long character-switch presses.
- Improved combat automation for Yangyang's new form.
- Improved the application interface.

## v3.5.25-beta.11 (2026-08-02)

- Improved combat automation for Yangyang's new form.

## v3.5.25-beta.10 (2026-08-02)

- Fixed issues with Aemeath heavy-attack loops caused by long character-switch presses.

## v3.5.25-beta.9 (2026-08-02)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.25-beta.8 (2026-08-02)

- Added login on 21:9 displays.

## v3.5.25-beta.7 (2026-08-01)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.25-beta.6 (2026-08-01)

- Improved 21:9 display support.

## v3.5.25-beta.5 (2026-07-31)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.25-beta.4 (2026-07-31)

- Improved combat automation for Suisui.
- Added 21:9 display support.

## v3.5.24-beta.3 (2026-07-31)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.24-beta.2 (2026-07-31)

- Added 21:9 display support.

## v3.5.24-beta.1 (2026-07-30)

- Improved combat automation for Suisui.

## v3.5.23 (2026-07-30)

- Improved combat automation for Suisui.
- Improved combat automation for Yangyang's new form.

## v3.5.22 (2026-07-30)

- Fixed issues with Tacet Field farming.

## v3.5.21 (2026-07-30)

- Fixed issues with combat automation for Yangyang's new form.
- Added combat automation for Suisui.
- Improved combat automation for Suisui.
- Improved Nightmare Nest farming.

## v3.5.20 (2026-07-29)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.19 (2026-07-27)

- Fixed issues with popups blocking challenge entry.
- Added reporting invalid daily task settings.
- Fixed issues with the weekly Garden task.
- Removed the old automatic roguelike task.

## v3.5.19-beta.1 (2026-07-26)

- Fixed issues with popups blocking challenge entry.
- Added reporting invalid daily task settings.

## v3.5.18 (2026-07-26)

- Updated the launcher.
- Improved daily task execution.

## v3.5.17 (2026-07-25)

- Maintenance release; no additional user-facing changes recorded.

## v3.5.16 (2026-07-25)

- Added launching the game on the app's first run.

## v3.5.15 (2026-07-25)

- Added 4-cost boss farming after daily tasks.
- Run Nightmare Nests before spending daily stamina.
- Fixed issues with Nightmare Nest farming.

## v3.5.15-beta.2 (2026-07-24)

- Run Nightmare Nests before spending daily stamina.

## v3.5.15-beta.1 (2026-07-24)

- Added 4-cost boss farming after daily tasks.

## v3.5.14 (2026-07-24)

- Added automatically merging over 1,000 discarded Echoes.

## v3.5.13 (2026-07-24)

- Fixed issues with the application icon in the launcher.

## v3.5.12 (2026-07-23)

- Added the application icon in the launcher.

## v3.5.11 (2026-07-23)

- Improved exiting Nightmare instances after the daily Echo target is met.
- Fixed issues with combat automation for Phoebe, Zani.
- Updated character form and variant names.
- Fixed issues with dialogue and quest skipping.
- Fixed issues with daily farming with less than 240 stamina.
- Improved the application interface.
- Fixed issues with character form and variant names.
- Improved the weekly Garden task.

## v3.5.11-beta.3 (2026-07-22)

- Improved exiting Nightmare instances after the daily Echo target is met.
- Fixed issues with combat automation for Phoebe, Zani.
- Updated character form and variant names.
- Fixed issues with dialogue and quest skipping.
- Fixed issues with daily farming with less than 240 stamina.
- Improved the application interface.

## v3.5.10-beta.2 (2026-07-22)

- Fixed issues with dialogue and quest skipping.
- Fixed issues with daily farming with less than 240 stamina.

## v3.5.10-beta.1 (2026-07-20)

- Improved exiting Nightmare instances after the daily Echo target is met.
- Fixed issues with combat automation for Phoebe, Zani.
- Updated character form and variant names.

## v3.5.9 (2026-07-18)

- Improved combat automation for Zani, Phoebe, Shorekeeper.

## v3.5.8 (2026-07-17)

- Improved teleporting directly to a selected 4-cost boss.
- Improved Nightmare Nest farming.

## v3.5.7 (2026-07-14)

- Fixed issues with Nightmare Nest farming.

## v3.5.6 (2026-07-14)

- Updated Nightmare Nest farming.
- Updated Nightmare settlement farming.

## v3.5.5 (2026-07-12)

- Improved starting challenges from the team screen.

## v3.5.4 (2026-07-12)

- Added game 3.5 character skin recognition.

## v3.5.3 (2026-07-12)

- Added signed Windows executables.

## v3.5.2 (2026-07-11)

- Improved opening and navigating the Guidebook.
- Improved starting challenges from the team screen.
- Fixed issues with character recognition.

## v3.5.1 (2026-07-11)

- Updated Nightmare Nest farming.
- Updated translated character and task labels.
- Improved automatic login.

## v3.5.0 (2026-07-10)

- Added combat automation for Yangyang's new form.
- Updated Tacet Field farming.
- Fixed issues with using stored stamina.
- Improved returning from a failed Garden challenge.
- Improved character switching.

## v3.4.18-beta.1 (2026-07-07)

- Improved returning from a failed Garden challenge.
- Improved character switching.

## v3.4.17 (2026-07-01)

- Improved combat automation for Hiyuki, Lucilla, Verina, Lucy, Rebecca.
- Fixed issues with combat automation for Zani, Phoebe.
- Fixed issues with the weekly Garden task.

## v3.4.16 (2026-06-30)

- Improved daily task navigation.
- Improved the weekly Garden task.

## v3.4.15 (2026-06-28)

- Fixed issues with multi-account login and switching.
- Improved combat automation for Hiyuki, Lucilla.

## v3.4.14 (2026-06-26)

- Fixed issues with combat automation for Rebecca.
- Improved combat automation for Verina.

## v3.4.13 (2026-06-25)

- Fixed issues with incorrect combat detection while climbing.
- Improved the weekly Garden task.

## v3.4.12 (2026-06-25)

- Fixed issues with combat automation for Lynae.
- Improved combat automation for Hiyuki, Lucilla.
- Fixed issues with Garden reward selection.

## v3.4.11 (2026-06-24)

- Improved the weekly Garden task.
- Improved opening the map before revival teleportation.
- Improved combat automation for Lynae, Buling.
- Updated translated character and task labels.

## v3.4.10 (2026-06-22)

- Added combat automation for Rebecca.
- Improved combat automation for Lucy, Lucilla.
- Fixed issues with character utility hotkey settings.

## v3.4.10-beta.1 (2026-06-21)

- Added combat automation for Rebecca.
- Improved combat automation for Lucy, Lucilla.

## v3.4.9 (2026-06-21)

- Fixed issues with combat-state detection.
- Updated translated character and task labels.

## v3.4.8 (2026-06-19)

- Improved combat automation for Lucilla.
- Improved character switching.
- Improved combat automation for Lucilla, Hiyuki.
- Added a configurable Guidebook hotkey.
- Fixed issues with Nightmare Nest farming.
- Fixed issues with the weekly Garden task.
- Fixed issues with opening the map before revival teleportation.
- Added combat automation for Lucy.
- Improved character combat automation.
- Fixed issues with character recognition.

## v3.4.8-beta.4 (2026-06-18)

- Fixed issues with the weekly Garden task.
- Fixed issues with opening the map before revival teleportation.

## v3.4.8-beta.3 (2026-06-18)

- Added a configurable Guidebook hotkey.
- Fixed issues with Nightmare Nest farming.

## v3.4.8-beta.2 (2026-06-18)

- Improved character switching.
- Improved combat automation for Lucilla, Hiyuki.

## v3.4.8-beta.1 (2026-06-18)

- Improved combat automation for Lucilla.

## v3.4.7 (2026-06-16)

- Fixed issues with Tacet Field farming.
- Fixed issues with daily task execution.
- Added combat automation for Lucilla.
- Fixed issues with resuming farming after character death.
- Fixed issues with opening and navigating the Guidebook.
- Added the weekly Garden task.
- Updated in-game message skipping.
- Added remembering the selected character-code mode.
- Improved combat automation for Aemeath, Hiyuki.
- Improved combat automation for Phrolova, Shorekeeper.
- Added combat automation for Lucilla.
- Improved combat automation for Verina, Cartethyia, Lynae.
- Added spending remaining stamina after daily tasks.

## v3.4.7-beta.9 (2026-06-16)

- Added spending remaining stamina after daily tasks.

## v3.4.7-beta.8 (2026-06-16)

- Added combat automation for Lucilla.
- Improved combat automation for Verina, Cartethyia, Lynae.

## v3.4.7-beta.7 (2026-06-15)

- Added the weekly Garden task.
- Improved combat automation for Phrolova, Shorekeeper.

## v3.4.7-beta.6 (2026-06-15)

- Updated in-game message skipping.
- Added remembering the selected character-code mode.
- Improved combat automation for Aemeath, Hiyuki.

## v3.4.7-beta.5 (2026-06-14)

- Improved the weekly Garden task.

## v3.4.7-beta.4 (2026-06-14)

- Added the weekly Garden task.

## v3.4.7-beta.3 (2026-06-14)

- Fixed issues with opening and navigating the Guidebook.

## v3.4.7-beta.2 (2026-06-14)

- Added combat automation for Lucilla.
- Fixed issues with resuming farming after character death.

## v3.4.7-beta.1 (2026-06-12)

- Fixed issues with Tacet Field farming.
- Fixed issues with daily task execution.

## v3.4.6 (2026-06-11)

- Automatically close the launcher after the app starts.

## v3.4.5-beta.2 (2026-06-11)

- Automatically close the launcher after the app starts.

## v3.4.5-beta.1 (2026-06-11)

- Automatically close the launcher after the app starts.

## v3.4.4 (2026-06-10)

- Maintenance release; no additional user-facing changes recorded.

## v3.4.3 (2026-06-10)

- Fixed issues with daily task execution.

## v3.4.2 (2026-06-09)

- Fixed issues with daily activity reward collection.

## v3.4.1 (2026-06-09)

- Fixed issues with daily task execution.
- Fixed issues with challenge teleportation.
- Updated opening and navigating the Guidebook.

## v3.4.0 (2026-06-09)

- Updated compatibility with game version 3.4.
- Updated opening and navigating the Guidebook.
- Fixed issues with Global-server login windows.

## v3.3.81-beta.1 (2026-06-06)

- Fixed issues with Global-server login windows.

## v3.3.80 (2026-06-06)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.79 (2026-06-06)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.78 (2026-06-06)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.77 (2026-06-06)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.76 (2026-06-06)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.75 (2026-06-06)

- Fixed issues with Global-server login windows.
- Fixed issues with daily task execution.
- Updated the launcher.
- Improved the custom character-code editor.
- Improved translated character and task labels.
- Fixed issues with teleportation during double-reward events.
- Fixed issues with startup when the PATH environment variable is missing.

## v3.3.75-beta.6 (2026-06-05)

- Fixed issues with startup when the PATH environment variable is missing.

## v3.3.75-beta.5 (2026-06-05)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.75-beta.4 (2026-06-05)

- Improved the custom character-code editor.
- Improved translated character and task labels.
- Fixed issues with teleportation during double-reward events.

## v3.3.75-beta.3 (2026-06-05)

- Updated the launcher.

## v3.3.75-beta.2 (2026-06-05)

- Fixed issues with daily task execution.

## v3.3.75-beta.1 (2026-06-05)

- Fixed issues with Global-server login windows.

## v3.3.74 (2026-06-05)

- Updated signed Windows executables.

## v3.3.73 (2026-06-04)

- Added signed Windows executables.

## v3.3.72 (2026-06-03)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.71 (2026-06-03)

- Added the custom character-code editor.

## v3.3.70 (2026-06-03)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.69 (2026-06-01)

- Improved combat automation for Chisa.
- Improved the application interface.

## v3.3.68 (2026-06-01)

- Fixed issues with the semi-automatic roguelike task.

## v3.3.67 (2026-06-01)

- Fixed issues with automatic login.
- Improved daily task execution.

## v3.3.66 (2026-05-31)

- Fixed issues with monthly pass reward handling.
- Fixed issues with automatic login.

## v3.3.65 (2026-05-30)

- Fixed issues with combat automation for Hiyuki.
- Improved 4-cost boss farming.

## v3.3.64 (2026-05-30)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.63 (2026-05-30)

- Updated the launcher.

## v3.3.62 (2026-05-30)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.61 (2026-05-30)

- Added displaying update notes.

## v3.3.60 (2026-05-30)

- Fixed issues with daily task navigation.
- Improved combat automation for Iuno.
- Fixed issues with exiting after daily tasks.

## v3.3.59 (2026-05-28)

- Improved combat automation for Lynae.

## v3.3.58 (2026-05-28)

- Fixed issues with combat automation for Phrolova.

## v3.3.57 (2026-05-28)

- Fixed issues with character switching.
- Improved combat targeting, cooldown checks, and switching.

## v3.3.56 (2026-05-26)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.55 (2026-05-26)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.54 (2026-05-26)

- Improved combat automation for Phrolova.

## v3.3.53 (2026-05-26)

- Fixed issues with application startup.

## v3.3.52 (2026-05-26)

- Added hiding the game UID in Settings.

## v3.3.51 (2026-05-25)

- Updated NVIDIA graphics settings guidance.
- Fixed issues with Nightmare Nest farming.

## v3.3.50 (2026-05-24)

- Updated NVIDIA graphics settings guidance.
- Improved character combat automation.

## v3.3.49 (2026-05-24)

- Improved character combat automation.
- Fixed issues with Nameless Explorer boss farming.

## v3.3.48 (2026-05-24)

- Added teleporting directly to a selected 4-cost boss.
- Added grouped daily task options.
- Improved challenge teleportation.
- Improved combat automation for Aemeath.
- Improved combat automation for Aemeath, Denia, Chisa.

## v3.3.47-beta.1 (2026-05-23)

- Added teleporting directly to a selected 4-cost boss.
- Added grouped daily task options.
- Improved challenge teleportation.
- Improved combat automation for Aemeath.

## v3.3.46 (2026-05-22)

- Fixed issues with character combat automation.

## v3.3.45 (2026-05-22)

- Improved character combat automation.
- Added resuming farming after character death.

## v3.3.44 (2026-05-22)

- Fixed issues with character combat automation.

## v3.3.43 (2026-05-21)

- Fixed issues with character combat automation.

## v3.3.42 (2026-05-21)

- Updated character switching.

## v3.3.41 (2026-05-21)

- Added combat automation for Denia.

## v3.3.40 (2026-05-21)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.39 (2026-05-21)

- Fixed issues with resuming paused tasks and exporting logs.

## v3.3.38 (2026-05-20)

- Improved multi-account daily tasks.
- Improved batch Echo upgrading.

## v3.3.37 (2026-05-20)

- Added multi-account login and switching.
- Improved UI navigation and graphics-filter guidance.

## v3.3.36 (2026-05-18)

- Improved multi-account daily tasks.

## v3.3.35 (2026-05-18)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.34 (2026-05-18)

- Fixed issues with batch Echo upgrading.

## v3.3.33 (2026-05-17)

- Fixed issues with avoiding unwanted mouse movement.

## v3.3.32 (2026-05-17)

- Fixed issues with multi-account login and switching.

## v3.3.31 (2026-05-17)

- Fixed issues with missing recognition templates.

## v3.3.30 (2026-05-17)

- Improved multi-account daily tasks.

## v3.3.29 (2026-05-17)

- Fixed issues with multi-account daily tasks.
- Updated in-game message skipping.

## v3.3.28 (2026-05-16)

- Fixed issues with multi-account daily tasks.

## v3.3.27 (2026-05-15)

- Improved opening and navigating the Guidebook.

## v3.3.26 (2026-05-14)

- Fixed issues with using stored stamina.
- Updated teleportation during double-reward events.

## v3.3.25 (2026-05-13)

- Fixed issues with resuming farming after character death.
- Improved combat automation for Phoebe, Roccia.

## v3.3.23 (2026-05-09)

- Fixed issues with Nameless Explorer boss farming.

## v3.3.22 (2026-05-09)

- Fixed issues with using stored stamina.

## v3.3.21 (2026-05-08)

- Added pausing after a successful Echo upgrade.
- Added switching to a healer after boss fights.

## v3.3.20 (2026-05-08)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.19 (2026-05-08)

- Improved combat automation for Cartethyia.

## v3.3.18 (2026-05-07)

- Improved multi-account daily tasks.
- Improved combat automation for Mornye, Hiyuki, Sigrika.
- Updated download links.

## v3.3.17 (2026-05-06)

- Fixed issues with Nightmare Nest farming.

## v3.3.16 (2026-05-06)

- Fixed issues with daily task execution.
- Fixed issues with challenge teleportation.

## v3.3.15 (2026-05-06)

- Added Mornye's alternate skin recognition.

## v3.3.14 (2026-05-04)

- Fixed issues with character heavy attacks.

## v3.3.13 (2026-05-04)

- Improved combat automation for Hiyuki.

## v3.3.12 (2026-05-04)

- Added combat automation for Hiyuki.
- Added graphics driver checks for GPU text recognition.

## v3.3.11 (2026-05-03)

- Fixed issues with switching characters after combat for Echo pickup.

## v3.3.10 (2026-05-03)

- Updated Nightmare Nest farming.

## v3.3.9 (2026-05-03)

- Updated batch Echo upgrading.

## v3.3.8 (2026-05-03)

- Fixed issues with text recognition.

## v3.3.7 (2026-05-03)

- Updated dialogue and quest skipping.
- Fixed issues with monthly pass reward handling.

## v3.3.6 (2026-05-02)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.5 (2026-05-02)

- Fixed issues with batch Echo merging.

## v3.3.4 (2026-05-02)

- Fixed issues with multi-account login and switching.

## v3.3.3 (2026-04-30)

- Fixed issues with character heavy attacks.

## v3.3.2 (2026-04-30)

- Maintenance release; no additional user-facing changes recorded.

## v3.3.1 (2026-04-30)

- Updated compatibility with game version 3.3.

## v3.2.12 (2026-04-25)

- Updated download links.

## v3.2.11 (2026-04-23)

- Improved NPU text recognition.

## v3.2.10 (2026-04-21)

- Improved combat automation for Sigrika.

## v3.2.9 (2026-04-21)

- Fixed issues with multi-account login and switching.

## v3.2.8 (2026-04-14)

- Improved in-game message skipping.
- Updated Korean UI translations.

## v3.2.7 (2026-04-12)

- Added NPU driver update guidance.

## v3.2.6 (2026-04-12)

- Maintenance release; no additional user-facing changes recorded.

## v3.2.5 (2026-04-09)

- Added in-game message skipping.

## v3.2.4 (2026-04-08)

- Fixed issues with dialogue and quest skipping.

## v3.2.3 (2026-04-08)

- Improved batch Echo merging.
- Added Traditional Chinese Echo merging.

## v3.2.2 (2026-04-07)

- Fixed issues with trigger-task enable switches.

## v3.2.1 (2026-04-06)

- Maintenance release; no additional user-facing changes recorded.

## v3.2.0 (2026-04-06)

- Improved character recognition.

## v3.1.94 (2026-04-04)

- Removed cloud-gaming support.
- Fixed issues with challenge teleportation.
- Improved combat automation for Aemeath, Lynae, Mornye.

## v3.1.93 (2026-04-01)

- Improved multi-account login and switching.
- Improved combat automation for Luuk Herssen.

## v3.1.92 (2026-03-30)

- Fixed issues with combat automation for Sigrika.

## v3.1.91 (2026-03-30)

- Improved waiting for the game to restart after updates.
- Improved combat automation for Mornye.

## v3.1.90 (2026-03-26)

- Added exiting after daily tasks.
- Added separate task settings for each account.
- Improved automatic login.

## v3.1.89 (2026-03-24)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.88 (2026-03-24)

- Fixed issues with automatic login.
- Added multi-account login and switching.

## v3.1.87 (2026-03-24)

- Fixed issues with combat-state detection.
- Improved Tacet Field reward collection.
- Improved combat targeting, cooldown checks, and switching.

## v3.1.86 (2026-03-23)

- Fixed issues with character combat automation.

## v3.1.85 (2026-03-23)

- Added Bilibili client login.

## v3.1.84 (2026-03-22)

- Added China-server login window interaction.

## v3.1.83 (2026-03-21)

- Fixed issues with Nightmare Nest farming.

## v3.1.82 (2026-03-20)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.81 (2026-03-20)

- Fixed issues with Tacet Field farming.

## v3.1.80 (2026-03-20)

- Added combat automation for Sigrika.

## v3.1.79 (2026-03-20)

- Fixed issues with Tacet Field farming.
- Added scheduled task execution.
- Fixed issues with daily activity reward collection.

## v3.1.78 (2026-03-18)

- Updated download links.

## v3.1.77 (2026-03-18)

- Improved combat automation for Augusta.

## v3.1.76 (2026-03-18)

- Added Nameless Explorer boss farming.
- Improved automatic login.
- Improved challenge teleportation.

## v3.1.75 (2026-03-17)

- Fixed issues with Echo stat recognition and filtering.

## v3.1.74 (2026-03-17)

- Fixed issues with Echo stat recognition and filtering.

## v3.1.73 (2026-03-17)

- Improved batch Echo upgrading.
- Fixed issues with Tacet Field reward collection.
- Fixed issues with monthly pass reward handling.

## v3.1.72 (2026-03-16)

- Fixed issues with switching characters after combat for Echo pickup.
- Improved dialogue and quest skipping.

## v3.1.71 (2026-03-14)

- Fixed issues with Nightmare Nest farming.

## v3.1.70 (2026-03-13)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.69 (2026-03-13)

- Improved combat automation for Aemeath, Lynae.

## v3.1.68 (2026-03-13)

- Improved combat automation for Aemeath, Lynae.

## v3.1.67 (2026-03-13)

- Updated monthly pass reward handling.

## v3.1.66 (2026-03-13)

- Updated monthly pass reward handling.
- Fixed issues with capture errors while the game window changes.

## v3.1.65 (2026-03-11)

- Improved NPU text recognition.
- Fixed issues with batch Echo upgrading.

## v3.1.63 (2026-03-10)

- Improved NPU text recognition.

## v3.1.62 (2026-03-09)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.61 (2026-03-09)

- Added scheduled task execution.
- Updated translated character and task labels.
- Improved combat automation for Verina.

## v3.1.59 (2026-03-09)

- Added scheduled task execution.

## v3.1.58 (2026-03-09)

- Fixed issues with automatic Intel Ultra NPU selection.
- Improved combat automation for Chisa.

## v3.1.57 (2026-03-07)

- Fixed issues with NPU text recognition.
- Added combat automation for Chisa.

## v3.1.56 (2026-03-06)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.55 (2026-03-06)

- Improved automatic Intel Ultra NPU selection.

## v3.1.54 (2026-03-05)

- Added automatic Intel Ultra NPU selection.

## v3.1.53 (2026-03-03)

- Show the Echo upgrading task only when the interface language is Chinese.

## v3.1.52 (2026-03-03)

- Improved opening and navigating the Guidebook.

## v3.1.51 (2026-03-02)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.50 (2026-03-02)

- Fixed issues with combat automation for Augusta.

## v3.1.49 (2026-03-02)

- Improved combat targeting, cooldown checks, and switching.
- Improved combat automation for Aemeath.

## v3.1.48 (2026-03-02)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.47 (2026-03-02)

- Fixed issues with combat targeting, cooldown checks, and switching.
- Fixed issues with Tacet Field farming.

## v3.1.46 (2026-03-01)

- Improved Levitator checks during combat.
- Fixed issues with combat automation for Shorekeeper, Verina.

## v3.1.45 (2026-02-28)

- Improved combat automation for Shorekeeper, Verina.

## v3.1.44 (2026-02-28)

- Added the Echo upgrade reminder to enable synchronized tuning.

## v3.1.43 (2026-02-28)

- Fixed issues with daily task execution.
- Fixed issues with 4-cost boss farming.

## v3.1.42 (2026-02-28)

- Improved daily task execution.
- Improved automatic login.
- Improved combat automation for Rover.

## v3.1.41 (2026-02-27)

- Improved combat automation for Lynae.

## v3.1.40 (2026-02-27)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.39 (2026-02-27)

- Fixed issues with daily tasks getting stuck on the Convene screen.

## v3.1.38 (2026-02-27)

- Fixed issues with normal attacks continuing after combat.

## v3.1.37 (2026-02-27)

- Fixed issues with cloud-gaming support.

## v3.1.36 (2026-02-26)

- Improved Echo stat recognition and filtering.

## v3.1.35 (2026-02-26)

- Improved Echo critical-stat checks.

## v3.1.34 (2026-02-26)

- Fixed issues with remaining in the Echo inventory after an upgrade.

## v3.1.33 (2026-02-26)

- Added changing capture methods in Settings.

## v3.1.32 (2026-02-26)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.31 (2026-02-26)

- Added combat automation for Luuk Herssen.

## v3.1.30 (2026-02-26)

- Added the debug application build.

## v3.1.29 (2026-02-25)

- Improved screen capture.

## v3.1.28 (2026-02-25)

- Fixed issues with normal attacks continuing after combat.

## v3.1.27 (2026-02-25)

- Improved character recognition.

## v3.1.26 (2026-02-25)

- Fixed issues with startup timeouts.

## v3.1.25 (2026-02-24)

- Fixed issues with startup with background mute and no audio device.

## v3.1.24 (2026-02-24)

- Fixed issues with startup timeouts.
- Improved dialogue and quest skipping.

## v3.1.23 (2026-02-24)

- Fixed issues with character recognition.

## v3.1.22 (2026-02-24)

- Improved Echo critical-stat checks.

## v3.1.21 (2026-02-24)

- Improved batch Echo merging.
- Updated Echo stat recognition and filtering.
- Fixed issues with normal attacks continuing after combat.
- Fixed issues with batch Echo upgrading.

## v3.1.20 (2026-02-23)

- Fixed issues with normal attacks continuing after combat.

## v3.1.19 (2026-02-19)

- Updated combat automation for Mornye.
- Fixed issues with daily task execution.

## v3.1.18 (2026-02-18)

- Added HDR capture for cloud gaming.

## v3.1.17 (2026-02-18)

- Fixed issues with cloud-gaming support.
- Improved stamina recognition and spending.

## v3.1.16 (2026-02-18)

- Added batch Echo main-stat changes.

## v3.1.15 (2026-02-18)

- Fixed issues with preserving locked Echoes during upgrades.

## v3.1.14 (2026-02-18)

- Fixed issues with preserving locked Echoes during upgrades.

## v3.1.13 (2026-02-18)

- Fixed issues with 4-cost boss farming.

## v3.1.12 (2026-02-17)

- Fixed issues with batch Echo upgrading.
- Improved daily task navigation.

## v3.1.11 (2026-02-16)

- Maintenance release; no additional user-facing changes recorded.

## v3.1.10 (2026-02-16)

- Improved healer field time and switch priority.
- Improved combat automation for Aemeath.

## v3.1.9 (2026-02-16)

- Improved combat automation for Aemeath.
- Improved healer field time and switch priority.
- Improved 4-cost boss farming.

## v3.1.8 (2026-02-15)

- Fixed issues with batch Echo merging.
- Fixed issues with combat automation for Aemeath.

## v3.1.7 (2026-02-15)

- Fixed issues with batch Echo upgrading.

## v3.1.6 (2026-02-15)

- Improved combat automation for Aemeath.

## v3.1.5 (2026-02-14)

- Improved combat automation for Aemeath.
- Updated combat automation for Mornye.

## v3.1.4 (2026-02-13)

- Improved combat automation for Aemeath.

## v3.1.3 (2026-02-13)

- Improved combat automation for Aemeath.

## v3.1.2 (2026-02-13)

- Improved combat automation for Aemeath, Mornye.

## v3.1.1 (2026-02-12)

- Improved batch Echo upgrading.

## v3.1.0 (2026-02-12)

- Added batch Echo upgrading.

## v3.0.35 (2026-02-12)

- Removed automatic utility-wheel switching.
- Improved avoiding unwanted mouse movement.
- Fixed issues with switching characters after combat for Echo pickup.

## v3.0.34 (2026-02-11)

- Improved combat-state detection.

## v3.0.33 (2026-02-11)

- Improved application startup.
- Improved switching characters after combat for Echo pickup.
- Improved Nightmare Nest farming.

## v3.0.32 (2026-02-11)

- Fixed issues with combat-state detection.

## v3.0.31 (2026-02-11)

- Added the light theme.
- Fixed issues with the launcher window appearing correctly.

## v3.0.30 (2026-02-11)

- Fixed issues with cloud-gaming support.

## v3.0.29 (2026-02-09)

- Improved combat automation for Aemeath.

## v3.0.28 (2026-02-08)

- Improved Nightmare Nest farming.

## v3.0.27 (2026-02-07)

- Updated Tacet Field farming.
- Improved combat automation for Lynae, Mornye.
- Improved Nightmare Nest farming.
- Improved combat-state detection.

## v3.0.26 (2026-02-06)

- Added combat automation for Aemeath.
- Improved combat automation for Chisa.
- Added automatic 16:9 window resizing.

## v3.0.25 (2026-01-30)

- Removed cloud-gaming support on older Windows versions.

## v3.0.24 (2026-01-30)

- Removed automatic 16:9 window resizing.

## v3.0.23 (2026-01-29)

- Maintenance release; no additional user-facing changes recorded.

## v3.0.22 (2026-01-29)

- Improved cloud-gaming support.
- Fixed issues with the launcher window appearing correctly.

## v3.0.21 (2026-01-21)

- Improved waiting for the game to restart after updates.

## v3.0.20 (2026-01-20)

- Fixed issues with stopping tasks during combat.

## v3.0.19 (2026-01-20)

- Improved combat-state detection.
- Improved combat interaction-key handling.
- Improved Nightmare Nest farming.
- Improved combat automation for Sanhua, Zani.
- Improved Resonance Liberation timing.

## v3.0.18 (2026-01-16)

- Improved switching characters after combat for Echo pickup.

## v3.0.17 (2026-01-16)

- Improved combat automation for Mornye.

## v3.0.16 (2026-01-15)

- Added combat automation for Mornye.

## v3.0.15 (2026-01-13)

- Improved switching characters after combat for Echo pickup.

## v3.0.14 (2026-01-11)

- Updated cloud-gaming instructions.

## v3.0.13 (2026-01-10)

- Added Hyvatia boss farming.
- Improved stamina recognition and spending.

## v3.0.12 (2026-01-09)

- Improved combat automation for Lupa.

## v3.0.11 (2026-01-08)

- Improved multi-monitor window handling.
- Improved automatic game restart after game updates.

## v3.0.10 (2026-01-07)

- Added automatic game restart after game updates.

## v3.0.9 (2026-01-07)

- Maintenance release; no additional user-facing changes recorded.

## v3.0.8 (2026-01-01)

- Improved combat interaction-key handling.
- Improved daily task execution.

## v3.0.7 (2025-12-29)

- Improved combat interaction-key handling.
- Added 15 Forgery Challenge runs.

## v3.0.6 (2025-12-29)

- Updated running Nightmare Nests before daily stamina tasks.

## v3.0.5 (2025-12-28)

- Fixed issues with Nightmare Nest farming.

## v3.0.4 (2025-12-28)

- Fixed issues with Nightmare Nest farming.

## v3.0.3 (2025-12-28)

- Fixed issues with Nightmare Nest farming.

## v3.0.2 (2025-12-27)

- Maintenance release; no additional user-facing changes recorded.

## v3.0.1 (2025-12-27)

- Improved Nightmare Nest farming.
- Improved Nightmare settlement farming.

## v3.0.0 (2025-12-27)

- Updated Nightmare Nests and settlements in the daily task group.
- Improved Nightmare Nest farming.
- Improved Nightmare settlement farming.
