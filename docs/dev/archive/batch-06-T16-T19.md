# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 06`
- **目标任务**：`T16` + `T17` + `T18` + `T19`（节点 3 前半：可靠协同 + 服务权限与观测 + 空间与流语义 + 遥测/进度/结果）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：`51668c41a0c28b8823549680c4e0a665c7c46cd8`（工作区干净；派单前无业务改动，仅本次派单更新 `docs/dev/HANDOFF.md` 与 `docs/dev/STATE.md`）。
- **验收等级**：**公共协议或状态机**（涉及 `peer.msg/peer.ack` 可靠交付窗口、`capability.publish/data` 权限与时间戳、`SWARM_ENU`/`z_mode`/`l0_raw` 空间与流语义、`instance.progress`/`telemetry`/`run.result` 收发双方与 SDK 契约）。按 `T16`–`T19` 分项给出结论，四项全部满足后整批通过。
- **设计依据**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T16 | [M3](../specs/M3-sdk.md) §7.1，[M4](../specs/M4-communication.md) §06、A.4，`docs/phase-0-audit.md` T16 | `topic`/`msg_id`/`peer_seq`/`status`/`reason` + `reply_to`、复用 `delivery.py`（核对 `swarm_sdk/pyproject.toml`）、目标入队才 ACK、单连接最多补发 1 次、广播拆单播四态、单队列 100/256 按 `topic` 取不丢他主题 |
  | T17 | [M2](../specs/M2-agent.md) §5.2，[M3](../specs/M3-sdk.md) §7.2，[M4](../specs/M4-communication.md) A.5，`docs/phase-0-audit.md` T17 | 宿主校验发布 `tag` 在清单 `provided_capabilities` 内且禁 `control.*`；`capability.data` 对齐 `tag/value/updated_at_ms`（重订阅不刷时间）；`latest`/`wait`/过期/独立缓存/崩溃清缓存 |
  | T18 | [M0](../specs/M0-contracts.md) §02、§7.3，[M2](../specs/M2-agent.md) §6.1，[M3](../specs/M3-sdk.md) §05，`docs/phase-0-audit.md` T18 | `z_mode`（`REL_HOME`/`SWARM_ENU`）全链路透传、`position` 仅 `ENU`、无可靠 `z_up_m` 拒执 `SWARM_ENU`（`1003` 且无流 ACK）、未支持 L0 不得当速度执行、多机不同起点/垂直偏置/未知高度 |
  | T19 | [M0](../specs/M0-contracts.md) §5.5–5.6，[M3](../specs/M3-sdk.md) §4.1，[M4](../specs/M4-communication.md) A.4–A.5，`docs/phase-0-audit.md` T19 | `get_telemetry_all()` 含在线/新鲜/年龄/可空样本、`report_progress` `[0,1]|None` 按 `(run_id, host)` Latest-Only、`business_success=None` 默认、区分 `QUEUED` 与 `STORED/EXPIRED` 防迟到污染 |

- **目标与完成判据**：
  1. **`T16` 可靠协同（`sdk.comm` + `PeerSender`/`Inbox` 复用）**：
     - **统一线协议与复用**：`packages/swarm_comm/delivery.py` 中 `PeerSender.packet(target, delivery, data, topic="default")` 去掉硬编码 `"mock"`，统一透传 `topic`；`receipt()` 与 `Router.reject()` 保持 M4 A.4 `PeerAck(msg_id, peer_seq, status, reason?)` 并保留 `reply_to`。可在 `packages/swarm_sdk/pyproject.toml` 声明本仓本地依赖 `swarm-comm`（不新增第三方依赖），在 SDK 中直接复用 `Inbox`、`PeerSender`、`receipt`、`RpcResult`，禁止复制滑动窗口/重传实现。
     - **`sdk.comm` 分域 API**：
       - `await sdk.comm.send(target, data, *, topic="default", delivery="BEST_EFFORT")`：`RELIABLE` 走控制通道、单连接最多自动补发 `1` 次、返回 `RpcResult` 四态（明确拒绝不重传，再次超时返 `TIMEOUT_UNKNOWN`）；
       - `await sdk.comm.broadcast(data, *, topic="default", delivery="BEST_EFFORT")`：`RELIABLE` 按 `sdk.ctx.peers` 拆分为多路独立单播并发发送，返回 `dict[str, RpcResult]`（不含自身）；`BEST_EFFORT` 发往 `"broadcast"`；
       - `await sdk.comm.recv(*, topic=None, timeout=None)`：目标 SDK 经 `Inbox(capacity=100, window=256)` 实际入队后才回发 `peer.ack` 并推进窗口（队满拒收 `REJECTED(full)` 不推进窗口，重复包幂等回发确认）；按 `topic` 筛选时在单队列内取出首个匹配消息且**完整保留未匹配主题消息**，超时返回 `None`，响应 `stop_event`，IPC 断开抛 `ConnectionError`。
     - 保持 `sdk.send_peer` 兼容（`mock_hybrid` 与既有测试正常通过）。
  2. **`T17` 服务权限与观测（`sdk.capability` + `LocalHost` 校验）**：
     - **清单权限绑定**：`LocalHost.issue()` 支持绑定服务允许发布的 `provided_capabilities` 白名单（`AgentDaemon`/`ProcessSupervisor` 传入）；`LocalHost.handle` 校验 `capability.publish` 的 `tag` 必须在该服务声明白名单内且严禁 `control.*`，越权发布或非允许目标直接拒绝；`service` 发起任何 `control.*` 保持拒执 `6002`。
     - **`capability.data` 与真实时间戳**：按 M4 A.5 对齐 `{tag, value, updated_at_ms}`（移除多余 `source` 字段）；`updated_at_ms` 仅在服务发布新观测时生成（若发布未自带则由宿主补齐），**后续重订阅或回放不得刷新 `updated_at_ms`**。
     - **`sdk.capability` 分域 API**：
       - `await sdk.capability.publish(tag, value)`、`await sdk.capability.subscribe(tag)`；
       - `sdk.capability.latest(tag, max_age_s=None) -> CapabilityData | None`（`CapabilityData(tag, value, updated_at_ms)`；无数据/已过期/服务崩溃返回 `None`，健康空帧如 `{"detections": []}` 返回对象）；
       - `await sdk.capability.wait(tag, timeout=None) -> CapabilityData | None`（等待更新，超时返回 `None`，响应 `stop_event`，IPC 断开抛 `ConnectionError`）。
     - **独立缓存与清理**：服务 10 Hz 持续更新仅覆盖 Latest-Only 缓存，不积压 `sdk.comm` 队列；收到 `CAPABILITY_LOST` 立即清理对应 `tag` 本地缓存；验证服务崩溃与同机多服务重连隔离。
  3. **`T18` 空间与流语义（`z_mode` + `SWARM_ENU` 拒执 `1003` + L0 能力门控）**：
     - **全链路透传 `z_mode`**：`GroundDaemon.control`、`AgentDaemon.control`、`local_command` 与 `sdk.control.stream` 完整透传 `z_mode: Literal["REL_HOME", "SWARM_ENU"] = "REL_HOME"`；`position` 仅限 `frame="ENU"`。
     - **高度基准与 `SWARM_ENU` 拒执 `1003`**：`SimAdapter` 显式区分 `REL_HOME`（用 `z_rel_m` 相对本机起飞点控高）与 `SWARM_ENU`（用 `z_up_m` 相对公共原点并按 `LocalFrameOffset.dz_m` 换算）；支持配置/模拟无可靠公共高度（`z_up_m=None`）；当请求 `mode="position"` 且 `z_mode="SWARM_ENU"` 而 `z_up_m is None` 时，直接拒执并按错误码 `1003`（`COORDINATE_FRAME_UNSUPPORTED`）记录/上报事件，**绝不为高频 `control.stream` 添加逐帧 ACK**。
     - **L0 能力核对**：`SimAdapter` 与 `MotionArbitrator` 严格按能力声明路由 `l0_raw`——未声明 `control.l0_attitude` / `control.l0_rate_thrust`（且无对应已激活原语）时，严禁把 `l0_raw` 当成速度流静默执行，必须拒绝返回 `False`。
     - 覆盖两机不同起点（水平与垂直 `LocalFrameOffset`）、`ENU` 与 `BODY_FLU` 速度流、以及未知公共高度场景验证。
  4. **`T19` 遥测、进度与结果（`get_telemetry_all` + `instance.progress` + `business_success=None`）**：
     - **遥测补全**：修复 `GroundDaemon.telemetry` 在目标无样本时不回包导致挂死的问题（显式返回可识别空/失败回执而非静默丢弃）；新增全队遥测查询 `await sdk.get_telemetry_all() -> dict[str, TelemetryView]`（`TelemetryView(agent_id, sample: Sample | None, online: bool, fresh: bool, telemetry_age_ms: int | None)`，基于单调时钟计算年龄，覆盖在线/离线/无样本/过期）。
     - **进度上报 `instance.progress`**：`SwarmSDK` 新增 `await sdk.report_progress(stage, progress=None, message="")`（严格校验 `progress is None or 0.0 <= progress <= 1.0`）；打通 Agent → Ground 与地面子进程 → Ground 两条路径，Ground 按 `(run_id, host)` Latest-Only 保留最新进度快照（`Run` 或 `RunScheduler` 可查询），越界进度按 `1001` 拒收丢弃。
     - **结果默认与隔离**：`SwarmSDK.report_result(summary, *, business_success=None, metrics=None, overlays=None)` 将 `business_success` 默认改为 `None`（平台绝不自动推断补 `True`；同步检查 mock 脚本如需显式报成功则显式传 `business_success=True`）；保留 `PendingResults` 与按 `(run_id, host)` 去重，明确区分本机 IPC `QUEUED` 与地空 `STORED / EXPIRED`，验证过期迟到结果不污染新任务、未指定成功或失败不自动报成功。
- **涉及范围**：
  - `packages/swarm_comm/{delivery.py, route.py, local.py}`
  - `packages/swarm_sdk/{pyproject.toml, __init__.py, control.py, ...}`（按需新增精简模块如 `comm.py` / `capability.py`）
  - `apps/swarm_agent/{adapters/sim.py, arbitrator.py, daemon.py, supervisor.py}`
  - `apps/swarm_ground/{daemon.py, link.py, scheduler.py}`
  - `algo_packages/main_tasks/*`（仅按需同步 `business_success` 显式传参或新观测字段，不做 T25–T26 模板开发）
  - `tests/unit/*`、`tests/integration/*`
- **明确不做 / 禁止项**：
  - 不做 `T20–T24`（REST 错误体重写、预检/启停 201 异步返回、`/ws/ui` 帧格式与清除 `recorded`）、不做 `T25–T28`（6 套模板与仿真交付）；
  - 不改 `web_ui`、`docs/m4_experiments/`、`environment.yml`，不新增第三方依赖；
  - 不弱化 `extra="forbid", strict=True`，不改 M4 核心传输机制（D08）。
- **测试场景**：
  - `T16`：`sdk.comm.send`/`broadcast`/`recv` 覆盖 `BEST_EFFORT` 与 `RELIABLE`；目标未入队/队满返回 `REJECTED(full)` 且不推进窗口；重复包幂等回 ACK；单连接最多重传 1 次与 `TIMEOUT_UNKNOWN`；`RELIABLE` 广播拆单播返逐机 `dict[str, RpcResult]`；按 `topic` 筛选保留其他主题不丢弃；`recv(timeout)` 返回 `None`、停止唤醒与 IPC 断连抛 `ConnectionError`。
  - `T17`：服务发布未声明 `tag` 或 `control.*` 被拒；服务发 `control.*` 拒 `6002`；`capability.data` 含 `tag/value/updated_at_ms` 且重订阅不刷新 `updated_at_ms`；`latest(max_age_s)` 区分过期/空数据 `None` 与健康空帧 `{detections: []}`；`wait(tag, timeout)`；10 Hz 高频覆盖不积压 `comm` 队列；服务崩溃清缓存与同机多服务隔离。
  - `T18`：两机不同水平/垂直 `LocalFrameOffset` 下 `REL_HOME` 与 `SWARM_ENU` 目标高度换算；`z_up_m=None` 时 `SWARM_ENU` 拒执并报 `1003` 且无流 ACK；`position` 非 `ENU` 被拒；未声明 L0 能力时 `l0_raw` 拒执不退化为速度流；`ENU` 与 `BODY_FLU` 速度流正确换算。
  - `T19`：`get_telemetry_all()` 覆盖在线/离线/陈旧/无样本；单机无样本 `get_telemetry` 不挂死；`report_progress` 正常 0/0.5/1/`None` 与越界 `-0.1`/`1.1` 拒收、按 `(run_id, host)` Latest-Only 覆盖；`report_result` 默认 `business_success=None`、`QUEUED` vs `STORED/EXPIRED` 区分与迟到旧结果隔离。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本**：开工与送审 HEAD 均为 `51668c41a0c28b8823549680c4e0a665c7c46cd8`。开工仅有派单改动 `docs/dev/{HANDOFF,STATE}.md`，保留 STATE 原样。以下改动均未提交，含 4 个新增文件。
- **改动文件清单**
  - `packages/swarm_comm/{delivery,route}.py` 负责 topic、入队去重、ACK 关联与重传。
  - `packages/swarm_comm/local.py` 负责清单权限、观测时间戳、协同和进度校验。
  - `packages/swarm_sdk/{__init__.py,control.py,pyproject.toml}` 负责 IPC 分派、遥测、进度、结果、流参数及仓内依赖。
  - 新增 `packages/swarm_sdk/{comm,capability}.py`，分别负责有界协同队列与独立观测缓存。
  - `apps/swarm_agent/{adapters/sim,arbitrator,daemon,supervisor}.py` 负责高度换算、能力门控、事件与进度上报、发布权限绑定。
  - `apps/swarm_ground/{daemon,link,scheduler}.py` 负责遥测视图、进度快照及结果隔离。
  - `algo_packages/builtin_primitives/waypoint/agent/main.py` 为既有公共高度航点明确指定 SWARM_ENU。
  - `algo_packages/main_tasks/{mock_central/ground,mock_hybrid/agent,mock_hybrid/ground,mock_patrol/agent}/main.py` 显式报告成功或读取独立观测。
  - `tests/comm_lab/experiment/{batch4,components,delivery,load,worker}.py` 同步模拟端授权、协同字段、E17 启动报文与去重断言。
  - `tests/unit/test_swarm_sdk.py` 同步合法 IPC 样本，新增 `tests/unit/test_sdk_domains.py`、`tests/integration/test_sdk_exchange.py` 覆盖四项契约和三端联调。
  - `docs/dev/HANDOFF.md` 仅修改当前状态和第 2 节。
- **核心变更**
  - T16 SDK 复用 PeerSender、Inbox、receipt 和 RpcResult。可靠广播按目标并发，单队列 100 条、窗口 256，按主题取首条，入队后确认。
  - T17 发布白名单与一次性 IPC 凭据绑定，越权关闭连接，服务控制仍拒 6002。回放保留发布时间，断连按标签清缓存。
  - T18 区分本机相对高度和公共高度，缺公共高度时抢占前拒绝并报 1003，不回流 ACK。未声明的 L0 不执行。
  - T19 地面按单调时钟返回全队快照，无样本返回 None。双路径进度按 Run 与宿主覆盖，结果默认未知，区分 QUEUED、STORED 和 EXPIRED。
- **实跑验证**
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → 173 passed in 52.82s。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → PASS smoke-1。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → PASS faults-1。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py e17 --trials 1)` → 首轮模拟 run.start 字段不合规，修正 peers 和实例时间戳后 PASS 1 e17。
  - `git diff --check` 通过。
- **已知边界**：仿真与本机回环验证，未测真机、完整 batch4 和 E20 压测。全队遥测按 M3 角色表仅支持地面。SimAdapter(common_height=False) 可模拟公共高度未知。
- **下批注意**：请 Gemini 复核按主题取消息、重放时间戳、1003 无 ACK 及迟到结果。未实施 T20–T28。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（公共协议或状态机验收；分项结论：`T16`–`T19` 全部通过）
- **逐项证据**：
  - **版本与范围核对**：开工与送审 HEAD 均为 `51668c41a0c28b8823549680c4e0a665c7c46cd8`，所有实现与测试改动均在工作区（26 个修改 + 4 个新增）。`web_ui`、`docs/m4_experiments/`、`environment.yml` 零改动，`git diff --check` 通过。
  - **T16 可靠协同（通过）**：核对 `packages/swarm_comm/{delivery,route}.py`、`packages/swarm_sdk/{comm.py,pyproject.toml,__init__.py}`、`tests/unit/test_sdk_domains.py`、`tests/integration/test_sdk_exchange.py`。`PeerSender.packet()` 透传 `topic` 且先校验后递增 `peer_seq`；`PeerSender.resolve()` 与 `Router.route()` 严格核验 `PeerAck(msg_id, peer_seq)`；`packages/swarm_sdk/pyproject.toml` 声明仓内依赖 `swarm-comm==1.2.0`，`Comm` 直接复用 `Inbox(100, 256)`、`TopicQueue`、`PeerSender`、`receipt`、`RpcResult`；`TopicQueue.take(topic)` 按主题取首条且保留其他主题相对顺序；队满返 `REJECTED(full)` 不推进窗口、重复包幂等回确认、单连接最多重传 1 次返 `TIMEOUT_UNKNOWN`、`RELIABLE` 广播拆并发单播返逐机四态。
  - **T17 服务权限与观测（通过）**：核对 `packages/swarm_comm/local.py`、`apps/swarm_agent/supervisor.py`、`packages/swarm_sdk/capability.py`、`tests/unit/test_sdk_domains.py`。`LocalHost.issue` 将 `provided_capabilities` 白名单绑定至一次性凭据，越权发布或 `control.*` 或越权目标直接拒关 `1008`，服务发 `control.*` 仍拒 `6002`；`capability.data` 对齐 `{tag, value, updated_at_ms}` 且重订阅不刷时间；`Capability.latest(tag, max_age_s)` 区分无数据/过期/崩溃 `None` 与健康空帧 `{"detections": []}`；10 Hz 覆盖不积压 `comm` 队列；`CAPABILITY_LOST` 按 `tags` 清缓存，同机多服务互不干扰。
  - **T18 空间与流语义（通过）**：核对 `packages/swarm_sdk/control.py`、`apps/swarm_agent/{adapters/sim,arbitrator,daemon}.py`、`apps/swarm_ground/daemon.py`、`tests/unit/test_sdk_domains.py`、`tests/integration/test_sdk_exchange.py`。`z_mode` 全链路透传；`SimAdapter` 区分 `REL_HOME`（`z_rel_m`）与 `SWARM_ENU`（`z_up_m - dz_m`），支持 `common_height=False` 模拟 `z_up_m=None`；`MotionArbitrator._supported()` 在抢占前拦截不支持帧（不打断活跃动作），无可靠 `z_up_m` 时拒执 `SWARM_ENU` 报 `1003` 且无流 ACK，未声明 L0 能力时拒执 `l0_raw` 不退化为速度流。
  - **T19 遥测、进度与结果（通过）**：核对 `apps/swarm_ground/{daemon,link,scheduler}.py`、`apps/swarm_agent/daemon.py`、`packages/swarm_sdk/__init__.py`、`tests/integration/test_sdk_exchange.py`。`GroundDaemon.telemetry` 单机无样本回 `{"sample": None}` 不挂死，全队 `get_telemetry_all()` 基于单调时钟返回 `TelemetryView`（覆盖在线/离线/陈旧/无样本）；`report_progress` 校验 `[0,1]|None` 并打通端侧与地面双路径按 `(run_id, host)` Latest-Only 留存，越界按 `1001` 拒收；`report_result` 默认 `business_success=None` 并区分 `QUEUED`/`STORED`/`EXPIRED`，迟到旧任务结果不污染新任务。
  - **独立复跑结果**：
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → `173 passed in 55.03s`（0 xfailed）。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → `PASS smoke-1`。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → `PASS faults-1`。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py e17 --trials 1)` → `PASS 1 e17`。
  - **未验证边界**：限本机仿真与回环链路，未测真机、完整 `batch4` 与 E20 压测。
- **退回项**：无。
