# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 05`
- **目标任务**：`T11` + `T12` + `T13` + `T14` + `T15`（节点 2 · 单机动作闭环全量：四态交付与统一幂等 + 方案 B 基础动作与原语 + `control.status` 动作回传 + `event.push` 与退出 + SDK `WaitResult`/256 LRU/`sdk.uav`）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：派单时 HEAD 为 `5fcabe7ec117756f201f61b2dce7f9563c52d0ad`，工作区含 Batch 04 已验收未提交改动及归档（用户将先自行提交 Batch 04 后再触发本批执行；Codex 开工前须以 `git rev-parse HEAD` 和 `git status --short -uall` 核对并在第 2 节如实记录实际开工基线）。
- **验收等级**：**安全关键**（涵盖控制交付四态、幂等防重放、原语托管抢占与旧令牌零输出、动作终态回传与断连/脱离安全唤醒）。按 `T11`–`T15` 分项给出结论，五项全部满足后整批通过。
- **设计依据**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T11 | [M0](../specs/M0-contracts.md) §7.2–7.3，[M1](../specs/M1-ground.md) §05，[M4](../specs/M4-communication.md) §04、A.3，D03、D06，`docs/phase-0-audit.md` T11 | 地空 ACK 两态 vs 宿主→SDK 四态 `ControlResult`、统一 `Ledger` 按 `(run_id, cmd_id)` 隔离与业务指纹、按 `(run_id, sender, target)` 独立 `cmd_seq`、禁盲重试与 IPC 断连抛 `ConnectionError` |
  | T12 | [M0](../specs/M0-contracts.md) §03、§7.3，[M2](../specs/M2-agent.md) §3.4、§04、§6.1，[M3](../specs/M3-sdk.md) §06，D04，`docs/phase-0-audit.md` T12 | 方案 B：`DeviceAdapter` 原生直供 `control.basic`（不含 `goto_enu`）；解耦 `basic_motion` 插件避免双提供者冲突；L1 `on_stream` 优先路由；完整 `PrimitiveContext`、`300 ms` 启动限时、后台异常切 `HOLDING`、旧令牌零输出 |
  | T13 | [M0](../specs/M0-contracts.md) §5.5、§7.2，[M3](../specs/M3-sdk.md) §05，[M4](../specs/M4-communication.md) A.3，D03、D04，`docs/phase-0-audit.md` T13 | 基础动作（含 `takeoff`/`land` 结合 `flight_health.flight_phase` 与高度容差）及原语异步完成监测；Agent→端侧 SDK 与 Agent→Ground→地面 SDK 双回传通道；抢占发 `CANCELLED`；终态不可逆、允许先于等待与重复去重 |
  | T14 | [M3](../specs/M3-sdk.md) §03、§4.1、§5.3，[M4](../specs/M4-communication.md) A.5，D08，`docs/phase-0-audit.md` T14 | 本机 IPC 统一 `event.push`（复用 `SystemEvent`）；`CAPABILITY_LOST` 逐客户端捕获 `ConnectionClosed` 且必调 `on_lost`；`PARTICIPANT_STATE_CHANGED` 实时推送且仅唤醒目标机等待者；SDK 有界事件队列、`sdk.sleep()`、`SIGTERM` vs IPC 意外断开区分 |
  | T15 | [M3](../specs/M3-sdk.md) §4.2、§05（含 §5.3 真值表），D03，`docs/phase-0-audit.md` T15 | `sdk.control.{call,wait_done,resume,stream}` 与 `sdk.uav(target=None)` 薄封装；`WaitResult` 6 种 `wait_reason` + `ConnectionError`；并发等待共享不互相取消；256 条 LRU 终态淘汰与迟到 `RUNNING` 防复活 |

- **目标与完成判据**：
  1. **`T11` 四态交付与统一幂等（D03、D06）**：
     - **`Ledger` 统一隔离与业务指纹（`packages/swarm_comm/rpc.py`）**：幂等键改为 `(cmd.run_id, cmd.cmd_id)`（按 `run_id` 隔离，禁止跨 Run 串扰）；业务等价指纹仅覆盖 `(cmd.run_id, cmd.capability, cmd.action, cmd.params)`（排除 `timestamp_ms`、`cmd_seq`、`ttl_ms`、`context_epoch`），同键同指纹幂等复用结果、同键异载荷拒 `1001`。
     - **独立 `cmd_seq` 与本机 IPC 接入 `Ledger`**：`GroundLink.command` 按 `(run.run_id, "ground", name)` 独立管理递增 `cmd_seq`（不再挂在 `NodeSession` 跨任务累加）；`AgentDaemon.control` 本机 IPC 离散控制统一经过与地空控制共享的 `self.client.ledger`（享统一幂等、水位与 TTL 校验），并按 `(msg.run_id, self.config.agent_id, self.config.agent_id)` 独立维护本机 `cmd_seq`（调用方若重复带同一 `cmd_id` 重试不自增冲突）。
     - **四态 `ControlResult` 透传**：地空 `control.ack` 仍保持两态（`ACCEPTED | REJECTED`）；宿主向 SDK 返回 `ControlResult(outcome, cmd_id, error_code=None, reason=None, message="")` 四态（`ACCEPTED / REJECTED / NOT_SENT / TIMEOUT_UNKNOWN`）。修复 `GroundDaemon.control` 对 `TIMEOUT_UNKNOWN` 静默 `return` 和缺 ACK 伪造 `REJECTED 2001` 的缺陷；非法控制载荷独立返 `REJECTED (1001)` 不断链；本机 IPC 断开时 SDK 抛 `ConnectionError`，严禁自动换 ID 重发。
  2. **`T12` 基础动作与原语（方案 B，D04）**：
     - **原生直供 `control.basic`**：`SimAdapter.hardware_capabilities` 直接包含 `"control.basic"`，动作严格限定 `arm / disarm / takeoff / land / hold`（**移除 `goto_enu`**，同步与 `resume` 配合）；`MotionArbitrator` 直接受理 `control.basic` 并调用 `adapter.execute()`，不走普通原语插件查找、不允许经 `primitive.activate` 停用或被普通原语重复提供（`aggregate_effective_capabilities` 拦截重复 `control.basic` 冲突）。
     - **解耦旧 `basic_motion` 插件与同步既有测试**：移除 `AgentDaemon.run()` 默认激活 `pkg.builtin.basic_motion` 的旧代码，解耦 `algo_packages/builtin_primitives/basic_motion` 避免双提供者冲突；同步更新依赖 `basic_motion` / `goto_enu` 的既有单测与集成测试（`test_swarm_agent.py`、`test_agent.py`、`test_ground.py`，改为使用合法非 `control.basic` 原语如 `control.l2_waypoint` 或测试原语验证 `primitive.activate` 与原语托管）。
     - **L1 流路由与完整 `PrimitiveContext`**：`MotionArbitrator.stream()` 按 `mode` 对应能力（`velocity` → `control.l1_velocity`、`position` → `control.l1_position`、`l0_raw` → `control.l0_attitude`/`control.l0_rate_thrust`）优先调用已激活原语的 `on_stream(frame, motion_token, ctx)`，无插件时直达 `adapter.send_stream(frame)`；实现 M3 §6.1 完整 `PrimitiveContext`（`is_valid`、`get_telemetry`、`spawn`、`finish`、`call_primitive`、`send_stream`、`execute_basic`）；`start()` 限时 `300 ms`；后台托管任务异常自动切 `HOLDING` 报 `PRIMITIVE_FAILED` 并推 `control.status(FAILED)`，被抢占/撤权自动取消并推 `CANCELLED`，旧令牌零输出。
  3. **`T13` 动作状态回传（`control.status`，D03、D04）**：
     - **异步完成监测**：Agent 内部在动作被受理后跟踪其生命周期：`arm/disarm/hold` 快速确认后推 `SUCCEEDED / FAILED`；`takeoff/land` 后台结合遥测（优先 `flight_health.flight_phase` 若可用 + 高度/落地容差；`SimAdapter` 可支持非瞬时或可配置耗时以验证“受理≠完成”）监测到达或失败后推终态；长时原语由 `ctx.finish()` 或托管协程退出补推终态；动作被抢占/撤权/急停中断时向原请求方推 `CANCELLED`。
     - **双回传通道与终态不变式**：打通 ① Agent → 本机端侧 SDK（`LocalHost` 推 `control.status`）与 ② Agent → Ground（地空控制通道 `control.status`）→ `GroundLink.receive` 转发给地面 SDK（按 `run_id`、`sender`、`cmd_id` 关联）；保证终态不可逆（进入 `SUCCEEDED/FAILED/CANCELLED` 后忽略重复或迟到 `RUNNING`）且允许终态早于 `wait_done()` 到达。
  4. **`T14` 事件与退出（`event.push` + 断连隔离 + 唤醒机制，D08）**：
     - **统一 `event.push`（复用 `SystemEvent`）**：替换 `LocalHost` 原简化 `event.report`，改为发送完整 `SystemEvent` 结构的 `event.push`；`LocalHost.handle` `finally` 广播 `CAPABILITY_LOST` 时对每个客户端单独捕获 `ConnectionClosed`，保证所有其余在线客户端与 `on_lost` 回调均执行。
     - **`PARTICIPANT_STATE_CHANGED` 推送**：Ground 在 `RunScheduler.observe()` / `evaluate()`（参与设备状态变为 `LOST`/`DETACHED`/`HOLDING`/`ACTIVE`）时向地面子进程推送 `event.push(code="PARTICIPANT_STATE_CHANGED", detail={"agent_id": ..., "status": ..., "reason": ...})`；Agent 在本机控制态进入 `DETACHED`（或 `HOLDING`/`ACTIVE` 变更）时向端侧子进程推送 `event.push`。
     - **SDK 事件与优雅退出**：`SwarmSDK` 新增独立有界事件队列 `sdk.events`（收 `event.push`）与 `await sdk.sleep(seconds) -> bool`（到期 `True`，被停唤醒 `False`）；支持 `SIGTERM` / `stop_event` 主动停止立即唤醒全部阻塞等待，并严格区分**主动停止（返回 `SDK_STOPPING` / `sleep -> False`）**与**本机 IPC 意外断开（抛 `ConnectionError`）**；双机场景仅唤醒目标机对应的等待者。
  5. **`T15` SDK 动作等待与 `sdk.uav` 薄封装（`WaitResult` + 256 LRU，D03）**：
     - **控制与设备封装**：在 `packages/swarm_sdk/` 提供 `ControlResult`、`WaitResult(cmd_id, status, wait_reason, error_code=None, message="")`（含 `succeeded`、`action_finished` 属性）、`sdk.control.{call, wait_done, resume, stream}` 与 `sdk.uav(target=None).{arm, disarm, takeoff, land, hold, resume}`（不含 L2 航点/返航；同步保留或清晰过渡既有 `send_discrete`/`request_resume`/`send_stream` 供未迁移测试兼容）。
     - **`wait_done()` 全真值表与 256 LRU**：在 `control.call()` 获 `ACCEPTED` 时预登记跟踪，完整覆盖 `ACTION_TERMINATED`、`WAIT_TIMEOUT`、`DEVICE_LOST`、`DEVICE_DETACHED`（先有终态则返回 `ACTION_TERMINATED`）、`SDK_STOPPING`、`UNKNOWN_CMD_ID` 及 IPC 意外断开抛 `ConnectionError`；并发等待同一 `cmd_id` 共享终态且单个 `WAIT_TIMEOUT` 不取消其他等待者；按 Run 保留最近 **256 条 LRU 终态缓存**，第 257 条淘汰最旧记录后查询旧 `cmd_id` 返回 `status="UNKNOWN", wait_reason="UNKNOWN_CMD_ID"`；迟到 `RUNNING` 对缓存终态或未跟踪 `cmd_id` 一律忽略、绝不复活。
- **涉及范围**：
  - `packages/swarm_comm/{rpc.py, local.py, client.py}`
  - `packages/swarm_sdk/{__init__.py, ctx.py, ...}`（按需新增精简模块如 `control.py` 保持低耦合可读）
  - `apps/swarm_agent/{adapters/sim.py, arbitrator.py, daemon.py, packages.py}`
  - `apps/swarm_ground/{daemon.py, link.py, scheduler.py}`
  - `algo_packages/builtin_primitives/*`（解耦 `basic_motion` 对 `control.basic` 的插件提供，按需提供合法测试/L2 原语）
  - `tests/unit/*`、`tests/integration/*`
- **明确不做 / 禁止项**：
  - 不做 `T16–T19`（`sdk.comm` 可靠广播/四态、`sdk.capability` `latest/wait`、`SWARM_ENU` 拒执 `1003`、`get_telemetry_all`、`business_success=None` 默认值修改留待下批）、不做 `T20–T24`（REST API 重写与 `/ws/ui`）、不做 `T25–T26`（6 套标准模板）；
  - 不改 `web_ui`、`docs/m4_experiments/`、`environment.yml`，不新增第三方依赖；
  - 不弱化 `extra="forbid", strict=True`，不改 M4 核心传输机制（D08）。
- **测试场景**：
  - `T11`：跨 Run 同 `cmd_id` 不串扰；同 Run 同 `cmd_id` 不同 `timestamp_ms`/`cmd_seq` 幂等复用、异 `params` 拒 `1001`；按 `(run_id, sender, target)` 独立 `cmd_seq`；本机 IPC 经 `Ledger` 校验幂等与 TTL；写前断线 `NOT_SENT`、发送后超时 `TIMEOUT_UNKNOWN`（禁换 ID 重试）、明确 `REJECTED`、`ACCEPTED` 四态从 Ground/Agent 宿主完整透传至 SDK；IPC 断开抛 `ConnectionError`。
  - `T12`：`control.basic` 原生直供且不可停用、`goto_enu` 不在 `control.basic`、尝试以普通原语重复提供 `control.basic` 被拒；L1 `on_stream` 优先于直通 Adapter；`PrimitiveContext` 的 `is_valid`/`get_telemetry`/`spawn`/`finish`/`call_primitive`/`send_stream`/`execute_basic`、300 ms 启动超时、后台异常切 `HOLDING` + `PRIMITIVE_FAILED` + `control.status(FAILED)`、抢占取消旧令牌零输出。
  - `T13`：基础动作（含延迟完成 `takeoff`/`land` 证明受理≠完成）与原语在端侧 SDK 与地面 SDK 两条通道收到 `control.status`；抢占推送 `CANCELLED`；终态先于 `wait_done()` 到达、重复终态与迟到 `RUNNING` 不覆盖终态。
  - `T14`：`event.push` 完整 `SystemEvent` 校验；单客户端断连时其余在线客户端仍收到 `CAPABILITY_LOST` 且 `on_lost` 被调用；双机场景仅目标机 `LOST`/`DETACHED` 唤醒对应 `wait_done()`；`sdk.sleep()` 与 `SIGTERM`/主动停止返回 `False`/`SDK_STOPPING`，IPC 意外断开抛 `ConnectionError`。
  - `T15`：`sdk.uav()` 六动作与 `sdk.control.{call,wait_done,resume,stream}`；`WaitResult` 全 6 种 `wait_reason` 正反例（含先收终态再 `DETACHED` 返回 `ACTION_TERMINATED`）；并发等待共享结果且单方超时不影响他人；256 条 LRU 第 257 条淘汰返回 `UNKNOWN_CMD_ID` 且迟到 `RUNNING` 不复活。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本**：开工与送审 HEAD 均为 `6d4354df252c9178b85a5890ec936cb7b77e9c1f`。开工工作区干净，以下全部未提交，含 4 个新增、2 个删除。
- **改动文件清单**
  - `packages/swarm_comm/{rpc,local,client}.py` 负责共享幂等、IPC 控制校验与事件、非法载荷回执。
  - `packages/swarm_sdk/__init__.py` 负责 IPC 读写和退出，新增 `packages/swarm_sdk/control.py` 负责交付、等待和 UAV 封装。
  - `apps/swarm_agent/{adapters/sim,arbitrator,daemon,packages}.py` 负责原生动作、托管、授权、状态分发与能力互斥。
  - `apps/swarm_ground/{daemon,link,scheduler}.py` 负责四态透传、分机序号、动作与参与状态转发。
  - 删除 `algo_packages/builtin_primitives/basic_motion/{manifest.yaml,agent/main.py}`，新增 `algo_packages/builtin_primitives/waypoint/{manifest.yaml,agent/main.py}` 作为仿真单航点原语。
  - `tests/unit/test_swarm_{agent,ground,sdk}.py` 覆盖幂等、托管、遥测、终态缓存及退出。
  - `tests/integration/test_{agent,ground}.py` 迁移原语断言，新增 `tests/integration/test_action_loop.py` 验证双通道与本机 TTL。
  - `tests/comm_lab/experiment/worker.py` 同步模拟 IPC 接收方的 event.push 消息名，未改 M4 传输机制。
  - `docs/dev/HANDOFF.md` 仅更新状态和本节。
- **核心变更**
  - T11 地空 ACK 保留两态，IPC 透传四态。按 Run 和命令 ID 去重，固化业务参数，序号按 Run、来源和目标隔离，超时不重发。
  - T12 Adapter 直供五个基础动作，仲裁器处理 resume。流优先路由插件，托管任务共用根令牌，启动限时 300 ms，异常触发保护。
  - T13 结合遥测阶段与高度确认起降，按调用来源回传终态，抢占和撤权取消旧动作。
  - T14 逐客户端隔离能力丢失事件，参与状态按设备唤醒，区分 SIGTERM、主动停止和 IPC 异常断开。
  - T15 SDK 支持六种等待原因、并发独立超时、256 条终态 LRU 和 sdk.uav，保留旧调用入口。
- **实跑验证**
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → 167 passed in 52.64s。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → PASS smoke-1。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → PASS faults-1。
  - `git diff --check` 通过。
- **已知边界**：本轮仅仿真和回环网络，未验证真机。起降确认采用 0.1 m 容差、60 s 超时，快速动作 1 s。单航点示例依赖仿真位置即时到达。进程内原语依赖协作取消。
- **下批注意**：请 Gemini 重点复核抢占与旧令牌、终态先到和双机失联隔离。T16–T19 未实施。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（安全关键验收；分项结论：`T11`–`T15` 全部通过；节点 2 · 单机动作闭环 5/5 达成）
- **逐项证据**：
  - **版本与范围核对**：开工与送审 HEAD 均为干净基线 `6d4354df252c9178b85a5890ec936cb7b77e9c1f`，所有变更均在工作区（17 个修改、2 个删除、4 个新增）。`web_ui`、`docs/m4_experiments/`、`environment.yml` 零改动，`git diff --check` 通过。
  - **T11 四态交付与统一幂等（通过）**：核对 `packages/swarm_comm/{rpc,local,client}.py`、`apps/swarm_ground/{daemon,link}.py`、`apps/swarm_agent/daemon.py`、`tests/unit/test_swarm_agent.py`、`tests/integration/test_action_loop.py`。`Ledger` 按 `(cmd.run_id, cmd.cmd_id)` 隔离并以固化 JSON 业务指纹 `(run_id, capability, action, params)` 判重（`test_ledger_scope_and_fingerprint` 通过）；`GroundLink.command` 按 `(run_id, "ground", name)` 维护 `cmd_seq`，离线直返 `NOT_SENT`；`AgentDaemon.control` 统一先验授权再走共享 `Ledger` 校验幂等与 TTL 且重复重试不自增序号；`GroundDaemon.control` 与 `LocalHost.control_result` 完整透传四态 `ControlResult`（不再吞掉 `TIMEOUT_UNKNOWN` 或伪造 `REJECTED 2001`），非法控制载荷返 `1001` 不断链，IPC 断连抛 `ConnectionError`。
  - **T12 基础动作与原语（通过）**：核对 `apps/swarm_agent/{adapters/sim,arbitrator,daemon,packages}.py`、`algo_packages/builtin_primitives/waypoint/`、`tests/unit/test_swarm_agent.py`。`SimAdapter` 原生直供 `control.basic`（五动作不含 `goto_enu`），删除旧 `basic_motion` 并禁止启用或停用 `control.basic` 插件；`MotionArbitrator._route` 按模式优先调用 L1 原语 `on_stream` 并防递归、异常触发保护；完整实现 `PrimitiveContext` 七方法，300 ms 启动限时、后台任务异常报 `FAILED` + `HOLDING` + `PRIMITIVE_FAILED`、抢占自动取消旧任务并保证旧令牌零输出（`test_managed_primitive_and_stream` 全绿）。
  - **T13 动作状态回传（通过）**：核对 `apps/swarm_agent/{arbitrator,daemon}.py`、`apps/swarm_ground/link.py`、`tests/unit/test_swarm_agent.py`、`tests/integration/test_action_loop.py`。`_monitor` 结合 `flight_health.flight_phase` 与高度容差（0.1 m）异步确认 `takeoff/land`、`in_safe_hold` 确认 `hold`、`failsafe` 触发即报 `FAILED`；抢占/撤权推送 `CANCELLED`；端侧与地面两条 `control.status` 回传通道均已闭环实测（含 `motion_delay=0.12` 验证受理≠完成与先到终态）。
  - **T14 事件与退出（通过）**：核对 `packages/swarm_comm/local.py`、`apps/swarm_ground/scheduler.py`、`apps/swarm_agent/daemon.py`、`packages/swarm_sdk/__init__.py`、`tests/unit/test_swarm_sdk.py`。本机事件统一为 `event.push`（`SystemEvent`），`CAPABILITY_LOST` 逐客户端捕获 `ConnectionClosed` 且 `finally` 必调 `on_lost`（`test_capability_lost_isolates_closed_client` 通过）；`PARTICIPANT_STATE_CHANGED` 双机精准唤醒目标机等待者；`SwarmSDK` 有界事件队列（256）、`sdk.sleep()` 与 `SIGTERM` 信号处理严格区分主动停止（`SDK_STOPPING`/`False`）与 IPC 意外断开（`ConnectionError`）（`test_stop_and_connection_loss` 全绿）。
  - **T15 SDK 动作等待与 `sdk.uav`（通过）**：核对 `packages/swarm_sdk/control.py`、`tests/unit/test_swarm_sdk.py`、`tests/integration/test_action_loop.py`。`ControlResult`、`WaitResult`（含 `succeeded`/`action_finished`）、`sdk.control.{call,wait_done,resume,stream}`、`sdk.uav(target=None)` 六动作完整落地；`_request` 先占位避免终态早于 ACK 丢失；覆盖全 6 种 `wait_reason`（含先收终态再 `DETACHED` 返回 `ACTION_TERMINATED`）、并发等待独立超时不互取消、256 条 LRU 淘汰第 257 条返 `UNKNOWN_CMD_ID` 及迟到 `RUNNING` 不复活（`test_wait_results_and_lru` 全绿）。
  - **独立复跑结果**：
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → `167 passed in 52.83s`（0 xfailed）。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → `PASS smoke-1`（双机 `missed=0, pending=0`）。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → `PASS faults-1`（`E19` 400 请求 `mismatch=0, pending=0`，`E18` 通过）。
  - **未验证边界**：限本机仿真与回环网络，未联真机验证；进程内原语依赖协作式异步取消边界。
- **退回项**：无。
