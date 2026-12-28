# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 04`
- **目标任务**：`T07` + `T08` + `T09` + `T10`（停止与清理 + Adapter 契约 + 保护与异常退出 + 急停时序；阶段 1 全量收尾）
- **当前状态**：`ASSIGNED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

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

- **送审版本**：实际 HEAD、未提交改动及新增文件
- **改动文件清单**：路径与职责
- **核心变更**：按任务对照完成判据
- **实跑验证**：命令、结果与未验证项，返工注明复测证据
- **已知边界 / 遗留风险**：
- **下批注意**：

## 3. Gemini 验收结论

- **结论**：`ACCEPTED` / `REWORK`
- **逐项证据**：基线与送审版本、关键文件、断言、复跑结果及未验证边界
- **退回项**：位置、期望行为与复测方法
