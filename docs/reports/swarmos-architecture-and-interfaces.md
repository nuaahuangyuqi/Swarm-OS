# SwarmOS 无人集群操作系统：阶段成果汇报与接口设计文档

> **文档用途**：组会成果汇报 + 同门跨方向（算法 / 飞控驱动 / 通信 / 异构机器人）接口评审与优化讨论
> **对应代码基线**：Git `21b71bc` + 已验收的 `Batch 12`（Web UI 正式前端与只读观测补齐）
> **当前验证状态**：本机软件闭环 `T01–T32` + `Batch 12` 全部验收通过（`230 passed` 单元与集成测试、`32 passed` PX4 Bridge 专项测试、`M4 smoke` 零丢包、前端 `tsc` + `vite build` 0 错误及真实后端浏览器联调通过）；仅剩现场硬件实测 `T33`（PX4 SITL + 拆桨台架）与 `T34`（双机实飞）。

---

## 1. 系统总览与架构分层

SwarmOS 是一套**面向多机协同与真机安全可控**的轻量级无人集群操作系统，核心设计围绕四条主线展开：
1. **核心与 ROS/飞控彻底解耦（D01 / D09）**：核心 Python 运行时（`swarm_common`、`swarm_comm`、`swarm_sdk`、`swarm_ground`、`swarm_agent`）**零 ROS / 零 MAVSDK 依赖**；真机飞控通过独立伴生 ROS 1 / ROS 2 Bridge 进程经本机 UDS（Unix Domain Socket）接入，天然支持 Ubuntu 20.04 (Noetic) 与 Ubuntu 22.04 (Humble)，不污染 Conda 环境。
2. **安全仲裁与故障隔离（D03 / D05）**：设备控制权状态（`IDLE / ACTIVE / HOLDING / DETACHED`）由端侧 `MotionArbitrator` 唯一维护；急停走 P0 最高优先级通道；飞手接管（`RC_OVERRIDE`）、非预期退出 Offboard（`CONTROL_LOST`）或超时未知（`TIMEOUT_UNKNOWN`）均严格阻断静默恢复与盲重试。
3. **可插拔算法包与统一 Python SDK（D04 / D07）**：算法按 `main_task`（主任务）、`service`（常驻感知/计算服务）、`primitive`（可切换控制原语）三种形态封装，支持 **集中式（centralized）/ 混合式（hybrid）/ 分布式（distributed）** 三种决策模式，启动前统一走 4 步预检与双哈希校验。
4. **态势可视化与人在回路 AI 调度基础（D10）**：保留 Cesium 3D / 2D ENU 地图引擎与可拖动拓扑网图，全面对齐 13 个 REST 接口与 8 Hz `/ws/ui` 实时流，内置 AI 自然语言草案→真实预检→地图预览→人工确认闭环。

### 1.1 系统整体架构图

```mermaid
flowchart TB
    subgraph UI["前端工作台 apps/web_ui (React + TS + Cesium 3D / 2D)"]
        W1["3D/2D 态势地图 & 标绘"]
        W2["任务中心 / 包库 / 日志 / 检视器"]
        W3["可拖动组网拓扑 & 机载部署命令生成"]
        W4["AI 指令胶囊 (草案→真实预检→人工确认)"]
    end

    subgraph Ground["地面站 apps/swarm_ground (单进程 asyncio + FastAPI)"]
        G_API["REST API (13 接口) + /ws/ui (8 Hz)"]
        G_SCH["RunScheduler & Preflight (4 步预检 / 全局启动屏障)"]
        G_LINK["GroundLink & GroundServer (双通道路由 / 恢复)"]
        G_LOC["LocalHost (本机 IPC) + GroundProcessSupervisor"]
        G_ALG["地面算法子进程 (ground component + SwarmSDK)"]
    end

    subgraph Comm["通信内核 packages/swarm_comm (M4)"]
        C_CTRL["控制通道 /ws/agent (P0>P1>P2>P3, RPC, 幂等)"]
        C_STRM["流通道 /ws/stream (20 Hz 最新值覆盖, 独立缓冲)"]
    end

    subgraph Agent["机载代理 apps/swarm_agent (每机一进程)"]
        A_DMN["AgentDaemon & AgentClient"]
        A_ARB["MotionArbitrator (唯一控制状态权威 / 动作跟踪)"]
        A_PKG["PackageStore (双哈希 / 原语插件)"]
        A_LOC["LocalHost (本机 IPC) + ProcessSupervisor"]
        A_ALG["端侧算法子进程 (main_task / service + SwarmSDK)"]
        A_ADP["DeviceAdapter (SimAdapter / Px4BridgeAdapter)"]
    end

    subgraph ROS["独立 ROS 环境 ros_drivers/ (系统 Python, 零污染)"]
        R_BR["ros1_bridge / ros2_bridge (UDS 0600 JSON Lines)"]
        R_DRV["drone_px4_node (MAVSDK + /drone/* 话题与服务)"]
        PX4["PX4 SITL / 真实飞控"]
    end

    UI <-->|"HTTP REST + /ws/ui"| G_API
    G_API <--> G_SCH
    G_SCH <--> G_LINK
    G_SCH <--> G_LOC
    G_LOC <-->|"回环 WS (一次性 Token)"| G_ALG
    G_LINK <--> C_CTRL
    G_LINK <--> C_STRM
    C_CTRL <-->|"WSS / TCP 8765"| A_DMN
    C_STRM <-->|"WSS / TCP 8765"| A_DMN
    A_DMN <--> A_ARB
    A_DMN <--> A_PKG
    A_DMN <--> A_LOC
    A_LOC <-->|"回环 WS (一次性 Token)"| A_ALG
    A_ARB <--> A_ADP
    A_ADP <-->|"本机 UDS (/run/swarm/*.sock)"| R_BR
    R_BR <--> R_DRV
    R_DRV <-->|"UDP 14540 / 串口"| PX4
```

### 1.2 代码目录与模块规模一览

| 目录 | 定位 | 核心文件 |
|---|---|---|
| `packages/swarm_common/` | M0 公共线协议、数据模型、坐标、清单哈希、错误码 | `__init__.py`, `models.py`, `coords.py`, `manifest.py`, `errors.py`, `states.py` |
| `packages/swarm_comm/` | M4 通信与本机 IPC 内核、可靠性、路由、UI 状态存储 | `channel.py`, `server.py`, `client.py`, `route.py`, `rpc.py`, `delivery.py`, `local.py`, `realtime.py`, `recovery.py`, `schedule.py`, `traffic.py`, `transport.py` |
| `packages/swarm_sdk/` | M3 算法开发者 Python SDK（地面与端侧统一接口） | `__init__.py`, `ctx.py`, `control.py`, `comm.py`, `capability.py` |
| `apps/swarm_ground/` | M1 地面站守护进程、调度器、预检、包注册与 REST 服务 | `daemon.py`, `api.py`, `scheduler.py`, `preflight.py`, `link.py`, `registry.py`, `supervisor.py`, `config.py` |
| `apps/swarm_agent/` | M2 机载代理、运动仲裁器、原语管理与硬件适配器 | `daemon.py`, `arbitrator.py`, `packages.py`, `supervisor.py`, `adapters/{base,sim,px4_bridge}.py` |
| `ros_drivers/` | 独立隔离的 ROS 1 Noetic / ROS 2 Humble 驱动与伴生桥 | `ros1_drone_ws/`, `ros2_drone_ws/`, `bridges/{uds_server,ros_mapping,ros1_bridge,ros2_bridge}.py`, `bridges/start.sh` |
| `algo_packages/` | 标准算法包（6 套模板 + C1 巡检 + 内置 L2 航点原语） | `main_tasks/`, `services/`, `primitives/`, `builtin_primitives/waypoint/` |
| `apps/web_ui/` | React + TypeScript + Cesium 3D / 2D 控制台前端 | `src/api/`, `src/map/`, `src/components/{TopBar,MissionDrawer,AgentInspector,NetworkWorkspace,TopologyCanvas,Assistant,Deploy,...}` |
| `tests/` & `tools/` | 230 项单测/集成测试、M4 通信实验、局域网压测工具 | `tests/unit/`, `tests/integration/`, `tests/comm_lab/`, `tools/lan_bench/` |

---

## 2. 公共契约、算法包清单与错误码（`packages/swarm_common`）

### 2.1 严格校验与跨版本兼容（`Wire` & `Envelope`）
- 所有线协议模型继承 `Wire(BaseModel)`，强制开启 `ConfigDict(extra="forbid", strict=True)`，**拒绝未声明字段与隐式类型转换**。
- 通过类属性 `new_fields` + `.wire(legacy=True)` 支持灰度兼容：面对旧版节点时**省略新增键**（绝不发送 `null` 触发旧端校验拒绝）。
- 统一信封 `Envelope`：
  ```json
  {
    "schema_version": "1.0",
    "msg_id": "msg-a1b2c3d4e5f6",
    "reply_to": null,
    "msg_type": "control.discrete",
    "timestamp_ms": 1735440000000,
    "sender": "ground",
    "target": "agt-uav01",
    "run_id": "run-20261229-110000-ab12",
    "payload": { "...": "..." }
  }
  ```
  - `AgentID` 正则：`^agt-[a-z0-9_-]{2,24}$`；`Host` 为 `AgentID | "ground"`；`MsgID` 为 `^msg-[0-9a-f]{12}$`。
  - 信封内置 `check_run_id()` 强校验：信封 `run_id` 与载荷内 `run_id`（或急停 `target_run_id`）必须一致。

### 2.2 核心状态与遥测模型
- **`FlightHealth`（8 项飞控健康 + 2 项基础态 `armed`/`in_air`）**：
  - 字段：`flight_phase`（`"ground" | "taking_off" | "airborne" | "landing" | "" | None`）、`landed`、`offboard`、`armable`、`failsafe`、`local_position_ok`、`global_position_ok`、`home_position_ok`（均为 `bool | None`）。
  - **关键红线（D02）**：未知项**必须为 `null`**，严禁填 `false` 冒充健康（例如当前 ROS 驱动 `failsafe_known=false` 时必须上报 `failsafe=null`）。
- **`Sample`（单帧遥测）**：包含 `session_id`、`sample_seq`（单调正整数）、`rel_alt_m`、`z_up_m`（未标定公共高度基准时为 `null`）、`lat_deg`/`lon_deg`/`alt_amsl_m`、`enu_pose`（`x_e_m/y_n_m/z_up_m/yaw_rad`）、`enu_vel`、`armed`、`in_air`、`flight_mode`、`rc_override`、`battery_percent`、`flight_health`、`updated_at_ms` 以及 `echo_ping_id` / `echo_age_ms`。
- **`DeviceInfo`**：`agent_id`、`device_type`（默认 `"uav"`，已预留 `"ugv"`/`"quadruped"`/`"lidar"`）、`source_type`（`"real" | "sim"`）、`adapter_type`、`max_speed_mps`、`takeoff_alt_range_m`。
- **坐标系与空间输入（`coords.py`）**：
  - `SpatialInput`：`type`（`"none" | "point" | "polyline" | "polygon"`）、`frame`（`"LOCAL_ENU" | "WGS84"`）、`points`（自动校验点数与多边形非退化）。
  - `Stream.z_mode`：`"REL_HOME"`（默认）或 `"SWARM_ENU"`（未标定公共高度原点时 Agent 直接拒执 `1003`）。

### 2.3 算法包清单规范（`manifest.yaml` 与双哈希）
```yaml
manifest_version: "1.0"
package_id: pkg.patrol.dual_area
name: patrol_dual_area
version: "0.1.0"
kind: main_task                    # main_task | service | primitive
decision_mode: hybrid              # centralized | hybrid | distributed（仅 main_task 必填）
inputs:
  spatial_type: polygon            # none | point | polyline | polygon
  default_params: {lane_spacing_m: 5.0, alt_rel_m: 3.0}
components:
  ground:
    entrypoint: "ground.main:main"
    required_capabilities: []
  agent:
    entrypoint: "agent.main:main"
    required_capabilities: [control.basic, control.l2_waypoint, vision.target_detect, telemetry.pose]
```
- **组件组合约束**：`centralized` 只能有 `ground`；`distributed` 只能有 `agent`；`hybrid` 必须同时有 `ground` + `agent`；`service` 禁止声明 `control.*` 能力。
- **双哈希核验**：`manifest_hash`（规范化 JSON 的 SHA-256 前 16 位）+ `component_hashes[role]`（按相对路径排序的 `.py` 源码哈希，自动统一换行符、过滤 `__pycache__`）。Ground 缺端侧源码时不阻断启动，改以首台执行节点为参考交叉核验（D07）。

### 2.4 标准错误码体系（`packages/swarm_common/errors.py`）

| 分类 | 错误码 | 名称 | HTTP 状态码 | 典型含义 |
|---|---|---|---|---|
| **1xxx 输入与协议** | `1001` | `INVALID_SCHEMA` | 422 | 载荷校验失败、参数无效、原语误走启停接口 |
| | `1002` | `INVALID_SPATIAL_INPUT` | 422 | 空间类型不匹配、多边形顶点不足、WGS84 原点无效 |
| | `1003` | `UNSUPPORTED_COORDINATE_FRAME` | 422 | 不支持的坐标系或未标定公共高度使用 `SWARM_ENU` |
| **2xxx 设备与链路** | `2001` | `AGENT_OFFLINE` | 409 | 代理离线或未连接 |
| | `2002` | `TELEMETRY_DISCONNECTED_OR_STALE` | 409 | 飞控断连或遥测过期（`STALE`） |
| | `2003` | `DEVICE_NOT_READY` | 409 | 身份冲突、清理中（`RECONCILING`）或飞控未就绪 |
| | `2004` | `RC_OVERRIDE_ACTIVE` | 409 | 飞手已接管或设备处于 `DETACHED` |
| **3xxx 能力与服务** | `3001` | `CAPABILITY_MISSING` | 409 | 缺少且无任何已装提供者的能力 |
| | `3002` | `SERVICE_REQUIRED_NOT_RUNNING` | 200(preflight)/409 | 能力已预装未启用，附带 `suggested_actions`（C2 引导） |
| | `3003` | `SERVICE_START_FAILED` | 503 | 常驻服务启动失败 |
| **4xxx 算法包** | `4001` | `PACKAGE_NOT_REGISTERED` | 404 | 算法包未在 Ground 注册 |
| | `4002` | `COMPONENT_NOT_INSTALLED` | 409 | 地面或端侧缺少对应角色组件 |
| | `4003` | `VERSION_OR_HASH_MISMATCH` | 409 | 版本或双哈希不一致（代码漂移） |
| **5xxx 调度与运行** | `5001` | `MAIN_TASK_CONFLICT` | 409 | 已有活跃主任务、飞行中切原语、删除忙碌设备 |
| | `5002` | `RUN_NOT_ACTIVE` | 404 | Run 不存在或非活跃 |
| | `5003` | `INSTANCE_EXEC_FAILED` | 503/500 | 子进程或内部执行异常 |
| **6xxx 控制仲裁** | `6001` | `ACTIVE_RUN_MISMATCH` | 409 | 非当前获权主任务发起控制或恢复 |
| | `6002` | `SERVICE_CONTROL_FORBIDDEN` | 409 | 常驻服务越权下发控制指令 |
| | `6003` | `CONTROL_HOLDING_NEEDS_RESUME` | 409 | 处于 `HOLDING` 悬停保护态，须先显式 `resume` |
| | `6004` | `EMERGENCY_TRIGGERED` | 409 | 急停已触发拒绝普通控制 |
| | `6005` | `STALE_OR_OUT_OF_ORDER_COMMAND` | 409 | 乱序、过旧 `cmd_seq`、过期 TTL 或 `context_epoch` 不匹配 |

- 细化拒绝原因 `RejectReason`：`CONTEXT_EPOCH_MISMATCH`、`STALE_SEQUENCE`、`TTL_EXPIRED`。

---

## 3. 通信层协议与传输机制（`packages/swarm_comm`）

### 3.1 地空双通道与优先级调度
每台 Agent 与 Ground 之间建立 **两条独立 WebSocket 连接**（同监听端口 TCP `8765`，支持 TLS `wss://`）：
1. **控制通道 `/ws/agent`**：承载握手、心跳、任务生命周期 RPC、离散控制、急停、事件上报与可靠协同消息。
2. **数据流通道 `/ws/stream`**：承载 20 Hz 遥测（`agent.telemetry`）、连续控制流（`control.stream`）和 `BEST_EFFORT` 协同消息；队列固定 `maxsize=1`（最新值覆盖，永不积压旧帧），Socket 发送缓冲 `stream_sndbuf=8192`。

**四级严格优先级写队列（`Channel.pop_next`）**：
- **P0（`urgent`）**：`control.emergency`、`control.emergency_ack`（永不阻塞、优先抢占）。
- **P1（`critical`）**：`sys.ping`、`sys.pong`、`control.ack`、`ground.hello_ack`、`run.*_ack`。
- **P2（`queue`）**：普通控制指令、状态同步、遥测、`peer.ack`（最多 100 条）。
- **P3（`peers`）**：`peer.msg` 协同消息（上限 100 条且总字节 ≤ 512 KB；触发写缓冲高水位 `write_high=16384` 时自动暂停出队，回落 `write_low=4096` 恢复）。

### 3.2 新鲜度与可靠性机制
- **无需双端时钟同步的新鲜度检测（`echo_ping_id` + `echo_age_ms`）**：
  - 每 `heartbeat_s = 0.5 s` 交换 `sys.ping`/`sys.pong`，测算单程/往返 RTT。
  - 发送方在 `agent.telemetry` 与 `control.stream` 上回显最近收到的 `echo_ping_id` 及其本地停留时间 `echo_age_ms`；接收方用本机单调时钟计算帧年龄，超过 `freshness_ms = 800 ms`（带 `margin_ms = 2 ms`）立即判为过期（`STALE`），避免依赖 NTP。
- **统一幂等与 TTL（`rpc.Ledger`）**：
  - 端侧本机 IPC 与地空离散控制共用同一按 `run_id` 隔离的 `Ledger`（D06）。
  - 业务指纹覆盖 `(run_id, capability, action, params)`（排除 `timestamp_ms` 和宿主序号）：相同 `cmd_id` 同指纹返回缓存回执，同 `cmd_id` 异指纹拒绝；同时校验 `cmd_seq` 单调递增、`context_epoch` 一致与 `ttl_ms` 未过期。
- **四态交付回执（`RpcResult` / `ControlResult`）**：
  - `ACCEPTED`（已受理）、`REJECTED`（明确拒执）、`NOT_SENT`（本地未发出）、`TIMEOUT_UNKNOWN`（链路超时结果未知，**严禁换 ID 盲重试**）。
- **协同可靠交付（`PeerSender` & `Inbox`）**：
  - `delivery="RELIABLE"` 携带 `peer_seq`，收端维护容量 `100`、滑动窗口 `W=256` 的去重收件箱，回传 `peer.ack`（`ACCEPTED` / `REJECTED: full | offline | window_exceeded | conflict`）。
  - 所有跨机 `peer.msg` 均经 Ground `Router` 鉴权并注入可信 `origin` 字段（`RoutedPeerMessage`），防止伪造发送者。

### 3.3 地空全量线上消息表（25 种 `PAYLOAD_MODELS` + 握手）

| 类别 | `msg_type` | 方向 | 载荷模型 | 说明 |
|---|---|---|---|---|
| **握手与心跳** | `agent.hello` / `ground.hello_ack` | A→G / G→A | `Hello` / `Welcome` | 认证、上报 `installed_packages` 与状态，返回 `reconcile_action` (`KEEP_AND_SYNC`/`REVOKE_AND_STOP`) |
| | `sys.ping` / `sys.pong` | 双向 | `Ping` / `Pong` | 0.5 s 保活、RTT 测算与 `echo_ping_id` 锚点 |
| | `agent.state_sync` | A→G | `Sync` | 状态变更与重连对账同步（含 `context_epoch`、`control_state`、`running_instances`） |
| **任务与原语** | `run.start` / `run.start_ack` | G→A / A→G | `RunStart` / `RunStartAck` | 下发任务/服务启动（含 `participants`/`capabilities`/`device_profiles`） |
| | `run.activate` / `run.activate_ack` | G→A / A→G | `ActivateRequest` / `ActivateAck` | 激活控制授权 |
| | `run.running` | G→A | `RunRunning` | 全局启动屏障放行通知 |
| | `run.stop` / `run.stop_ack` | G→A / A→G | `RunStop` / `RunStopAck` | 优雅停止（超时 `force_after_ms=2000` 强杀）并确认清理 |
| | `primitive.activate` / `_ack` | G→A / A→G | `PrimitiveActivate` / `Ack` | 动态启用/停用 L2 原语插件 |
| **控制与急停** | `control.discrete` / `control.ack` | G→A / A→G | `Command` / `ControlAck` | 离散动作指令（`arm`/`takeoff`/`land`/原语动作）与受理回执 |
| | `control.status` | A→G | `ControlStatus` | 异步动作终态回传（`RUNNING / SUCCEEDED / FAILED / CANCELLED`） |
| | `control.stream` | G→A | `Stream` | 20 Hz 连续控制流（`velocity`/`position`/`l0_raw`，`ENU`/`BODY_FLU`，`z_mode`） |
| | `control.emergency` / `_ack` | G→A / A→G | `Emergency` / `ControlAck` | P0 级急停（`DEVICE`/`TASK` 作用域，`hold`/`land`） |
| **遥测与结果** | `agent.telemetry` | A→G | `Sample` | 20 Hz 遥测与 `FlightHealth` |
| | `instance.status` / `instance.progress` | A→G | `InstanceStatus` / `Progress` | 实例生命周期与阶段进度汇报 |
| | `run.result` / `run.result_ack` | A→G / G→A | `RunResultRequest` / `Ack` | 任务结果（`business_success`、扁平 `metrics`、`overlays`）断线补传 |
| | `event.report` | A→G | `SystemEvent` | 端侧关键告警事件上报（`RC_OVERRIDE`、`CONTROL_LOST`、`CAPABILITY_LOST` 等） |
| **节点协同** | `peer.msg` / `peer.ack` | 经 G 转发 | `PeerMessage`/`Routed~` / `PeerAck` | `BEST_EFFORT` 或 `RELIABLE` 跨节点主题消息 |

### 3.4 本机 IPC 协议（`swarm_comm.local.LocalHost`）
Ground 与 Agent 各自在 `127.0.0.1` 随机端口起回环 WebSocket，供其拉起的算法子进程通过 `SwarmSDK` 连接：
- **安全握手**：宿主启动子进程前签发一次性随机 `SWARM_LOCAL_TOKEN`，与 `(host, run_id, role)` 强绑定；SDK 连接后立刻弹出（`os.environ.pop`）并发送认证 JSON，通过后收到 `"READY"`。
- **IPC 消息集**：`instance.ready`、`run.activated`、`instance.progress`、`run.result`/`run.result_ack`、`telemetry.get`/`telemetry.push`、`control.discrete`/`control.resume`/`control.stream`/`control.ack`/`control.status`、`capability.publish`/`capability.subscribe`/`capability.data`、`peer.msg`/`peer.ack`、`event.push`（推送 `CAPABILITY_LOST` 与 `PARTICIPANT_STATE_CHANGED`）。

---

## 4. Ground 地面站架构与对外接口（`apps/swarm_ground`）

### 4.1 内部核心模块与启动屏障流程
- **`PackageRegistry`**：扫描 `ground_packages_dir` 下所有 `manifest.yaml`，计算双哈希，提供 `list()`（`InstalledPackageSummary`）、`catalog()`（只读元数据目录）及 `providers(capability)`（供 C2 能力反查）。
- **`preflight()`**：纯只读 4 步预检：① 设备在线/健康/未冲突/未接管校验 → ② 算法包存在与双哈希一致性校验 → ③ `RunInputs` 空间与参数校验（含 WGS84 自动锁定 `enu_origin`）→ ④ 有效能力检查（缺失但有已装提供者时返 `3002` + `suggested_actions`）。
- **`RunScheduler`**：管理单一活跃主任务与多个常驻服务；通过 **全局启动屏障** 保证多节点同步开跑：

```mermaid
sequenceDiagram
    participant UI as 前端 / API 调用方
    participant G as Ground (RunScheduler)
    participant GA as 地面组件进程
    participant A1 as Agent 1 (及子进程)
    participant A2 as Agent 2 (及子进程)

    UI->>G: POST /api/runs/preflight
    G-->>UI: ok=false, 3002 + suggested_actions (若缺原语/服务)
    UI->>G: POST /api/agents/{id}/primitives & POST /api/runs (service)
    UI->>G: POST /api/runs (main_task)
    G-->>UI: 201 Created (Run status=STARTING)
    par 并行启动各实例
        G->>GA: spawn 地面组件 (若 centralized/hybrid)
        G->>A1: run.start (grant_control=true)
        G->>A2: run.start (grant_control=true)
    end
    GA-->>G: instance.ready
    A1-->>G: run.start_ack (READY)
    A2-->>G: run.start_ack (READY)
    Note over G: 所有实例就绪 → 全局屏障打开
    par 全局放行 (RUNNING)
        G->>GA: run.activated (context_epoch=null)
        G->>A1: run.running → 子进程 run.activated (带 context_epoch)
        G->>A2: run.running → 子进程 run.activated (带 context_epoch)
    end
    Note over GA,A2: 执行控制 / 协同 / 上报 progress & result
    UI->>G: POST /api/runs/{run_id}/stop (或自然结束)
    G->>A1: run.stop → RECONCILING → run.stop_ack (STOPPED)
    G->>A2: run.stop → RECONCILING → run.stop_ack (STOPPED)
```

### 4.2 Ground REST API 完整清单（共 13 个接口）
所有 `/api/*` 均需 `Authorization: Bearer <operator_token>` 鉴权，错误统一返回 `{error_code, reason, message, detail}`（禁止回显校验器原始输入）。

| # | 方法与路径 | 请求体（`extra="forbid"`） | 响应与说明 |
|---|---|---|---|
| 1 | `GET /api/state` | 无 | `200` 全量快照 `{agents, current_main_run, active_services, recent_events}` |
| 2 | `GET /api/packages` | 无 | `200` `{ground_packages, package_catalog, agent_packages}`（`package_catalog` 含 `name/decision_mode/spatial_type/default_params/required_capabilities`） |
| 3 | `POST /api/devices` | `{agent_id, device_token, device_id?, device_type?, source_type?}` | `201` 登记新设备（Token 永不回显） |
| 4 | `PUT /api/devices/{agent_id}` | `{device_id?, device_type?, source_type?, device_token?}` | `200` 更新元数据；若轮换 Token 自动断开旧连接 |
| 5 | `POST /api/devices/{agent_id}/disconnect` | `{reason?}` | `200` 手动断开连接（Agent 将退避重连） |
| 6 | `DELETE /api/devices/{agent_id}` | 无 | `200` 注销设备（任务/服务/清理中返 `409 / 5001 DEVICE_BUSY`） |
| 7 | `POST /api/runs/preflight` | `{package_id, version, participants, inputs?, enu_origin?}` | `200` `{ok, error_code, locked_enu_origin, missing_capabilities, suggested_actions, message}` |
| 8 | `POST /api/runs` | `{package_id, version, participants, inputs?, enu_origin?}` | `201` 立即返回 `STARTING` 态 `Run`，后台异步走启动屏障 |
| 9 | `POST /api/runs/{run_id}/stop` | `{reason?}` | `200` 触发优雅停止与清理，返回 `STOPPING` 态 `Run` |
| 10 | `POST /api/agents/{agent_id}/emergency` | `{scope:"DEVICE"\|"TASK", action:"hold"\|"land", target_run_id?, reason?}` | `200` 下发 P0 急停（仅 `TASK` 级必填 `target_run_id`） |
| 11 | `POST /api/agents/{agent_id}/resume` | `{run_id?}` | `200` 从 `HOLDING` 显式恢复自主控制（`DETACHED`/飞手接管返 `409 / 2004`） |
| 12 | `POST /api/agents/{agent_id}/primitives` | `{capability, package_id, version, enabled}` | `200` 启停设备控制原语，返回最新 `effective_capabilities` |
| 13 | `POST /api/agents/{agent_id}/clear-conflict` | 无 | `200` 解除同 ID 重复接入引发的身份冲突 |

### 4.3 `/ws/ui` 实时推送协议（`RealtimeStateStore`）
- **连接鉴权**：校验 HTTP `Origin` 白名单（`allowed_origins`），连接后 2 秒内首帧发送纯文本 `operator_token`；不匹配返回 WS 关闭码 `1008`。
- **统一帧格式**：`{"type": "...", "ts_ms": 1735440000000, "data": {...}}`，共 3 种帧：
  1. `ui.snapshot`：连上立即推送一次完整状态快照。
  2. `ui.telemetry_batch`：**8 Hz（每 125 ms）** 推送全机队实时字段（`agent_online`, `device_connected`, `telemetry_freshness`, `control_state`, `rtt_ms`, `rel_alt_m`, `z_up_m`, `flight_mode`, `flight_health`, `enu_pose`, `battery_percent`, `armed`, `in_air`, `rc_override`, `sample_seq`, `session_id`）。
  3. `ui.event`：事件随到随推（`SystemEvent`，内存保留最近 500 条）。
- **慢端隔离**：每个前端连接独立队列（上限 128 帧）与 0.5 s 写超时，慢浏览器直接断开，绝不拖慢地空通信。

---

## 5. Agent 机载代理、安全仲裁与 ROS 真机桥接（`apps/swarm_agent` & `ros_drivers`）

### 5.1 唯一控制权威与安全状态机（`MotionArbitrator`）
端侧所有控制请求（地面远端下发、端侧主任务子进程下发、L2 原语插件下发）必须经 `MotionArbitrator` 统一仲裁，遵循 **D04 / D05**：
- `control.basic`（`arm/disarm/takeoff/land/hold`）由 `DeviceAdapter` 原生直供；高级控制原语（如 `pkg.builtin.waypoint` 提供的 `control.l2_waypoint`）作为插件运行在仲裁器管理之下，通过 `motion_token` 实现**抢占取消**（仅调 `cancel_motion()`，不断 Offboard），只有撤权/任务结束才调 `release_control()`。
- **异步完成监测**：动作受理返回 `ACCEPTED` 后，仲裁器根据 20 Hz 遥测持续监测完成条件（如起飞达标高度、落地 `landed=true`），终态经 `control.status` 推送给地面与 SDK。

```mermaid
stateDiagram-v2
    [*] --> IDLE
    IDLE --> ACTIVE: run.start(grant_control=true) + 全局放行
    ACTIVE --> HOLDING: 主动 hold / 急停 HOLD / 20 Hz 控流超时看门狗
    HOLDING --> ACTIVE: 操作员或任务显式 resume (需遥测 FRESH 且无接管)
    ACTIVE --> DETACHED: RC_OVERRIDE / CONTROL_LOST / FAILSAFE / 位置跳变 / 急停 LAND / 断链撤权
    HOLDING --> DETACHED: RC_OVERRIDE / FAILSAFE / 急停 LAND / 断链撤权
    ACTIVE --> IDLE: 主任务正常结束或 run.stop 回收
    HOLDING --> IDLE: run.stop 回收
    DETACHED --> IDLE: 旧任务作废且清理完成 (禁止直接 Resume)
```

### 5.2 统一硬件抽象接口（`DeviceAdapter` Protocol）
扩展任意新设备（无人车 UGV、机器狗、激光雷达站、其他飞控）只需实现 `apps/swarm_agent/adapters/base.py` 中的单一协议类：
- **属性**：`device_connected`, `rc_override`, `takeover_seen`, `armed`, `in_air`, `flight_mode`, `in_safe_hold`, `device_profile: DeviceInfo`, `hardware_capabilities: list[str]`。
- **方法**：`connect()`, `disconnect()`, `sample(session, seq) -> Sample`, `execute(action, params, motion_token) -> ExecResult`, `release_control()`, `cancel_motion()`, `send_stream(frame: Stream) -> bool`, `emergency_hold() -> bool`, `emergency_land() -> bool`。
- 当前已提供两个实现：`SimAdapter`（纯软件动力学仿真，支持故障注入）与 `Px4BridgeAdapter`（真实 PX4 飞控桥接）。

### 5.3 真机 ROS 1 / ROS 2 伴生桥接协议（`Px4BridgeAdapter` + `ros_drivers`）
- **环境隔离**：`ros_drivers/ros1_drone_ws`（Noetic / Python 3.8）与 `ros_drivers/ros2_drone_ws`（Humble / Python 3.10）由系统 ROS 启动；`ros_drivers/bridges/start.sh` 同时拉起驱动节点与 `ros{1,2}_bridge.py`，通过 **`0600` 权限 UDS 文件**（如 `/run/swarm/px4_bridge_dev-px4-01.sock`，带 `flock` 防重入锁）与 Conda 里的 `Px4BridgeAdapter` 通信。
- **UDS JSON Lines 协议**：
  - **Bridge → Agent（20 Hz 状态快照）**：`{type:"state", ts_mono_ms, ros_state_fresh, px4_connected, vehicle_state(16项), odom(pos_enu/vel_enu/quat_wxyz), gps, battery}`。
  - **Agent → Bridge（动作服务调用）**：`{type:"command", id, action, params}` → 回执 `{type:"command_ack", id, success, message}`，覆盖 7 个 ROS 服务：`/drone/control/{arm, disarm, takeoff, land, hold, offboard_start, offboard_stop}`。
  - **Agent → Bridge（速度流）**：`{type:"velocity", frame_id:"odom"|"base_link", vx, vy, vz, yaw_rate}` → 发布 `/drone/cmd_vel`。
- **真机级安全保护**：
  - **四段链路断连识别**：区分 `BRIDGE_DISCONNECTED`（UDS 断）、`ROS_STATE_STALE`（>1.5 s 无新 `/drone/state`）、`PX4_DISCONNECTED`（飞控掉线）与重复快照不续期。
  - **非阻塞 Offboard 进入**：须先满足 `stable_airborne_s = 0.5 s` 且 `|vz| <= 0.35 m/s` 的稳定悬停窗口，发零速预热后只调一次 `offboard_start`；所有速度指令硬限幅（`max_speed_mps`、`max_vertical_speed_mps`、`max_yaw_rate_radps`）；监测相邻位置跳变 `position_jump_m = 5 m` 触发 `POSITION_FAULT`。

---

## 6. 算法包生态与 Python SDK 开发者手册（`packages/swarm_sdk`）

### 6.1 已内置标准算法包清单（`algo_packages/`）

| 类别 | `package_id` | 决策模式 | 空间输入 | 说明 |
|---|---|---|---|---|
| **主任务 (C1)** | `pkg.patrol.dual_area` | `hybrid` | `polygon` | 双机协同区域巡检（地面分区+弓字航线，端侧起飞/L2 航点/感知计数/降落） |
| **主任务模板** | `pkg.template.minimal_centralized` | `centralized` | `none` | 纯集中式最小模板（仅地面进程，验证全队遥测与远端控制） |
| **主任务模板** | `pkg.template.minimal_distributed` | `distributed` | `none` | 纯分布式最小模板（仅端侧进程，验证 peer 协同） |
| **主任务模板** | `pkg.template.minimal_hybrid` | `hybrid` | `none` | 混合式最小模板（地面 + 端侧协同） |
| **常驻服务** | `pkg.template.minimal_service` | — | `none` | 10 Hz 常驻目标检测服务，发布 `vision.target_detect` |
| **内置原语** | `pkg.builtin.waypoint` | — | `none` | L2 航点跟踪原语，提供 `control.l2_waypoint` (`follow_waypoints`) |
| **原语模板** | `pkg.template.minimal_primitive` | — | `none` | 定点保持演示原语模板 |

### 6.2 `SwarmSDK` 完整 API 速查表
算法进程由宿主通过 `python -c ... entrypoint` 启动，注入只读环境变量（`SWARM_RUN_ID`, `SWARM_HOST`, `SWARM_COMPONENT_ROLE`, `SWARM_PACKAGE_KIND`, `SWARM_PARTICIPANTS`, `SWARM_PEERS`, `SWARM_RUN_INPUTS`, `SWARM_ENU_ORIGIN`, `SWARM_CAPABILITIES`, `SWARM_DEVICE_PROFILES`, `SWARM_LOCAL_ENDPOINT`, `SWARM_LOCAL_TOKEN`）。

| 模块 | 方法 / 属性 | 签名与返回值 | 核心语义 |
|---|---|---|---|
| **生命周期** | `async with SwarmSDK(auto_wait=True) as sdk` | 上下文管理器 | 自动连接本机 IPC、注册 `SIGTERM` 优雅退出；`auto_wait=True` 自动发送 `instance.ready` 并等待 `main_task` 全局放行 |
| | `sdk.signal_ready(message="")` / `sdk.wait_activated(timeout=None)` | `None` / `bool` | `auto_wait=False` 时用于耗时初始化后再手动就绪与等待放行 |
| | `sdk.is_stopping` / `await sdk.sleep(seconds)` | `bool` / `bool` | 停止感知休眠（收到停止信号立即唤醒返回 `False`） |
| **只读上下文** | `sdk.ctx` (`RunContext`) | `.run_id`, `.host`, `.role`, `.kind`, `.participants`, `.peers`, `.inputs`, `.enu_origin` | 不可变快照，返回深拷贝防误改 |
| | `sdk.ctx.capabilities_of(agent_id)` / `has_capability(tag, target?)` | `frozenset[str]` / `bool` | 查询参与设备启动时锁定能力 |
| | `sdk.ctx.device_info(agent_id?)` | `DeviceInfo` | 查询设备类型、来源、速度与起飞高度限制 |
| | `sdk.ctx.wgs84_to_enu(lat, lon)` / `enu_to_wgs84(x, y)` | `(x_e, y_n)` / `(lat, lon)` | 基于本次 Run 锁定的 `enu_origin` 做局部平面换算 |
| **动作控制** | `sdk.uav(target=None)` | `UAV` 便捷对象 | `.arm()`, `.disarm()`, `.takeoff(alt_rel_m)`, `.land()`, `.hold()`, `.resume()` → `ControlResult`（地面组件需传 `target="agt-..."`） |
| | `await sdk.control.call(capability, action, params?, *, target?, ttl_ms=1000)` | `ControlResult(outcome, cmd_id, error_code, reason, message)` | 调用任意控制能力（基础动作或 L2 原语）；`outcome` 为四态 |
| | `await sdk.control.wait_done(cmd_id, *, timeout=None)` | `WaitResult(cmd_id, status, wait_reason, error_code, message)` | 等待动作执行终态（最近 256 条 LRU 缓存；`status`: `SUCCEEDED/FAILED/CANCELLED/UNKNOWN`；`wait_reason`: `ACTION_TERMINATED/WAIT_TIMEOUT/DEVICE_LOST/DEVICE_DETACHED/SDK_STOPPING/UNKNOWN_CMD_ID`） |
| | `await sdk.control.stream(mode, frame, payload, *, z_mode="REL_HOME", target=None)` | `None` | 发送连续控制流（`mode`: `velocity/position/l0_raw`；`position` 仅允许 `ENU`） |
| **节点协同** | `await sdk.comm.send(target, data, *, topic="default", delivery="BEST_EFFORT")` | `msg_id` (`BEST_EFFORT`) 或 `RpcResult` (`RELIABLE`) | 点对点发送主题消息 |
| | `await sdk.comm.broadcast(data, *, topic="default", delivery="BEST_EFFORT")` | `msg_id` 或 `dict[peer, RpcResult]` | 向所有 `peers` 广播（`RELIABLE` 逐机返回确认结果） |
| | `await sdk.comm.recv(*, topic=None, timeout=None)` | `PeerMessage(msg_id, origin, topic, data, delivery, peer_seq) \| None` | 按主题过滤接收，`origin` 经 Ground 鉴权可信 |
| **常驻能力** | `await sdk.capability.publish(tag, value)` | `None` | 服务组件发布本机能力观测（自动打 `updated_at_ms`） |
| | `await sdk.capability.subscribe(tag)` | `None` | 订阅本机已授权的常驻服务数据 |
| | `sdk.capability.latest(tag, max_age_s=None)` / `await .wait(tag, timeout=None)` | `CapabilityData \| None` | 非阻塞读最新观测（支持新鲜度阈值）或等待下一次更新；服务丢失时自动清空缓存 |
| **遥测与上报** | `await sdk.get_telemetry(*, target=None)` | `Sample \| None` | 读取本机或指定参与机最新遥测 |
| | `await sdk.get_telemetry_all()` | `dict[agent_id, TelemetryView]` | **仅地面组件可用**：一次拉取全队遥测、在线/新鲜状态与 `telemetry_age_ms` |
| | `await sdk.report_progress(stage, progress=None, message="")` | `None` | 上报阶段与 `0..1` 进度至前端看板 |
| | `await sdk.report_result(summary, *, business_success=None, metrics=None, overlays=None)` | `"STORED" \| "EXPIRED"` | 上报业务成功标志、扁平标量指标与地图叠加层（多边形/折线/点） |
| **事件队列** | `await sdk.events.get()` | `SystemEvent \| None` | 消费宿主推送的 `CAPABILITY_LOST`、`PARTICIPANT_STATE_CHANGED` 等事件 |

### 6.3 端侧算法极简范例（核心骨架，摘自 `patrol_dual_area/agent/main.py`）
```python
from swarm_sdk import SwarmSDK

async def main():
    async with SwarmSDK() as sdk:                           # 自动握手、就绪并等待全局放行
        msg = await sdk.comm.recv(topic="patrol_task", timeout=10)
        if not msg or msg.origin != "ground":
            return
        await sdk.capability.subscribe("vision.target_detect")
        uav = sdk.uav()
        r = await uav.arm()
        if r.outcome == "ACCEPTED" and (await sdk.control.wait_done(r.cmd_id, timeout=10)).succeeded:
            tk = await uav.takeoff(msg.data["alt_rel_m"])
            if tk.outcome == "ACCEPTED" and (await sdk.control.wait_done(tk.cmd_id, timeout=30)).succeeded:
                wp = await sdk.control.call("control.l2_waypoint", "follow_waypoints", msg.data)
                if wp.outcome == "ACCEPTED":
                    await sdk.control.wait_done(wp.cmd_id, timeout=180)
                await uav.land()
        await sdk.report_result("单机巡检完成", business_success=True, metrics={"land_ok": True})
```

---

## 7. Web UI 控制台与测试验证数据

### 7.1 控制台能力（`apps/web_ui`）
- **地图与主题**：保留 `CesiumMapEngine`（3D 默认）+ `FlatEnuCanvasEngine`（2D 切换及无 WebGL 自动降级），暗/亮双主题下地图背景、网格、轴线与无人机标签牌已与整体色板统一。
- **核心工作区**：任务中心（7 个主任务目录驱动、ENU/WGS84、`3002` 一键补齐复检、执行看板）、包库与双哈希 `4003` 漂移检查、500 条事件环日志、单机 10 项三态 `FlightHealth` 检视器与 `DEVICE/TASK` 急停、可拖动组网拓扑（拖拽节点排布、空白平移、滚轮缩放、P2P 预演、自动排布）。
- **AI 与部署基础**：底部悬浮 AI 指令胶囊（`⌘K`）仅生成仿真草案并走真实 `POST /api/runs/preflight` + 地图预览，严禁自动起飞；部署页生成与 `real-drone-onboarding.md` 一致的防注入 `ssh`/`rsync`/`agent.yaml` 命令，不收集明文密码。

### 7.2 实测验证基线
- **全量自动化测试**（无 `PYTHONPATH`，已安装态）：`tests/unit` + `tests/integration` 共 **230 passed**（含 `test_px4_bridge.py` 32 项真机桥接专项、四段断连、Offboard 稳定窗口、急停与看门狗撤权）。
- **M4 通信压测与回归**：`run_m4.py smoke` **PASS**（双机 20 Hz 遥测 `missed=0`，RPC 最大延迟 ~4.4 ms）；`faults --trials 1` **PASS**。
- **前端构建与真后端联调**：`tsc --noEmit && vite build` 0 错误（53 模块）；真实 `GroundDaemon` + 2 台仿真 `AgentDaemon` + Headless Chrome 实测 `/ws/ui` 在线、AI 草案→真实预检 `3002`→C2 一键补齐→C1 巡检 `SUCCEEDED`、拓扑拖拽与全宽无遮挡全部通过。

---

## 8. 组会讨论专题：接口优化与下一步演进（供与同门评审）

以下整理了 **7 个值得在组会上重点讨论和拍板的接口优化议题**，按协作对象分组：

### 议题 1（与飞控/ROS 驱动同门）：补齐 `failsafe_known` 与驱动能力边界
- **现状**：当前 `drone_ws` 两版驱动均上报 `failsafe_known=false`，导致 `FlightHealth.failsafe` 恒为 `null`（UI 强警告依赖人工遥控监护）。
- **讨论点**：
  1. 是否在 `drone_px4_node` 中接入 MAVSDK `telemetry.health()` / `status_text` 或 PX4 模式标志，提供真实的 `failsafe_known=true` 信号？
  2. 当前所有轨迹跟踪均由 Agent 侧 L2 航点原语发 20 Hz 速度流（`/drone/cmd_vel`）完成；未来是否需要把**位置/航点跟踪**或 **避障局部规划器** 下沉到 ROS 侧服务？若下沉，UDS `ACTIONS` 列表应如何扩充？
  3. ROS 2 硬件配置模板目前默认启用视觉里程计（`vision_enabled: true`），建议拆分为 `hardware_gps.yaml` 与 `hardware_vio.yaml`，避免 GPS 实飞误用。

### 议题 2（与规划/控制算法同门）：Python SDK 人机工程与高频开发痛点
- **现状**：`uav.arm()` / `uav.takeoff()` / `control.call()` 返回的是**受理回执 `ControlResult`**，算法开发者每次都要自己再写一段 `if r.outcome == "ACCEPTED": await sdk.control.wait_done(r.cmd_id, timeout=...)`（如第 6.3 节范例）。
- **讨论点**：
  1. 是否在 `UAV` 和 `Control` 上增加组合便捷方法（如 `await uav.takeoff_and_wait(alt_rel_m, timeout=30)` 或 `call(..., wait=True, timeout=30)`），同时保留底层两阶段接口给需要并发监听感知的算法？
  2. **多机协同状态共享**：目前 `sdk.comm` 是点对点/广播消息队列；对于分布式编队、共识、任务拍卖等算法，是否需要更高层的同步原语（如 `barrier()` 阶段栅栏、`gather()` 收集全队状态、或带版本号的共享黑板 `shared_state`）？
  3. **感知能力数据类型**：目前 `capability.publish(tag, value: dict)` 载荷是自由 `dict`，是否需要为常用感知标签（如 `vision.target_detect`、`lidar.obstacles`、`slam.pose`）冻结统一 JSON Schema / Pydantic 模型，避免算法包与服务包字段名对不上？

### 议题 3（与无人车/机器狗/传感器同门）：异构集群接口抽象
- **现状**：架构已预留 `device_type`（`uav / ugv / quadruped / lidar`），且 `DeviceAdapter` 已抽象，但 `Sample` 和 `FlightHealth` 仍偏向无人机（`rel_alt_m`、`in_air`、`landed`、`offboard`、`armable`），SDK 也只有 `sdk.uav()`。
- **讨论点**：
  1. 接入 UGV / 机器狗 / 固定激光雷达站时，`Sample` 中的无人机特有字段是继续允许 `null`/`0`，还是引入通用 `PlatformHealth` + `device_type` 扩展块？
  2. `control.basic` 在 UGV/机器狗上对应的基础动作集合是什么（例如 `enable / disable / stop / stand / sit / walk`），是否增加 `sdk.ugv()` / `sdk.quadruped()` 封装，或统一走 `control.motion` 能力标签？

### 议题 4（与系统/任务调度同门）：单主任务限制 vs 分组多任务并发
- **现状**：Ground 当前同时只允许 1 个活跃 `main_task`（冲突返 `5001 MAIN_TASK_CONFLICT`），这是为保证 MVP 阶段安全仲裁最简单清晰。
- **讨论点**：当集群规模到 4–6 架（或无人机 + 无人车联合）时，是否需要支持**设备集合互不相交的多主任务并行**（例如 2 架无人机执行侦察任务，同时 2 台无人车执行补给任务）？若放开，前端看板与 `TASK` 级急停如何交互？

### 议题 5（与通信/大带宽感知同门）：星型中转 vs 端到端数据面
- **现状**：所有 `peer.msg` 均经 Ground `Router` 中转，优点是身份鉴权集中、拓扑清晰、适合低频指令/目标列表（单连接 P3 限额 512 KB）。
- **讨论点**：如果后续算法需要在机载之间直接传输**图像、稠密点云或占据栅格地图**，是否保持控制面走 SwarmOS（Ground 中转），另开独立的高带宽 P2P 数据面（如局域网 UDP/Zenoh/DDS）并通过 `RunContext` 下发对端地址？

### 议题 6（运维与工程效率）：算法包热分发与受控 SSH 自动化（Batch 13 候选）
- **现状**：修改算法包后需手动 `rsync` 到各机载电脑并重启两端重新计算双哈希（否则预检报 `4003`）；前端「部署」页目前仅做命令生成预览。
- **讨论点**：
  1. 是否需要实现 Ground 侧**受控包推送 / 校验接口**（白名单目录 + 仅密钥免密 + 实时输出流 + 禁任意 shell），把“改一行算法 → 点一下推送 → 立刻复飞”缩成 10 秒闭环？
  2. 是否支持无活跃任务时的**在线重新扫描算法包**（免重启 Ground/Agent）？

### 议题 7（AI 智能调度方向）：从规则引擎走向真实 LLM Tool-Use
- **现状**：前端已完成 `Assistant` 交互壳与安全闭环（AI 仅出结构化草案 + 真实预检 + 地图预览 + 人工确认），当前为内置 `local` 规则引擎。
- **讨论点**：后续接入大模型做复杂多机自然语言任务分解时，Ground 是否新增只读元数据接口（如暴露算法包参数 Schema、场地约束与设备能力摘要），并定义统一的 `MissionPlan` 校验规范，把大模型幻觉完全挡在 `preflight` 之前？
