# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 02`
- **目标任务**：`T02` + `T03` + `T04`（身份与遥测 + 消息契约与异常隔离 + 清单与按组件预部署）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：`5a1b10c33a8a2c3cf693a8518672612999dad15d`（补录）。原派单与进度表已有未提交改动。本次文档迁移和协同规则调整独立于 T02–T04，验收时单独区分。
- **验收等级**：公共协议或状态机。按 T02、T03、T04 分别给出结论，T04 依赖 T02。三项全部满足后整批通过。
- **设计依据与测试场景**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T02 | [M0](../specs/M0-contracts.md) §01、§05，[M4](../specs/M4-communication.md) A.1，D02 | 未知值、缺省与显式空值、旧端省略新增键、遥测边界、Run ID |
  | T03 | [M4](../specs/M4-communication.md) A.1–A.5，D02/D05/D08，`tests/fixtures/contracts/target/` | 拒绝后关连、非法帧后心跳与后续合法请求、ID 不一致、契约往返与 smoke |
  | T04 | [M0](../specs/M0-contracts.md) §04，[M1](../specs/M1-ground.md) §2.3、§03，[M2](../specs/M2-agent.md) §2.2，D07 | 缺源码、跨机摘要不一致、三种模式的组件与能力核验 |

- **目标与完成判据**（对应 `docs/phase-0-audit.md` T02–T04 行，以及 `DECISIONS.md` D02/D05/D07）：
  1. **`T02` 身份与遥测（M0 §1、§5 & M4 A.1）**：
     - 开放 `adapter_type: str`（去掉 `AgentState` 的 Literal 限制）；`Hello`、`AgentState`、`AgentConfig` 新增 `device_type: str = "uav"`；`Hello.last_ground_boot_id: str | None = None`。
     - 新增 `DeviceInfo(agent_id, device_type, source_type, adapter_type, max_speed_mps=None, takeoff_alt_range_m=None)` 与 `FlightHealth(flight_phase=None, landed=None, offboard=None, armable=None, failsafe=None, local_position_ok=None, global_position_ok=None, home_position_ok=None)`；未知值必须为 `None`，严禁用 `False` 冒充健康。
     - 统一 `Sample` 与 `TelemetrySnapshot`：`enu_pose: dict[str, float | None] | None`、`battery_percent: float | None = Field(default=None, ge=0, le=100)`、`flight_health: FlightHealth | None = None`。
     - `run_id` 改为 `run-<YYYYMMDD-HHMMSS>-<4位hex>` 生成器并在 `swarm_ground/scheduler.py` 使用。
     - 兼容规则（D02）：严格模式 `extra="forbid", strict=True` 不动；区分必填可空、可选默认与跨版本新增可选字段（面向旧端须提供省略该键的序列化支持，禁止发 `null`）。
  2. **`T03` 消息契约与异常隔离（M4 A.1–A.5）**：
     - 补齐实际用到的线协议载荷校验模型：`sys.ping/pong`、`run.start`（含可选 `participants`/`capabilities`/`device_profiles`）/`run.start_ack`、`run.running`、`run.stop/stop_ack`、`primitive.activate/activate_ack`、`control.status`（含 `updated_at_ms`）、`instance.status`、`instance.progress`（`progress` 非空时严格 `[0.0, 1.0]`）、`run.result/result_ack`、`peer.msg/peer.ack`。
     - 统一细节：`Command.params: dict = Field(default_factory=dict)`；`Stream.z_mode: Literal["REL_HOME", "SWARM_ENU"] = "REL_HOME"`；`channel.py` 心跳 `sender_mono_ms` 统一为 `int`（非浮点）；`running_instances` 单项补 `state_seq`；收发边界校验信封与载荷 `run_id` 一致性（均非空时必须相等）。
     - 握手拒绝（`server.py` + `client.py`）：鉴权失败（`reason="AUTH_FAILED"`）或同 ID 冲突（`reason="DUPLICATE_AGENT_CONFLICT"`）先回 `ground.hello_ack(accepted=False, reason=...)` 再关连，不得直接裸 `ws.close(1008)`。
     - 清理 `client.py` / `server.py` 中 `state_sync` 夹带的非法 `event.report` 实验残留（`pongs`/`stream_seq`），并**同步适配** `tests/comm_lab/experiment/{run.py, pressure.py, faults.py}` 对 `peer_pongs`/`peer_seq` 的统计依赖（确保 `run_m4.py smoke` 通过，不改动 `docs/m4_experiments/`）。
     - 异常隔离（D05）：`client.py` 单条非法控制载荷（`control.discrete`/`control.emergency` 等 `ValidationError`）在单消息边界捕获，能识别信封与 `cmd_id` 时独立回 `REJECTED`（`error_code=1001, message="INVALID_SCHEMA"`），绝不拉崩 `TaskGroup`、不断链、不影响心跳；非法单向帧（`control.stream` 等）独立丢弃并记录，不中断链路。
     - 补充单元测试覆盖 M0/M4 契约往返，并引用校验 `tests/fixtures/contracts/target/` 冻结样例。
  3. **`T04` 清单与按组件预部署（D07）**：
     - `swarm_common/manifest.py`：补 `decision_mode` 与 `components` 组合校验（`centralized` 仅 `ground`、`hybrid` 需 `ground+agent`、`distributed` 仅 `agent`；集中式不要求 Agent 装包）；支持仅对本地存在源码的组件计算哈希（不因缺对端组件源码而 `FileNotFoundError`）。
     - `swarm_ground/registry.py`、`preflight.py`、`scheduler.py`、`swarm_agent/packages.py`：Ground 缺 `agent` 源码时不阻断启动；同步调整 `Package.matches`、`providers`、`valid_service`、`run.start` 摘要传递与 C2 引导；多执行节点以首节点为参考交叉核验 `component_hashes["agent"]`（不一致报 `4003`）；明确集中式 `ground.required_capabilities` 仍用于核验参与设备，混合/分布式按执行组件分别核验。
     - 补充单测与集成测试：覆盖“Ground 无 `agent` 源码启动 + 预检/C2 引导”、多机 `agent` 哈希不一致报 `4003`、集中式设备能力核验与混合/分布式分组件核验。
- **涉及范围**：
  - `packages/swarm_common/{__init__.py, models.py, manifest.py}`
  - `packages/swarm_comm/{channel.py, schedule.py, server.py, client.py}`（及按需最小联动 `route.py`/`delivery.py`）
  - `apps/swarm_ground/{registry.py, preflight.py, scheduler.py, link.py, api.py}`（仅同步新字段/摘要调用点，不做 T20–T24 接口重写）
  - `apps/swarm_agent/{config.py, packages.py, daemon.py, adapters/sim.py}`（仅同步新字段/遥测/握手/非法载荷处理）
  - `tests/unit/*`、`tests/integration/*`、`tests/comm_lab/experiment/{run.py, pressure.py, faults.py}`
- **明确不做 / 禁止项**：
  - 不做 `T05`（`instance.ready`/SDK 上下文注入）与 `T06`（`run.running` 全局启动屏障），不要摘除 `test_baseline_early_release.py` 中的 `xfail`；
  - 不改 `web_ui`、`docs/m4_experiments/`、`environment.yml`，不新增依赖；
  - 不弱化 `extra="forbid", strict=True`，不改 M4 核心传输机制（D08），不把未知 `FlightHealth` 填 `False`。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本** HEAD `5a1b10c33a8a2c3cf693a8518672612999dad15d`，下列实现和测试均未提交，新增 `tests/unit/test_wire_contracts.py`。
- 开工前已有 AGENTS.md、GEMINI.md、HANDOFF.md、STATE.md 改动和未跟踪的 HANDOFF.template.md、docs/specs/*.md。本批仅更新 HANDOFF.md 状态和第 2 节。

**改动文件清单**
- `packages/swarm_common/{__init__,models,manifest}.py` 统一身份、遥测、载荷、标识生成、清单和组件摘要。
- `packages/swarm_comm/{channel,client,server,schedule}.py` 校验收发边界、隔离非法帧、发送拒绝握手、同步实例序号。
- `packages/swarm_comm/{route,delivery}.py` 补齐协同主题，统一可靠回执与发送方解析。
- `apps/swarm_agent/{config,daemon,packages}.py` 传递设备类型和状态序号，仅登记具备端侧源码的包。
- `apps/swarm_ground/{registry,preflight,scheduler,link}.py` 按组件预检、锁定摘要、下发任务并关联握手恢复服务。
- `tests/unit/{test_wire_contracts,test_swarm_comm_extensions,test_swarm_ground}.py` 校验冻结样例、缺省、边界、心跳和三模式能力。
- `tests/integration/{test_agent,test_ground}.py` 验证双通道隔离、拒绝握手、仅清单部署、跨机摘要和 C2。
- `tests/comm_lab/experiment/{run,pressure,faults}.py` 通过进程共享计数读取实收流序号和心跳，核对握手拒绝顺序。

**核心变更**
- T02 允许开放设备与适配器类型，保留健康未知值、必填可空位姿和电量边界，调度使用日期时间和 4 位随机十六进制后缀。
- T03 单帧校验先于控制任务和撤权，非法请求按 cmd_id 回 1001，非法流帧记日志后丢弃，鉴权或冲突拒绝先回 ACK 再关闭。
- T03 补齐 M4 载荷与整数心跳，收发核对 run_id，清除实验事件。旧 SDK 缺 topic 时由出站入口填 default。
- T04 预检核对实际执行组件，集中式按 ground 要求查设备，其余按 agent 要求查设备。首台端侧摘要锁入本次 Run，跨机不一致报 4003。
- T04 C2 按安装摘要筛选提供者，恢复常驻服务时按包名和版本关联同次握手安装清单。

**实跑验证**
- `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → 119 passed, 1 xfailed（T06 既有严格 xfail）。
- `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → PASS smoke-1，双机 missed、pending 均为 0。
- `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → PASS faults-1，E19 共 400 请求，错配和挂起均为 0。
- `git diff --check` 通过。

**已知边界 / 遗留风险**
- Ground 以握手缺 device_type 保守识别旧端，AgentClient 可显式指定 legacy=True。未用历史版本二进制互通。
- 未跑完整压力、batch3、batch4。派单范围外旧实验仍有简化实例、结果、协同回执断言，与严格载荷存在兼容风险。

**下批注意**
- 请 Gemini 分项复核 T02–T04。T05 上下文注入及 T06 全局放行屏障未实施，保留原 xfail。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（分项结论：`T02` 通过、`T03` 通过、`T04` 通过）
- **逐项证据**：
  - **版本与范围核对**：基线提交 `5a1b10c33a8a2c3cf693a8518672612999dad15d`，送审内容为当前未提交工作区（27 个跟踪文件修改 + 新增 `tests/unit/test_wire_contracts.py`；已排除派单前既有 `AGENTS.md`、`GEMINI.md`、`docs/dev/HANDOFF.md`、`docs/dev/STATE.md`、`docs/dev/HANDOFF.template.md` 与 `docs/specs/*.md`）。`web_ui`、`docs/m4_experiments/`、`environment.yml`、`tests/integration/test_baseline_early_release.py` 均未改动，`git diff --check` 通过。
  - **T02 身份与遥测（通过）**：核对 `packages/swarm_common/{__init__,models}.py`、`apps/swarm_agent/{config,daemon}.py`、`apps/swarm_ground/{link,scheduler}.py` 及 `tests/unit/test_wire_contracts.py`。`adapter_type` 开放为 `str`；`Hello`/`AgentState`/`AgentConfig` 补齐 `device_type: str = "uav"`，`Hello.last_ground_boot_id` 默认 `None`；新增 `DeviceInfo` 与 `FlightHealth`（全未知默认 `None`，未用 `False` 冒充健康）；`Sample` 与 `TelemetrySnapshot` 统一为 `enu_pose: dict[str, float | None] | None`、`battery_percent: float | None = Field(default=None, ge=0, le=100)`、`flight_health: FlightHealth | None = None`；`new_run_id()` 生成 `run-<YYYYMMDD-HHMMSS>-<4位hex>` 并在 `scheduler.py` 使用；`Wire` 保持 `extra="forbid", strict=True`，`wire(legacy=True)` 仅省略 `new_fields` 并保留必填可空的显式 `null`。
  - **T03 消息契约与异常隔离（通过）**：核对 `packages/swarm_common/{__init__,models}.py`、`packages/swarm_comm/{channel,client,server,schedule,route,delivery}.py`、`tests/unit/test_wire_contracts.py`、`tests/integration/{test_agent,test_ground}.py` 及 `tests/comm_lab/experiment/{run,pressure,faults}.py`。补齐 M4 A.1–A.5 实际用到的线协议载荷校验模型（含 `RunStart` 三可选快照字段、`RunStartAck`、`RunRunning`、`ControlStatus.updated_at_ms`、`InstanceStatus.state_seq`、`InstanceProgress.progress ∈ [0,1]`、`PeerMessage`/`RoutedPeerMessage`/`PeerAck`、`ControlAck` 等）；统一 `Command.params={}`、`Stream.z_mode="REL_HOME"`、整型 `sender_mono_ms`、`RunningInstance.state_seq` 与收发 `Envelope.check_run_id()` 校验；握手鉴权失败（`AUTH_FAILED`）与冲突（`DUPLICATE_AGENT_CONFLICT`）先发 `ground.hello_ack(accepted=False, reason=...)` 再 `ws.close(1008)`，正常握手省略 `reason`；彻底清除 `event.report` 实验残留并改用进程共享计数，同步校验 16 个 `tests/fixtures/contracts/target/` 冻结样例；单条非法控制帧在 `Channel.receive()` 边界隔离并由 `AgentClient.invalid_payload()` 回 `REJECTED (1001, INVALID_SCHEMA)`，非法流帧在流消费端丢弃记日志（且 `age_bound` 已做 `type(age_ms) is not int` 防护），不断链、不影响心跳、不拉崩 `TaskGroup`。
  - **T04 清单与按组件预部署（通过）**：核对 `packages/swarm_common/manifest.py`、`apps/swarm_ground/{registry,preflight,scheduler,link}.py`、`apps/swarm_agent/packages.py`、`tests/unit/test_swarm_ground.py` 及 `tests/integration/test_ground.py`。`PackageManifest` 校验三决策模式与组件组合；`compute_component_hashes` 仅对本地存在源码的组件计算哈希，`PackageStore` 仅登记本地含 `agent` 源码的包；Ground 缺 `agent` 源码可正常启动并支持 C2 引导，预检以首台执行节点为参考交叉核验多机 `component_hashes["agent"]`（不一致报 `4003`）并将锁定摘要写入 `Run`（独立验证 `make_run` 不与 `pkg.component_hashes` 共享 dict 引用）下发 `run.start`；`GroundLink.recovery_snapshot()` 按 `(package_id, version)` 关联同次握手 `installed_packages` 供常驻服务恢复校验；三模式能力核验明确区分集中式（`ground.required_capabilities`）与混合/分布式（`agent.required_capabilities`）。
  - **独立复跑结果**：
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → `119 passed, 1 xfailed`（28.27s，保留既有 T06 `xfail`）。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → `PASS smoke-1`（双机 `missed=0, pending=0`）。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → `PASS faults-1`（`E19` 400 请求 `mismatch=0, pending=0`，`E18` 鉴权与冲突拒绝验证通过）。
    - 额外核验：`algo_packages/` 全部 5 个内置/mock 包注册通过且 `Run.component_hashes` 隔离无引用污染。
  - **未验证边界**：未以历史旧版二进制实测跨版本互通（仅由单元测试与 `legacy=True` 路径覆盖）；未运行 `comm_lab` 完整压测、`batch3`、`batch4`（旧实验脚本断言可能在后续批次按需同步）。
- **退回项**：无。
