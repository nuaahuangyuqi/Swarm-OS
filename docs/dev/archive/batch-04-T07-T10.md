# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 04`
- **目标任务**：`T07` + `T08` + `T09` + `T10`（停止与清理 + Adapter 契约 + 保护与异常退出 + 急停时序；阶段 1 全量收尾）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：派单时 HEAD 为 `a30447c30bd421a976bc3d7bf16fb04a451f2f99`，工作区含 Batch 03 已验收未提交改动（用户将先自行提交 Batch 03 后再触发本批执行；Codex 开工前须以 `git rev-parse HEAD` 和 `git status --short -uall` 核对并在第 2 节如实记录实际开工基线）。
- **验收等级**：**安全关键**（涵盖停止撤权、单机清理隔离、看门狗保护、异常退出与急停时序）。按 `T07`、`T08`、`T09`、`T10` 分别给出结论，四项全部满足后整批通过。
- **设计依据**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T07 | [M0](../specs/M0-contracts.md) §06，[M1](../specs/M1-ground.md) §4.2，[M2](../specs/M2-agent.md) §5.1，D07，`docs/phase-0-audit.md` T07 | `STOPPING` 与 `STOPPED` 分离、`has_data_gap` 对齐 `LOST`（>5 s）、P1–P6 与 2/5/15 s、单机 `RECONCILING` 隔离、128 条重放边界、多服务按同次握手摘要恢复与重连清旧缓存 |
  | T08 | [M2](../specs/M2-agent.md) §6.1–6.2，D04，`docs/phase-0-audit.md` T08 | `ExecResult`、`device_profile`、`in_safe_hold`、`release_control`；抢占只 `cancel_motion`，结束/撤权/脱离调 `release_control`；模式名与 `in_safe_hold` 解耦 |
  | T09 | [M0](../specs/M0-contracts.md) §6.3，[M2](../specs/M2-agent.md) §3.1–3.5、§5.2，D05，`docs/phase-0-audit.md` T09 | 主任务异常退出先作废令牌并请求保护；`control_state` 唯一权威归仲裁器；`HOLD` 三态（`SENT→ACCEPTED→CONFIRMED`）与拒执/超时转 `DETACHED+CRITICAL`；断联 2 s/断流 500 ms/设备断连 1.5 s/接管/掉锁；`resume` 全前置条件 |
  | T10 | [M1](../specs/M1-ground.md) §05，[M2](../specs/M2-agent.md) §3.2–3.3，[M4](../specs/M4-communication.md) A.3，`docs/phase-0-audit.md` T10 | P0 优先、启动中/运行中/收尾中急停与 `TASK`/`DEVICE` 范围；受理/拒绝/未发/超时未知四态；禁超时盲重发；分别记录判定、撤权、进程退出耗时 |

- **目标与完成判据**：
  1. **`T07` 停止与清理（M0 §06、M1 §4.2、M2 §5.1、D07）**：
     - **区分停止请求、终态与逐机清理**：`RunScheduler.stop()` 进入 `STOPPING` 后立即关闭协同 `Router`、取消未完成启动、下发撤权停止（`reconcile`）并执行地面进程限时回收（`2 s SIGTERM + 1 s SIGKILL`，`LOST` 节点不超过 `3 s`），回收结束再转终态 `STOPPED` 并释放 `5001` 锁；尚未确认清理完毕的端侧设备继续保留 `RECONCILING` 标记（排除于新任务预检，不阻断已完成清理的其他设备）。（注：暂不改 REST `POST /api/runs/{run_id}/stop` 的同步等待/返回结构，留待 T22）。
     - **2/5/15 s 与 `has_data_gap` 锁存对齐**：仅当节点静默超时标 `LOST`（`silent_duration_ms > 5000`）时单向永久锁存 `participant.has_data_gap = run.has_data_gap = True`（2–5 s 短断联恢复不得提前误标 `has_data_gap`）；全机 `LOST >= 15.0 s` 触发 P3 `FAILED`；核对 P1–P6 优先级（含 `evaluate_run_status` 与 `monitor`）。
     - **重连/冷启动与多服务安全恢复**：替换连接或 Agent 重启（`hello`）时清理旧的 `installed_packages` / `service_instances` 缓存，只按本次握手 `installed_packages` 按 `(package_id, version)` 核验摘要（缺失或不一致拒绝恢复）；同机多服务按 `(agent_id, run_id)` 独立恢复且不互相覆盖；迟到 `READY`/`ACTIVATED` 继续补发幂等 `run.stop`；核验 `ended_runs` 128 条重放边界。
     - **顺手补齐 Batch 03 隔离项**：`packages/swarm_comm/client.py` 推端侧 `run.activated` 时捕获 `ConnectionClosed`，避免子进程瞬间崩溃连带打断地空控制连接。
  2. **`T08` Adapter 契约（M2 §6.1–6.2、D04）**：
     - `apps/swarm_agent/adapters/base.py` 新增 `ExecResult(accepted: bool, error_code: int | None = None, message: str = "")`；`DeviceAdapter` 补齐 `in_safe_hold: bool`、`device_profile: DeviceInfo | None`、`release_control() -> None`，将 `execute(action, params, motion_token)` 返回值升级为 `ExecResult`。
     - `SimAdapter` 完整实现上述属性与方法（支持独立控制 `flight_mode` 与 `in_safe_hold` 以验证不同飞控模式名下的保护态确认/未确认/拒执；`release_control()` 清零输出并退出自主控制态；`execute()` 失败返回含真实 `error_code` 和 `message` 的 `ExecResult`）。
     - `MotionArbitrator` 与 `BasicMotion` 同步适配：`execute()` 透传 `ExecResult` 的 `error_code` 与 `message` 到 `Ack`（兼容旧原语返回 `bool`）；**动作抢占仅调用 `adapter.cancel_motion()`（不调用 `release_control()`）**；**任务结束、撤权（`revoked`）、脱离（`detach`）与急停才调用 `adapter.release_control()`**；`hold()` 与 `resume()` 统一改为检查平台无关的 `adapter.in_safe_hold`，严禁硬编码 `flight_mode == "HOLD"`。
  3. **`T09` 保护与异常退出（M0 §6.3、M2 §3.1–3.5 & §5.2、D05）**：
     - **主任务异常退出主动保护**：`AgentDaemon.exited()` 在主任务子进程异常退出（`code != 0` 或非预期退出）时，先递增作废 `motion_token`、若设备在空且受控则主动请求保护（不得先 `schedule.remove()` 把状态清成 `IDLE` 导致 `hold()` 直接早退），再完成撤权/脱离清理；常驻 `service` 崩溃仅清能力缓存与广播 `CAPABILITY_LOST`，绝不干扰主任务。
     - **`control_state` 唯一权威归 `MotionArbitrator`（D05）**：移除 `packages/swarm_comm/client.py` `sync()` 中用 `holding_epoch` 直接覆写 `control_state="HOLDING"` 的越权逻辑（仅在未接入仲裁器的旧 M4 实验模式保持兼容时也严禁覆写 `DETACHED`），接入仲裁器的 `AgentDaemon` 仅将流过期事实交给仲裁器决策。
     - **看门狗全条件与 `HOLD` 三态分离**：明确分离 `SENT → ACCEPTED → CONFIRMED`（轮询 `adapter.in_safe_hold`，超时 1 s 未确认或拒执 → 停止自主输出、调 `release_control()`、置 `DETACHED`、报 `CRITICAL`）；覆盖地空断联 `> 2.0 s`、流式断流 `> 500 ms` / 新鲜度失效、**Agent 在线但设备断连 `> 1.5 s`（须置 `DETACHED` 并调 `release_control()`）**、飞手接管（`rc_override`/`takeover_seen`）、保护态掉锁（`not armed`）；显式 `resume` 严格核验 M2 §3.5 全部前置条件（`HOLDING`、`device_connected`、`not rc_override`、`not takeover_seen`、`armed`、`in_safe_hold`、`not link_lost`、`(run_id, context_epoch)` 匹配）。
  4. **`T10` 急停时序与结果记录（M1 §05、M2 §3.2–3.3、M4 A.3）**：
     - 保留 P0 优先队列、异步等待前后的二次校验（`EmergencyGate` 校验 `link_session_id`、`expected_boot_id`、`context_epoch`、`scope`/`target_run_id`、`emergency_seq`、`ttl_ms`），确认过期连接或旧任务急停绝不影响新任务。
     - 核对急停在 **启动中（`STARTING`）、运行中（`RUNNING`）、收尾中（`STOPPING`）** 与 **`TASK` / `DEVICE`** 两种范围下的行为，验证 **受理（`ACCEPTED`）、拒绝（`REJECTED`）、未发（`NOT_SENT`）、已发未知（`TIMEOUT_UNKNOWN`，严禁自动重试且本机须立即撤权+`release_control()`+置 `DETACHED`+报 `CRITICAL`）** 四种结果。
     - 分别记录急停相关的**失败/急停判定耗时、单机授权撤销耗时、进程退出回收耗时**（写入结构化事件或调度指标，可供测试与观测核验）。
- **涉及范围**：
  - `packages/swarm_common/states.py`（如 P1–P6 需微调）
  - `packages/swarm_comm/{client.py, recovery.py, schedule.py, traffic.py}`
  - `apps/swarm_agent/adapters/{base.py, sim.py}`
  - `apps/swarm_agent/{arbitrator.py, daemon.py}`
  - `apps/swarm_ground/{scheduler.py, link.py}`
  - `algo_packages/builtin_primitives/basic_motion/agent/main.py`（仅最小适配 `ExecResult`）
  - `tests/unit/*`、`tests/integration/{test_agent.py, test_ground.py}`
- **明确不做 / 禁止项**：
  - 不做 `T11`（本机 IPC 接入 `Ledger` 幂等与指纹）、不做 `T12`（方案 B 改 `control.basic` 为非插件直供）、不做 `T13`（`control.status` 异步完成监测）、不做 `T14`（`event.push`）、不做 `T20–T24`（REST 201 异步返回或错误码重写）；
  - 不改 `web_ui`、`docs/m4_experiments/`、`environment.yml`，不新增第三方依赖；
  - 不弱化 `extra="forbid", strict=True`，不改 M4 核心传输机制（D08）。
- **测试场景**：
  - `T07`：`STOPPING` 期间 5001 锁有效、回收完成后切 `STOPPED`；单机慢退出仍挂 `RECONCILING` 但已清设备可启新任务；2–5 s 短断联不锁存 `has_data_gap`，>5 s `LOST` 永久锁存，全机 `LOST >= 15 s` 触发 P3 `FAILED`；128 条 `ended_runs` 重放拦截；重启/换连接清旧缓存、同机多服务按同次握手摘要独立恢复、摘要缺失或篡改拒恢复；端侧子进程推送 `run.activated` 时崩溃不打断地空控制连接。
  - `T08`：`SimAdapter` 返回 `ExecResult` 含拒执原因并透传到 `Ack`；自定义非 `"HOLD"` 模式名但 `in_safe_hold=True` 确认保护、拒执与 `in_safe_hold=False` 超时转 `DETACHED`；动作抢占只调 `cancel_motion()` 不调 `release_control()`，结束/撤权/脱离调 `release_control()`。
  - `T09`：在空主任务子进程崩溃主动保护（非直接 `IDLE`）；`DETACHED` 绝不被通信层 `holding_epoch` 覆写；服务崩溃不影响主任务；地空断联 2 s、流断流 500 ms、设备断连 1.5 s、飞手接管、掉锁、保护拒执与超时转 `DETACHED+CRITICAL`；`resume` 满足/缺任一前置条件的正反例。
  - `T10`：启动中/运行中/收尾中 + `TASK`/`DEVICE` 急停；过期连接/旧任务急停不影响新任务；`ACCEPTED`/`REJECTED`/`NOT_SENT`/`TIMEOUT_UNKNOWN` 四态（超时不重发且本机撤权+`DETACHED`+`CRITICAL`）；判定、撤权、进程退出三项耗时记录断言。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本** HEAD `5fcabe7ec117756f201f61b2dce7f9563c52d0ad`，另有未提交的 Ground 两文件、5 个测试文件及本交接单。本批未新增文件。
- **实际开工基线** `a30447c30bd421a976bc3d7bf16fb04a451f2f99`，当时 Batch 03 已验收改动、归档与派单尚未提交。
- 执行期间 HEAD 变为 5fcabe7，包含 Batch 03 及本批先写入的 Agent、Adapter、BasicMotion、client、部分 scheduler 和集成断言。Codex 未提交或改写历史。

**改动文件清单**
- `apps/swarm_ground/{scheduler,link}.py` 分离停止与回收、核验重连服务、锁存 LOST、处理急停与记录判定耗时。
- `apps/swarm_agent/adapters/{base,sim}.py` 实现 ExecResult、可选设备信息、保护确认和自主控制释放。
- `apps/swarm_agent/{arbitrator,daemon}.py` 透传动作结果，处理撤权、异常退出、看门狗及撤权和回收计时。
- `algo_packages/builtin_primitives/basic_motion/agent/main.py` 保留动作白名单，原样透传执行结果。
- `packages/swarm_comm/client.py` 隔离放行期间的 IPC 断开，旧实验模式仅允许 ACTIVE 显示为 HOLDING。
- `tests/unit/{test_swarm_agent,test_swarm_comm_extensions,test_swarm_ground}.py` 验证阈值、保护反馈、摘要替换与急停二次校验。
- `tests/integration/{test_agent,test_ground}.py` 验证空中进程崩溃、链路隔离、停止锁、急停四态、超时不重试和耗时事件。

**核心变更**
- T07 STOPPING 立即关闭路由和撤权，本地回收结束才置 STOPPED 并释放 5001 锁，未确认设备保留 RECONCILING。仅静默超过 5000 ms 锁存 gap，全机 LOST 满 15 s 失败。
- T07 按同次握手的包名、版本及摘要逐实例恢复，替换连接时剔除缺失或不匹配的服务。复用既有 P1–P6 判定、128 条重放保护和迟到成功补停。
- T08 抢占只取消输出，撤权、脱离与急停释放会话。兼容旧 bool 原语，ExecResult 的错误码与说明透传到 Ack。
- T09 在空主任务异常退出先作废令牌并请求保护，再脱离。依据 in_safe_hold 确认安全态，拒执或超时转 DETACHED 并告警，设备持续断连超过 1.5 s 脱离。
- T10 保留 P0 和执行前复核，按范围处理急停，超时不重试。EMERGENCY_DECISION、EMERGENCY_TRIGGERED、PROCESS_REAPED 分别记录 decision_ms、revoke_ms、process_exit_ms。

**实跑验证**
- `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → 160 passed，42.71 s。
- `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → PASS smoke-1，双机 missed、pending 均为 0。
- `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → PASS faults-1，E19 共 400 请求，40 迟到，0 错配，0 挂起。
- `git diff --check` 通过。

**已知边界 / 遗留风险**
- 验证限本机仿真和回环链路。5/15 s 边界通过注入单调时刻验证，未做真机或长稳测试。各耗时按本机单调时钟分段计算，不作跨机时钟相减。

**下批注意**
- 请 Gemini 结合 5fcabe7 和未提交差异逐项复核 T07–T10，单看工作区 diff 会漏掉已入提交的本批实现。T11 及后续任务未展开。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（安全关键验收；分项结论：`T07` 通过、`T08` 通过、`T09` 通过、`T10` 通过；阶段 1 `T01–T10` 全部达成）
- **逐项证据**：
  - **版本与范围核对**：实际开工基线 `a30447c30bd421a976bc3d7bf16fb04a451f2f99`；执行期间用户提交了 `5fcabe7ec117756f201f61b2dce7f9563c52d0ad`（包含 Batch 03 及本批先写入的 Agent/Adapter/BasicMotion/client 等改动），工作区另含 Ground 与 5 个测试文件的未提交改动。已逐一通读全部受影响文件并结合 `5fcabe7` 与工作区差异核对，未漏查；`web_ui`、`docs/m4_experiments/`、`environment.yml` 零改动，`git diff --check` 通过。
  - **T07 停止与清理（通过）**：核对 `apps/swarm_ground/{scheduler,link}.py`、`packages/swarm_comm/client.py`、`tests/unit/test_swarm_ground.py`、`tests/integration/{test_agent,test_ground}.py`。`RunScheduler.finish(run, "STOPPED")` 先进入 `STOPPING` 并立即关闭协同 `Router`、取消启动、发 `reconcile(run)`，在 `reap()` 回收地面进程完毕后才切 `STOPPED` 并释放 `5001` 锁，远端慢退出设备仍留 `RECONCILING` 不阻断其他已清设备（`test_stopping_holds_lock_until_ground_reaped` 通过）；`evaluate()` 严格在 `silent_duration_ms > 5000` 才锁存 `has_data_gap=True`、全机 `LOST >= 15.0 s` 触发 P3 `FAILED`（`test_monitor_loss_thresholds_and_latched_gap` 覆盖 2.1/4.9/5.0/5.01/6/12/26.99/27 全临界点）；`GroundLink.hello()` 替换 `installed` 缓存并经 `recovery_snapshot` + `recover_services` + `check_services` 按同次握手 `(package_id, version)` 与双哈希逐服务恢复或剔除（`test_handshake_replaces_service_evidence` 覆盖双服务与 4 种篡改）；`client.py` 推 `run.activated` 已捕获 `ConnectionClosed` 避免打断地空控制连接（`test_activation_ipc_close_does_not_disconnect_control` 通过）。
  - **T08 Adapter 契约（通过）**：核对 `apps/swarm_agent/adapters/{base,sim}.py`、`apps/swarm_agent/arbitrator.py`、`algo_packages/builtin_primitives/basic_motion/agent/main.py`、`tests/unit/test_swarm_agent.py`。新增 `ExecResult(accepted, error_code, message)`、`DeviceAdapter.{in_safe_hold, device_profile, release_control}` 与 `SimAdapter` 完整实现；动作抢占 `_interrupt()` 仅调 `cancel_motion()`，撤权/脱离/急停才调 `release_control()`；`MotionArbitrator._start()` 透传 `ExecResult` 原因到 `Ack` 并兼容旧 `bool` 原语；`hold`/`resume` 全面基于 `adapter.in_safe_hold`（自定义 `hold_mode="BRAKE"` 验证通过）。
  - **T09 保护与异常退出（通过）**：核对 `apps/swarm_agent/{daemon,arbitrator}.py`、`packages/swarm_comm/client.py`、`tests/unit/test_swarm_agent.py`、`tests/integration/test_agent.py`。在空主任务异常退出先同步 `begin_hold()` 作废 `motion_token` 并异步 `confirm_hold()` 确认保护态后再 `detach()` 与 `remove()`，绝不先清 `IDLE` 导致保护早退（`test_airborne_process_crash_protects_before_detach` 通过）；常驻服务崩溃不影响主任务；`client.py` 接入仲裁器时不覆写 `control_state`，旧实验模式仅允许 `ACTIVE → HOLDING`，严禁覆写 `DETACHED`；`confirm_hold()` 明确分离 `SENT → ACCEPTED → CONFIRMED`，拒执/超时/接管/掉锁立即 `detach` + `release_control` + `CRITICAL`；`watchdog()` 覆盖地空 2 s、流 500 ms、设备持续断连 1.5 s、飞手接管、掉锁；`resume()` 严格核验 M2 §3.5 全部前置条件（`test_hold_transitions_and_resume_conditions`、`test_protection_failure_releases` 全绿）。
  - **T10 急停时序（通过）**：核对 `apps/swarm_ground/link.py`、`apps/swarm_agent/{arbitrator,daemon}.py`、`apps/swarm_ground/scheduler.py`、`tests/unit/test_swarm_comm_extensions.py`、`tests/integration/test_ground.py`。保留 P0 优先与异步执行前 7 维 `EmergencyGate` 二次复核（`test_emergency_rechecks_before_dispatch` 全绿）；覆盖 `STARTING`/`RUNNING`/`STOPPING` 与 `TASK`/`DEVICE` 急停范围及 `NOT_SENT`/`ACCEPTED`/`REJECTED`/`TIMEOUT_UNKNOWN` 四态，超时不自动重试且本机已撤权 + `release_control` + `DETACHED` + `CRITICAL`；分别经 `EMERGENCY_DECISION (decision_ms)`、`EMERGENCY_TRIGGERED (revoke_ms)`、`PROCESS_REAPED (process_exit_ms)` 记录三项单调耗时（`test_emergency_measurements_and_unknown_not_retried` 全绿）。
  - **独立复跑结果**：
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → `160 passed in 42.30s`（0 xfailed）。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → `PASS smoke-1`（双机 `missed=0, pending=0`）。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → `PASS faults-1`（`E19` 400 请求 `mismatch=0, pending=0`，`E18` 通过）。
  - **未验证边界**：验证限本机仿真与回环链路；5 s / 15 s / 1.5 s 阈值由单调时钟注入验证，尚未经真机或长稳实测。
- **退回项**：无。
