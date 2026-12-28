# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 07`
- **目标任务**：`T20` + `T21` + `T22` + `T23` + `T24`（节点 3 后半收尾 · 地面 REST API 13 个接口与 `/ws/ui` 推送全量对齐 M1 附录 A）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：`b771b5cfaa59304d62fceff2b477aaee51909a26`（工作区干净；派单前无业务改动，仅本次派单更新 `docs/dev/HANDOFF.md` 与 `docs/dev/STATE.md`）。
- **验收等级**：**安全关键**（包含 `T23` 急停与恢复 REST 安全接口，按最高等级验收）。按 `T20`–`T24` 分项给出结论，五项全部满足后整批通过。
- **设计依据**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T20 | [M1](../specs/M1-ground.md) A.0–A.2（#1–8），`docs/phase-0-audit.md` T20 | 统一错误响应体与 HTTP 映射、`ground_packages`/`agent_packages`、创建 201、重复 ID `409/null/DEVICE_EXISTS`、空更新拒收、轮换断连、占用保护、全路径零 token 泄露 |
  | T21 | [M1](../specs/M1-ground.md) §03、A.3（#9–10），D07，`docs/phase-0-audit.md` T21 | `version`/`participants` 校验、实际执行节点双哈希、区分 `1002`/`1003`、预检返回 `locked_enu_origin`/`missing_capabilities`/`suggested_actions(action_type)`、无 `agent` 源码 C2 引导、`3001`/`3002`/`3003` 与复检闭环 |
  | T22 | [M1](../specs/M1-ground.md) §4.1、A.3（#10–11），`docs/phase-0-audit.md` T22 | `POST /api/runs` 原子加锁后立即返回 `201` + `STARTING` 快照；`POST /api/runs/{run_id}/stop` 接可选 `reason` 返回 `STOPPING` 或幂等原终态、未知 `404/5002`；启动取消、重复停止、并发双击与服务隔离 |
  | T23 | [M1](../specs/M1-ground.md) §05、A.3（#12–13），[M2](../specs/M2-agent.md) §3.2–3.5，`docs/phase-0-audit.md` T23 | `emergency` 接 `target_run_id`/`reason` 透传四态 `outcome` 与 `cmd_id`（超时 `TIMEOUT_UNKNOWN` 禁重试）、多机并发隔离；`resume` 接可选 `run_id`，`DETACHED`/接管/无授权拒 `409` |
  | T24 | [M1](../specs/M1-ground.md) A.4，[M4](../specs/M4-communication.md) §07，`docs/phase-0-audit.md` T24 | `/ws/ui` 三类帧 `{type, ts_ms, data}`、`ui.telemetry_batch` 5–10 Hz 合并、零延迟 `ui.event`、清 `recorded` 字段、`DUPLICATE_AGENT_CONFLICT` 进 `RealtimeStateStore` 为 `CRITICAL SystemEvent`、500 条环与慢端隔离 |

- **目标与完成判据**：
  1. **`T20` REST 统一错误与设备接口（M1 A.0–A.2 #1–8）**：
     - **统一错误体与 HTTP 映射（M1 A.0）**：所有错误响应统一输出 `{"error_code": int | None, "reason": str, "message": str, "detail": dict | None}`，严格按 M1 A.0 映射状态码（`401` 鉴权失败 `UNAUTHORIZED`；`400`/`422` 对应 `1001/1002/1003`；`404` 对应 `4001/5002` 及 `AGENT_NOT_FOUND`；`409` 对应 `5001/2001/2002/2003/2004/3001/3002/4002/4003/6005` 及 `error_code=None, reason="DEVICE_EXISTS"`；`500`/`503` 对应 `3003/5003`）。全路径（含 `422` 校验失败）**严禁泄露 `device_token` 或 `operator_token`**。
     - **#1 `GET /api/state` & #2 `GET /api/packages`**：`GET /api/packages` 输出 `{ground_packages: list[InstalledPackageSummary], agent_packages: dict[str, list[InstalledPackageSummary]]}`（每项严格符合 `InstalledPackageSummary`）。
     - **#3–8 设备管理与原语切换**：
       - `POST /api/devices`：支持 `agent_id`、`device_token`、可选 `device_id`（默认派生）、`source_type="sim"`、`device_type="uav"`；成功返回 **HTTP `201`** 与 `{agent_id, device_id, source_type, device_type, registered: true}`；重复 ID 返回 `409` + `error_code=None, reason="DEVICE_EXISTS"`；
       - `PUT /api/devices/{agent_id}`：校验至少提供一项更新字段（空体拒绝 `400`/`422`），轮换 `device_token` 主动断旧连，返回 `{agent_id, updated: true, token_rotated: bool}`，未知设备 `404 AGENT_NOT_FOUND`；
       - `POST /api/devices/{agent_id}/disconnect`：支持可选 `{"reason": ""}`（允许空体），返回 `{agent_id, disconnected: true}`；
       - `DELETE /api/devices/{agent_id}`：占用或 `RECONCILING` 返 `409 / 5001 / DEVICE_BUSY`，成功返 `{agent_id, deleted: true}`；
       - `POST /api/agents/{agent_id}/clear-conflict`：返回 `{agent_id, conflict_cleared: true}`；
       - `POST /api/agents/{agent_id}/primitives`：成功返回 `{agent_id, status: "ACCEPTED", effective_capabilities}`，端侧拒执按错误码映射正确 HTTP 状态与统一错误体。
  2. **`T21` 预检与能力引导（M1 A.3 #9–10，D07）**：
     - **请求与校验对齐**：`POST /api/runs/preflight` 与 `POST /api/runs` 接收 `{package_id, version, participants, inputs?, enu_origin?}`；校验请求 `version` 与已注册包一致（不符报 `4003`），复用 T04 首节点参考核验实际执行节点双哈希，区分 `1002`（空间/原点非法）与 `1003`（坐标系不支持）。
     - **预检响应对齐 M1 A.3 #9**：
       - 通过（`200`）：`{ok: true, error_code: null, locked_enu_origin, missing_capabilities: [], suggested_actions: [], message}`；
       - 可引导缺项 C2（`200` + `error_code: 3002`）：`{ok: false, error_code: 3002, locked_enu_origin: null, missing_capabilities: [{agent_id, capability}], suggested_actions: [{action_type: "start_service" | "activate_primitive", agent_id, package_id, version}], message}`；
       - 适配 Ground 缺 `agent` 源码时的 provider 匹配与 C2 引导；覆盖硬缺失 `3001`、取消零状态写入、按建议启动服务或激活原语后完整复检通过、启用失败 `3003`。
  3. **`T22` 启停返回时机（M1 A.3 #10–11）**：
     - **`POST /api/runs`**：在互斥锁内完成原子二次复检并占位创建 `Run(status="STARTING")` 后，后台异步推进 `startup()`，**REST 立即返回 HTTP `201` 与初始 `STARTING` `Run` 快照**（保留内部/测试可控等待辅助，不破坏现有单测/集成测试调度语义；主任务并发双击必拦 `409/5001`，服务与主任务隔离）。
     - **`POST /api/runs/{run_id}/stop`**：接收可选 `{"reason": ""}`（允许空体）；未知 `run_id` 返回 **`404` + `error_code=5002, reason="RUN_NOT_ACTIVE"`**；活跃任务触发异步停止清理后立即返回 `200` + `{"run_id": ..., "status": "STOPPING"}`；已处于终态的任务幂等返回 `200` + `{"run_id": ..., "status": <原终态>}`。
  4. **`T23` 急停与恢复接口（M1 A.3 #12–13，安全关键）**：
     - **`POST /api/agents/{agent_id}/emergency`**：请求体 `{scope: "TASK"|"DEVICE", action: "hold"|"land", target_run_id?: str|null, reason?: str|null}`（`TASK` 必填 `target_run_id`、`DEVICE` 省略或 `null`）；未知设备 `404 AGENT_NOT_FOUND`；如实透传四态 `{agent_id, cmd_id, outcome, error_code, message}`（覆盖 `ACCEPTED` / `REJECTED` / `NOT_SENT` / `TIMEOUT_UNKNOWN`，超时严禁自动重试）；多机并发调用各机独立返回、互不替代。
     - **`POST /api/agents/{agent_id}/resume`**：请求体可选 `{"run_id": ...}`（允许空体，缺省取当前主任务）；未知设备 `404`；`DETACHED`、飞手接管（`2004`）、无授权（`6001`）、条件未满足（`2003`/`6003`）按统一错误体返回 `409`；正常返回 `{agent_id, outcome, error_code, message}`。
  5. **`T24` 后端快照与 `/ws/ui` 推送（M1 A.4）**：
     - **三类帧对齐 `{type, ts_ms, data}`**：更新 `packages/swarm_comm/realtime.py`，建连首帧 `ui.snapshot`、5–10 Hz 合并遥测 `ui.telemetry_batch`（按 M1 A.4 聚合各设备状态与最新遥测含 `flight_health`）、零延迟事件 `ui.event`。
     - **规范 `SystemEvent` 与清 `recorded`**：彻底移除对外事件中的非法 `recorded` 字段；将 `GroundServer` 触发的 `DUPLICATE_AGENT_CONFLICT` 转发至 `RealtimeStateStore` 作为正式 `CRITICAL SystemEvent`；补齐所有写入 `RealtimeStateStore.event()` 的来源/严重级/标题/ID，保证 `recent_events`（500 条环）及 `ui.event` 每条均可通过 `SystemEvent.model_validate`；保留 Origin、令牌校验和慢观察端（队满 128 / 写超时 0.5 s）隔离。
- **涉及范围**：
  - `apps/swarm_ground/{api.py, preflight.py, registry.py, scheduler.py, link.py, daemon.py}`
  - `packages/swarm_comm/{realtime.py, server.py}`
  - `tests/unit/test_swarm_ground.py`、`tests/unit/test_swarm_comm_extensions.py`、`tests/integration/test_ground.py`（及如需新增精简 REST/WS 专项测试；若 `tests/comm_lab/experiment/observers.py` 依赖旧 `msg_type/payload` 同步适配）
- **明确不做 / 禁止项**：
  - **严禁改动 `apps/web_ui` 前端代码**（`web_ui` 延期，仅验证后端 REST 与 `/ws/ui` 服务器）；
  - 不做 `T25–T28`（6 套模板与仿真交付）、不做 `T29–T34`（真机桥接）；
  - 不改 `docs/m4_experiments/`、`environment.yml`，不新增第三方依赖；
  - 不弱化 `extra="forbid", strict=True`，不改 M4 核心传输机制（D08）。
- **测试场景**：
  - `T20`：#1–8 全部接口正常与异常路径（含 `401`、`404`、`409 DEVICE_EXISTS`/`DEVICE_BUSY`、空 PUT 拒收、轮换 token 断连、422/错误体零 token 泄露、`ground_packages`/`agent_packages` 校验）。
  - `T21`：预检 `version` 不符 `4003`、`1002` vs `1003`、无 `agent` 源码 C2 引导 `200/3002`（含 `locked_enu_origin`、`missing_capabilities`、`suggested_actions.action_type`）、硬缺失 `3001`、取消零写入、启用服务/原语后完整复检通过、启用失败 `3003`。
  - `T22`：`POST /api/runs` 立即返回 `201` + `STARTING` 并可经 `/api/state` 等到 `RUNNING`/终态；并发双击 `409/5001`；`POST /api/runs/{run_id}/stop` 返回 `STOPPING`、重复停止幂等返回原终态、未知 `404/5002`、启动期取消与服务隔离。
  - `T23`：`emergency` `TASK`/`DEVICE` 与非法参数、`ACCEPTED`/`REJECTED`/`NOT_SENT`/`TIMEOUT_UNKNOWN` 四态（超时不重发）与双机并发隔离；`resume` 正常恢复、`DETACHED`/接管/无授权拒 `409`。
  - `T24`：`/ws/ui` 首帧 `ui.snapshot`、5–10 Hz `ui.telemetry_batch`、零延迟 `ui.event` 均符合 `{type, ts_ms, data}`；`recent_events` 与 `ui.event` 全数通过 `SystemEvent` 校验且无 `recorded`；`DUPLICATE_AGENT_CONFLICT` 推送为 `CRITICAL SystemEvent`；500 条环、Origin/token 校验与慢端断开。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本** HEAD `b771b5cfaa59304d62fceff2b477aaee51909a26`。以下 12 个代码和测试文件均未提交，无新增文件。保留派单时已有的 `docs/dev/STATE.md` 和 `docs/dev/HANDOFF.md` 改动，后者仅更新本节及状态。
- **改动文件清单**
  - `apps/swarm_ground/api.py` 负责 13 个 REST 接口、鉴权与错误映射。
  - `apps/swarm_ground/preflight.py` 校验版本、坐标、双哈希并生成能力引导。
  - `apps/swarm_ground/registry.py` 按 InstalledPackageSummary 输出地面包。
  - `apps/swarm_ground/scheduler.py` 负责锁内占位、异步启停、终态查询和任务事件。
  - `apps/swarm_ground/link.py` 负责设备会话、原语能力更新及多机急停回执。
  - `apps/swarm_ground/daemon.py` 将服务器事件接入实时状态库。
  - `packages/swarm_comm/realtime.py` 负责三类帧、事件校验与慢端隔离。
  - `packages/swarm_comm/server.py` 转发身份冲突和控制连接断开事件。
  - `tests/unit/test_swarm_ground.py` 验证事件环、令牌、队满和写超时。
  - `tests/unit/test_swarm_comm_extensions.py` 核对 Origin 与新快照格式。
  - `tests/integration/test_ground.py` 覆盖 REST、真实双机、进程及 WebSocket 交互。
  - `tests/comm_lab/experiment/observers.py` 适配新帧与事件时间戳。
- **核心变更**
  - T20 统一错误体，校验失败不回显输入。设备创建返回 201，保留轮换断连、占用保护与原语拒执码。
  - T21 复用 D07 首节点参考摘要，区分 1002/1003，覆盖清单部署、3001/3002、服务和原语启用后复检。异步服务启动失败仅发一次 START_FAILED，detail.error_code 为 3003。
  - T22 REST 返回 STARTING 快照和 STOPPING，内部调用默认等待。测试覆盖并发互斥、启动取消、终态幂等与服务隔离。
  - T23 急停逐机返回 cmd_id 和四态，超时告警且不重发。同任务在途急停全部收齐后再判定是否恢复运行。恢复拒绝覆盖 2004/6001/6003。
  - T24 快照、8 Hz 遥测与直推事件使用 type/ts_ms/data，500 条事件环逐条校验 SystemEvent，身份冲突为 CRITICAL。
- **实跑验证**
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` 首轮 174 通过、3 条旧 payload 断言失败，修正后 177 通过（57.70 s）。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` PASS，双机 missed=0。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` PASS，E19 mismatch=0、pending=0，E18 冲突拦截。
  - 额外同环境 `python run_m4.py batch4 --trials 1` 失败于 experiment/batch4.py:77。旧服务夹具使用 component_role=service 且多传 capability，RunStart 拒收 1001，未进入观察端压力段。未改范围外夹具。
- **已知边界 / 遗留风险** 历史终态仅内存保留最近 128 条。慢端队满与写超时已单测，真实 TCP 停读压力未验证。未测真机和前端。
- **下批注意** 请 Gemini 独立复核双机急停、异步 3003 和启动取消，另行安排旧 batch4 夹具对齐。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（按**安全关键**等级独立验收，五项任务 `T20`–`T24` 全部通过；节点 3 全部 9 项任务完成）
- **逐项证据**：
  - **基线与改动范围核对**：
    - `git rev-parse HEAD` = `b771b5cfaa59304d62fceff2b477aaee51909a26`，与派单基线一致；工作区仅修改派单范围内 12 个代码/测试文件及协同文档 `docs/dev/{HANDOFF.md, STATE.md}`，无新增未跟踪文件；`git diff --check` 无空白/格式错误。
    - 禁止项核对：`apps/web_ui`、`docs/m4_experiments/`、`environment.yml` 零改动；未新增第三方依赖；未弱化 `extra="forbid", strict=True` 与 M4 传输机制（D08）。
  - **`T20`（REST 统一错误与设备接口 #1–8）**：
    - 核查 `apps/swarm_ground/api.py` 与 `apps/swarm_ground/registry.py`：统一错误响应体 `{error_code, reason, message, detail}` 及 HTTP 状态码映射（`401`、`422` for `1001/1002/1003`、`404` for `4001/5002/AGENT_NOT_FOUND`、`409` for 状态/资源冲突及 `error_code=None, reason="DEVICE_EXISTS"`、`500/503` for `3003/5003`）与 M1 A.0 一致。
    - `DeviceUpdate`/`DeviceCreate` 对 `device_token` 设置 `exclude=True, repr=False`，`RequestValidationError` 处理器不回显原始输入，全路径零令牌泄露；`POST /api/devices` 返 `201` 与派生 `device_id`；`PUT` 拒空体并在轮换 token 后主动断旧连；`POST /disconnect` 兼容空体与 `reason`；`DELETE` 占中/清理中返 `409/5001/DEVICE_BUSY`；`GET /api/packages` 按 `InstalledPackageSummary` 返回 `ground_packages` 与 `agent_packages`；`POST /primitives` 同步更新 `node.sync.effective_capabilities` 并映射端侧拒执码。
  - **`T21`（预检与能力引导 #9–10）**：
    - 核查 `apps/swarm_ground/preflight.py`、`api.py` 与 `scheduler.py`：`Start` 接收 `{package_id, version, participants, inputs?, enu_origin?}`；校验请求 `version` 不符报 `4003`；复用 D07 首节点参考摘要核验实际执行节点双哈希；区分 `1002`（空间/原点非法）与 `1003`（不支持坐标系）；锁定含 `alt_amsl_m` 的 `ENUOrigin`。
    - `POST /api/runs/preflight` 正常返 `200` `{ok: true, error_code: null, locked_enu_origin, missing_capabilities: [], suggested_actions: [], message}`，C2 缺项返 `200` `{ok: false, error_code: 3002, locked_enu_origin: null, missing_capabilities, suggested_actions(含 action_type), message}`；服务异步启动失败在 `scheduler.finish()` 统一发射一次 `START_FAILED`（`detail.error_code=3003`），避免重复告警。
  - **`T22`（启停返回时机 #10–11）**：
    - 核查 `apps/swarm_ground/scheduler.py` 与 `api.py`：`POST /api/runs` 锁内原子复检占位建 `Run(status="STARTING")` 后后台推进 `startup()`，REST 立即返 `201` + `STARTING` 快照；`POST /api/runs/{run_id}/stop` 接受可选 `reason`，活跃任务触发 `finish(run, "STOPPED", reason)` 并立即返 `STOPPING`，已终态任务基于 `terminal_status`（128 条）幂等返回原终态，未知任务返 `404/5002/RUN_NOT_ACTIVE`。并发双击 `409/5001`、启动期取消与服务隔离均由 `test_ground.py` 实测覆盖。
  - **`T23`（急停与恢复安全接口 #12–13，安全关键路径追踪）**：
    - 独立追踪 `apps/swarm_ground/api.py` 与 `apps/swarm_ground/link.py`：`EmergencyRequest` 强制校验 `(scope == "TASK") == (target_run_id is not None)`；未知设备返 `404`。
    - 并发急停与停止竞态追踪：同任务并发急停共享 `self.emergencies[run.run_id]` 记账并在首条急停先将 `STARTING`/`RUNNING` 置 `STOPPING` 以阻断启动提交与 P3 抢占；每机独立返回 `{agent_id, cmd_id, outcome, error_code, message}`（覆盖 `ACCEPTED`/`REJECTED`/`NOT_SENT`/`TIMEOUT_UNKNOWN`，超时仅发 `CRITICAL EMERGENCY_TIMEOUT` 严禁重发）；仅待本任务全部在途急停收齐后才决定终结或恢复，且仅在 `run.run_id not in self.scheduler.stopping` 时才允许全员拒执后恢复 `RUNNING`，与 `scheduler.stop()` 并发调用无状态回卷风险。
    - `POST /api/agents/{agent_id}/resume` 优先拦截 `DETACHED` 与 `rc_override`（均返 `409/2004`，含 `control_state`），无活跃运行主任务/不匹配/非参与者拦截 `409/6001`，离线拦截 `409/2001`，端侧拒执（如 `6003`/`2003`）透传 `409`。
  - **`T24`（后端快照与 `/ws/ui` 推送 M1 A.4）**：
    - 核查 `packages/swarm_comm/realtime.py`、`server.py`、`apps/swarm_ground/daemon.py` 与 `tests/comm_lab/experiment/observers.py`：`/ws/ui` 三类帧统一为 `{type, ts_ms, data}`（`ui.snapshot`、`ui.telemetry_batch` 8 Hz 含 `flight_health`、`ui.event` 零延迟直推）；彻底移除非法 `recorded` 字段；`GroundServer.on_event` 接入 `store.event` 将 `DUPLICATE_AGENT_CONFLICT` 记为 `CRITICAL SystemEvent`、`AGENT_OFFLINE` 记为 `WARN SystemEvent`；全部事件经 `SystemEvent.model_validate` 校验并写入 500 条环形队列；Origin、token 校验及慢端（队满 128 / 写超时 0.5 s）隔离验证完整。
  - **独立复跑结果**（均在 Conda `swarmos` 实跑）：
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → `177 passed in 57.73s`
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → `PASS smoke-1`（双机 `missed=0`、`pending=0`）
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults --trials 1)` → `PASS faults-1`（`E19 mismatch=0, pending=0`、`E18 conflict_blocked=True`）
  - **未验证边界（如实记录）**：
    - `apps/web_ui` 前端与真机实飞不在本批范围，未验证；
    - 历史终态查询 `terminal_status` 仅内存保留最近 128 条（不跨进程重启持久化）；
    - `/ws/ui` 慢端队满与写超时经单测验证，真实 TCP 停读压测未跑；
    - 既有范围外实验夹具 `tests/comm_lab/experiment/batch4.py:77` 仍沿用旧 `component_role="service"` 与多余 `capability` 字段，被当前严格 `RunStart` 拒收 `1001`，待后续仿真回归批次（`T28` 或专项清理）同步对齐。
- **退回项**：无。
