# M1 · Ground 地面站详细设计方案（v1.3 定稿）

> **模块设计定稿 · M1 v1.3** · 2026-12-28 · **逻辑模块**：`swarm_ground / web_ui` · **文档状态**：已冻结
> **一句话定位**：M1 是全集群的**“机场塔台 + 总调度台”**——运行在地面电脑上的单工作进程纯内存 Web 服务，负责盯紧所有飞机健不健康、起飞前做 4 步体检、管好唯一主任务与多个常驻服务、把最新画面推给浏览器。上游契约遵循 [M0 · 系统公共数据契约与状态机（v1.3 定稿）](M0-contracts.md) 与 [M4 · 通信与数据系统详细设计方案（v1.2 定稿）](M4-communication.md)。
> **如何借助 AI 使用本文档**：直接对 AI 说——*“请严格按照本文档的 4 步预检、全局启动屏障、RECONCILING 退出真值表和 REST API 规格实现 Ground 地面站后端与前端对接，严禁引入 ROS 依赖、持久化数据库或多工作进程。”*

## 00　先看懂：Ground 负责什么、不负责什么？

把无人集群想象成一个机场：每架飞机上有副驾驶（Agent），**Ground 就是机场塔台**——它自己不开飞机，也不直接听懂飞控的方言（ROS / MAVLink），它只和每架飞机的副驾驶用 M4 统一协议对话。

- **M1 负责**：
  - 维护设备聚合视图（`AgentView`）与算法包注册表；
  - 执行只读、零脏状态的 **4 步启动预检** 与缺失能力（C2）引导；
  - 用原子互斥锁守住“同一时间只允许 1 个主任务运行”，并驱动多机全局启动屏障（`READY → ACTIVATED → RUNNING`）；
  - 按 P1–P6 优先级维护确定性任务生命周期与 `RECONCILING` 清理隔离；
  - 独立管理多项常驻服务（C3），地面站重启后自动重新登记仍在运行的常驻服务；
  - 托管地面侧算法子进程，为三向协同消息提供中转路由；
  - 对外提供受令牌保护的 REST API 与 `/ws/ui` 实时推送。
- **M1 明确不做**：
  - **零 ROS 依赖**；
  - **单工作进程部署**（内存态仅在单进程内权威一致），**零持久化数据库**、无历史归档回放与文件导出；
  - 不做算法包远程上传分发与自动安装运行环境；
  - 不做前端通用动态表单渲染器；
  - 不支持运行期动态改绑 Agent 与物理设备。

---

## 01　内部逻辑架构

```mermaid
flowchart TD
    UI["操作员浏览器（态势优先 · 4 抽屉）"] <-->|"REST Bearer + /ws/ui（Origin + operator_token）"| API["API 接入层"]
    API --> SCH["运行调度器（原子锁 / 启动屏障 / P1-P6 状态机 / 常驻服务）"]
    API --> PRE["无状态预检器（4 步体检 + C2 引导）"]
    SCH --> REG["设备与包注册中心（AgentView / 清单双哈希）"]
    PRE --> REG
    SCH --> STORE["实时状态库（4 个纯内存容器）"]
    SCH --> REC["重启对账器（冷启动与多服务恢复）"]
    SCH --> RTR["协同消息路由器（peer.msg 中转）"]
    SCH --> GSUP["地面进程托管器 + 本机 IPC（127.0.0.1）"]
    GSUP <--> GW["地面算法子进程（main_task / service）"]
    API --> STORE
    SCH <--> SRV["地空通信服务端（/ws/control + /ws/stream）"]
    SRV <-->|"M4 双通道协议"| AG["异构 Agent 集群"]
```

---

## 02　静态配置、设备聚合视图与算法包登记

### 2.1 Ground 静态配置项

| 配置项 | 类型 | 说明 |
| --- | --- | --- |
| `listen_host` / `listen_port` | `str` / `int` | 监听地址与端口（如 `0.0.0.0:8765`） |
| `devices` | `dict[str, str]` | 静态 `agent_id → device_token` 凭据映射表 |
| `operator_token` | `str` | REST 与 `/ws/ui` 统一操作员访问令牌 |
| `allowed_origins` | `list[str]` | 允许建立 `/ws/ui` 的浏览器 `Origin` 白名单 |
| `ssl_certfile?` / `ssl_keyfile?` | `str \| None` | 室外及共享局域网启用 `wss://` 时必填 |
| `ground_packages_dir` | `str` | 地面预部署算法包目录 |
| `comm_config` | `CommConfig` | 通信心跳、超时、写缓冲水位、新鲜度阈值等参数 |

### 2.2 设备聚合视图（`AgentView`）与四态就绪展示

`AgentView` 聚合了连接会话、握手信息、状态同步与最新遥测，包含：`agent_online`、`device_connected`、`telemetry_freshness`、`control_state`、`context_epoch`、`effective_capabilities`、`installed_packages`、`rtt_ms`、`reconciling`（旧任务清理中）、`conflict`（重复 ID 冲突）以及可选的 `telemetry.flight_health`。

界面与操作员排查必须清晰区分以下**四层就绪状态**：

| Agent 在线 (`agent_online`) | 设备连接 (`device_connected`) | 飞控就绪（`flight_health` / 遥测 `FRESH`） | 实际含义与提示 |
| --- | --- | --- | --- |
| ❌ | 未知 | 未知 | 无法联系机载代理（检查网络/电源/Agent 进程） |
| ✅ | ❌ | ❌ | 机载电脑在线，但桥接或飞控未连接 |
| ✅ | ✅ | ❌ | 飞控已连接，但定位/健康/遥测不满足任务条件（如 `armable=false`、`failsafe=true` 或 `STALE`） |
| ✅ | ✅ | ✅ | 满足当前动作与任务预检的设备侧条件 |

- 若 `flight_health` 某项为 `null`（如 `failsafe: null`），界面必须如实显示\*\*“未知”\*\*，严禁显示为“正常/健康”。
- **单机冲突解除**：当某节点触发 `DUPLICATE_AGENT_CONFLICT` 时，仅阻止该机控机与参与新任务；人工排查重复 ID 后通过 REST 单机解除冲突，无需重启整个地面站波及其他在飞飞机。

### 2.3 算法包登记表（按组件预部署）

- Ground 启动时扫描本地包目录，解析 `manifest.yaml` 并计算 `manifest_hash` 与 `component_hashes["ground"]`；
- **允许 Ground 本地仅存 `manifest.yaml` 而无 `agent` 源码**（适配纯端侧/混合式按组件预部署）；Ground 注册包时**仅对本地存在源码的组件计算源码摘要**，本地无端侧源码不得报错阻断启动；
- 实时汇总各在线 Agent 上报的 `installed_packages`，供预检跨节点校验与包库页面展示。

---

## 03　无状态 4 步启动预检与 C2 缺失能力引导

**大白话**：点“启动任务”之前，地面站先给所有选中的飞机做一次**只读体检**——体检没过，绝不建任务、绝不占锁、不留任何垃圾状态。

| 步骤 | 校验内容 | 失败返回 |
| --- | --- | --- |
| **1 · 互斥与锁定检查** | 是否已有活跃 `main_task`（`STARTING / RUNNING / STOPPING`）；选中设备是否处于 `RECONCILING` 或 `DUPLICATE_AGENT_CONFLICT` | `5001 MAIN_TASK_CONFLICT` 或节点不可用原因 |
| **2 · 三态就绪检查** | 所有选中参与设备必须同时满足 `agent_online == true`、`device_connected == true`、`telemetry_freshness == "FRESH"` | `2001 AGENT_OFFLINE` / `2002 TELEMETRY_DISCONNECTED_OR_STALE` |
| **3 · 组件、版本与双哈希** | 仅校验**实际执行组件的节点**（集中式任务不要求 Agent 装包）；核对 `version`、`manifest_hash`，并对多台共同执行端侧组件的 Agent 以首台执行节点为参考交叉核验 `component_hashes["agent"]` 一致性 | `4001 / 4002 / 4003` |
| **4 · 有效能力覆盖（C2）** | 逐台核对所需能力标签是否被 `effective_capabilities` 覆盖（**集中式任务中 `ground` 组件声明的 `required_capabilities` 仍用于核验所有参与设备**；混合式/分布式按实际执行组件分别核验）；若缺项可由该机已预装但未运行的 `service` 或未激活的 `primitive` 补齐，返回 `suggested_actions` 引导列表 | `3001`（硬缺失）或 **`3002 SERVICE_REQUIRED_NOT_RUNNING`** |

- **C2 引导三分支**：① 操作员取消 → 零脏状态退出；② 操作员确认启用 → 下发启动对应 `service` 或激活对应 `primitive` 后**重新执行完整 4 步预检**，通过后进入原子建任务；③ 启用失败或复查未通过 → 返回 `3003 SERVICE_START_FAILED`。
- **空间输入与公共原点锁定**：按 M0 校验 `WGS84 / LOCAL_ENU` 合法性与点数（失败报 `1002`）；室外 `WGS84` 未预设原点时，自动取首架就绪参与设备的当前位置锁定 `enu_origin`。

---

## 04　原子互斥锁、全局启动屏障与状态机调度

### 4.1 原子防双击（E6）与全局启动屏障（`READY → ACTIVATED → RUNNING`）

- **原子临界区**：正式创建主任务时，必须在互斥锁保护下**二次复核**无活跃主任务且目标节点无 `RECONCILING / conflict`，通过后瞬间创建 `Run(status="STARTING")` 并占位，彻底杜绝双击并发穿透预检。
- **`STARTING` 阶段铁律**：所有必需节点就绪并完成全局放行前，**严禁产生任何有效运动控制输出**。

```mermaid
sequenceDiagram
    participant G as Ground 调度器
    participant A as Agent A / B
    participant W as 算法子进程（地面或端侧）

    G->>A: run.start（携带任务配置与 grant_control）
    A->>W: 拉起子进程（若本机有组件）
    W->>A: IPC 握手 + instance.ready
    A->>G: run.start_ack（READY，context_epoch）
    Note over G: 收齐全部必需节点 READY（且未收到取消）
    G->>A: run.activate（run_id，context_epoch，限时 3s）
    A->>G: run.activate_ack（ACTIVATED）
    Note over G: 全部 ACTIVATED 后建协同 Router 并切 Run 为 RUNNING
    G-->>A: run.running（单向放行通知）
    A-->>W: run.activated（放行业务逻辑）
    Note over W: 开始控制与协同通信
```

- **集中式任务**：先向全部参与 Agent 并发下发 `run.start`（不拉端侧子进程），收齐全部 `READY` 后再拉起地面子进程并推进启动完成。
- **部分失败与启动期取消**：任一必需节点返回 `REJECTED / NOT_SENT / TIMEOUT_UNKNOWN`，或启动期收到操作员停止/急停，立即转 `FAILED`（或 `STOPPING → STOPPED`），对所有已下发/已就绪节点统一补发幂等 `run.stop`；**此后迟到的 `READY` 一律忽略并补发 `run.stop`**。
- **一致性保证边界**：放行阶段限时 `3000 ms`，**不承诺所有物理设备在同一毫秒齐步启动**；失败判定耗时、各节点授权撤销耗时、各节点进程回收耗时分别记录，未确认清理完毕的节点持续保留 `RECONCILING`。

### 4.2 终态判定、单机清理隔离与冷启动对账

- **周期巡检（如 `250 ms`）**：严格按 M0 的 P1–P6 优先级判定终态；节点心跳超 `5.0 s` 标 `LOST` 并单向永久锁存 `has_data_gap = true`；全机 `LOST` 持续超 `15.0 s` 触发 P3 `FAILED`。
- **状态乱序保护**：仅接受 `state_seq` 严格更大的 `instance.status` 更新。
- **终态释放锁 vs 单机 `RECONCILING` 隔离**：进入终态瞬间关闭协同 Router、下发 `run.stop`、释放全局 `5001` 锁并保留 `current_main_run` 供查看结果；**尚未确认清理完毕的设备继续挂着 `RECONCILING` 标记**——新任务预检仅排除这些设备，不阻断已完成清理的其他设备，也避免新旧任务互相污染。
- **Ground 冷启动 `RECONCILING` 退出真值表**：

| 收到的信息 | 是否允许退出 `RECONCILING` |
| --- | --- |
| 仅收到 `run.stop_ack` | ❌ 不允许 |
| 收到 `run.stop_ack`，且后续 `agent.state_sync` 确认 `active_run_id == null` 且无存活残余主任务实例 | ✅ 允许 |
| `run.stop_ack` 丢失，但后续 `1 Hz agent.state_sync` 确认无授权且无存活残余主任务实例 | ✅ 允许（仍有残余则自动补发幂等 `run.stop`） |
| 收到 `run.stop_ack`，但快照仍存在存活残余旧主任务进程 | ❌ 不允许 |
| 收到快照，但 `active_run_id` 仍非空 | ❌ 不允许 |

- **独立常驻服务与多服务恢复**：常驻服务存于独立 `active_services` 容器，不占 `5001` 锁，主任务结束绝不误停。冷启动恢复表必须按 **`(agent_id, run_id)`** 索引（避免同机多服务互相覆盖），逐个核验摘要一致后自动重新登记。
- **结果幂等与隔离**：按 `(run_id, host)` 幂等保存 `node_results` 与 `result`；平台绝不自动推断 `business_success = true`；过期旧任务迟到结果返回 `EXPIRED`，严禁污染新任务。

---

## 05　安全控制、急停下发与四态透传

- **高优急停构造规则**：仅已认证操作员可触发，强制携带显式 `scope ("TASK" | "DEVICE")`、`link_session_id`、`expected_boot_id`、单调递增 `emergency_seq` 与当前 `context_epoch`。
  - 返回 `TIMEOUT_UNKNOWN` 时立即向前端告警提示人工核对实际状态（**严禁换 ID 自动重试**）；
  - 返回 `6005 (CONTEXT_EPOCH_MISMATCH)` 时提示授权状态已切换，请按最新状态重新确认。
- **显式恢复（`resume`）**：操作员点击或地面算法调用后下发 `control.basic:resume`；`RunParticipant.status` 随 Agent 上报的 `control_state` 同步由 `HOLDING` 转回 `ACTIVE`（`DETACHED` 禁止恢复）。
- **控制回执与进度透传规则**：地面算法子进程发起控制请求时，Ground 必须完整透传 M4 四态 `ControlResult`（含发送前断线的 `NOT_SENT` 与超时的 `TIMEOUT_UNKNOWN`，严禁静默吞掉响应），并将端侧 `control.status` 转发给调用方、将 `instance.progress` 按宿主 Latest-Only 存入内存供监控展示。

---

## 06　REST API 规格、`/ws/ui` 推送与工作台映射

- **统一鉴权**：所有 REST 接口校验 `Authorization: Bearer <operator_token>`；`/ws/ui` 校验 `operator_token` 与 `Origin` 白名单。

### 6.1 核心 REST 接口清单（13 个）

| 方法与路径 | 请求要点 / 职责 | 关键返回与错误码 |
| --- | --- | --- |
| `GET /api/state` | 获取全量内存快照 | `agents / current_main_run / active_services / recent_events` |
| `GET /api/packages` | 查询地面已登记包与在线 Agent 预装包汇总 | 双哈希与组件列表 |
| `POST /api/devices` | 运行期登记新设备及 `device_token`（仅存内存） | 重启恢复静态配置 |
| `PUT /api/devices/{agent_id}` | 更新元数据或轮换 `device_token` | 轮换时主动断开旧连接 |
| `POST /api/devices/{agent_id}/disconnect` | 主动断开设备当前连接 | Agent 随后可按退避自动重连 |
| `DELETE /api/devices/{agent_id}` | 移除空闲设备 | 运行任务/服务/清理中拦截 `5001` |
| `POST /api/agents/{agent_id}/clear-conflict` | 单机解除 `DUPLICATE_AGENT_CONFLICT` | 不重启整个 Ground |
| `POST /api/agents/{agent_id}/primitives` | 空闲态激活或停用指定 `primitive` 插件 | 飞行或有任务拒执 `5001` |
| `POST /api/runs/preflight` | 无状态 4 步启动预检 | 通过 / 硬错 / `3002`  • `suggested_actions` |
| `POST /api/runs` | 统一启动 `main_task`（互斥加锁）或 `service` | 返回新建 `Run` 或冲突/预检错误 |
| `POST /api/runs/{run_id}/stop` | 停止指定主任务或常驻服务 | 触发 P1 两阶段限时回收 |
| `POST /api/agents/{agent_id}/emergency` | 单机高优急停（`scope`  • `action: hold\|land`） | 全队急停由前端并发调用；透传真实回执 |
| `POST /api/agents/{agent_id}/resume` | 从 `HOLDING` 显式恢复自主控制 | 透传受理/拒绝结果 |

### 6.2 态势优先工作台（4 抽屉）功能映射

| 工作区 | 承载功能 |
| --- | --- |
| **主视图**（3D/2D 地图 + 顶栏 + 右侧单机检视） | 实时态势与轨迹、全队/单机急停、显式恢复、四态就绪指示（含可选飞控健康字段）、原语启停与冲突解除 |
| **抽屉 1 · 任务中心** | 4 步预检与 C2 引导启用、主任务启停、实例进度看板与本次结果/图层展示 |
| **抽屉 2 · 服务与算法包** | 常驻服务查看与停止、算法包双哈希核对（远程分发占位后置） |
| **抽屉 3 · 事件日志** | 实时系统事件流（内存环形上限 `500` 条） |
| **抽屉 4 · 组网** | 设备列表与筛选、动态增删改/断开、实时拓扑画布 |

---

## 07　部署与运行约束

- 严格单工作进程运行，依赖纯 Python 与 Web 框架（零 ROS 依赖）。
- 室外及共享局域网启用 `wss://`；**Ground 宿主机优先使用有线网口接入路由器**，规避部分无线网卡（如 macOS Wi-Fi AWDL 周期切频）引入的周期性通信毛刺。

---

## 附录 A　13 个 REST API 与 `/ws/ui` 完整字段级接口规格

### A.0　统一鉴权、错误响应体与 HTTP 状态码映射

- 所有 REST 接口请求头必填：`Authorization: Bearer <operator_token>`；缺失或无效统一返回 HTTP `401`。
- **统一错误响应体**：

```json
{
  "error_code": 5001,
  "reason": "MAIN_TASK_CONFLICT",
  "message": "已有活跃主任务正在运行，请先停止后再启动",
  "detail": null
}
```

| HTTP 状态码 | 适用错误码 / 场景 |
| --- | --- |
| `200` / `201` | 正常查询、动作受理或资源创建成功 |
| `400` / `422` | `1001` / `1002` / `1003` 输入契约、空间标绘或坐标系非法 |
| `401` | `operator_token` 缺失或校验失败 |
| `404` | `4001` / `5002` 或 `agent_id` / `run_id` 不存在 |
| `409` | `5001` / `2001` / `2002` / `2003` / `2004` / `3001` / `3002` / `4002` / `4003` / `6005` 状态冲突或不满足条件；以及 REST 管理层资源冲突（如 `reason: "DEVICE_EXISTS"`，此时 `error_code` 为 `null`，与 `401 UNAUTHORIZED` / `404 AGENT_NOT_FOUND` 保持一致） |
| `500` / `503` | `3003` / `5003` 或底层执行异常 |

---

### A.1　系统状态与算法包查询

#### 1. `GET /api/state`

- **请求参数**：无。
- **响应 `200`**：`agents: dict[str, AgentView]`、`current_main_run: Run | null`、`active_services: dict[str, Run]`、`recent_events: list[SystemEvent]`（最多 500 条）。
- **正常示例**：`{"agents": {}, "current_main_run": null, "active_services": {}, "recent_events": []}`
- **异常示例（`401`）**：`{"error_code": null, "reason": "UNAUTHORIZED", "message": "invalid operator token", "detail": null}`

#### 2. `GET /api/packages`

- **请求参数**：无。
- **响应 `200`**：`ground_packages: list[InstalledPackageSummary]`、`agent_packages: dict[str, list[InstalledPackageSummary]]`。
- **正常示例**：`{"ground_packages": [{"package_id": "pkg.patrol.dual_area", "version": "0.1.0", "manifest_hash": "sha256:0123456789abcdef", "component_hashes": {"ground": "sha256:aaaa1111bbbb2222"}, "kind": "main_task", "is_builtin": false, "active_as_primitive": false, "components": ["ground", "agent"], "provided_capabilities": []}], "agent_packages": {}}`
- **异常示例（`401`）**：同上。

---

### A.2　动态设备管理与冲突解除

#### 3. `POST /api/devices`

- **请求体**：`agent_id: str`（必填，正则合法）、`device_token: str`（必填非空）、`device_id: str`（可选，默认派生）、`source_type: "sim" | "real"`（可选，默认 `"sim"`）、`device_type: str`（可选，默认 `"uav"`）。
- **响应 `201`**：`{"agent_id": "agt-uav03", "device_id": "dev-px4-03", "source_type": "real", "device_type": "uav", "registered": true}`（**绝不回显 `device_token`**）。
- **异常示例（`409` 重复 ID）**：`{"error_code": null, "reason": "DEVICE_EXISTS", "message": "agent_id already registered", "detail": {"agent_id": "agt-uav03"}}`

#### 4. `PUT /api/devices/{agent_id}`

- **请求体**（均可选，至少填一项）：`device_token: str`（传入则轮换并主动踢断旧连接）、`device_id: str`、`source_type: "sim" | "real"`、`device_type: str`。
- **响应 `200`**：`{"agent_id": "agt-uav03", "updated": true, "token_rotated": true}`
- **异常示例（`404`）**：`{"error_code": null, "reason": "AGENT_NOT_FOUND", "message": "unknown agent_id", "detail": null}`

#### 5. `POST /api/devices/{agent_id}/disconnect`

- **请求体**：可选 `{"reason": "manual maintenance"}`（默认 `""`）。
- **响应 `200`**：`{"agent_id": "agt-uav01", "disconnected": true}`
- **异常示例（`404`）**：`{"error_code": null, "reason": "AGENT_NOT_FOUND", "message": "unknown agent_id", "detail": null}`

#### 6. `DELETE /api/devices/{agent_id}`

- **请求参数**：路径参数 `agent_id`。
- **响应 `200`**：`{"agent_id": "agt-sim03", "deleted": true}`
- **异常示例（`409` 占用中禁删）**：`{"error_code": 5001, "reason": "DEVICE_BUSY", "message": "device is participating in an active run or reconciling", "detail": {"active_run_id": "run-20261228-113000-a3f2"}}`

#### 7. `POST /api/agents/{agent_id}/clear-conflict`

- **请求参数**：无请求体。
- **响应 `200`**：`{"agent_id": "agt-uav01", "conflict_cleared": true}`
- **异常示例（`404`）**：`{"error_code": null, "reason": "AGENT_NOT_FOUND", "message": "unknown agent_id", "detail": null}`

#### 8. `POST /api/agents/{agent_id}/primitives`

- **请求体**：`capability: str`（必填）、`package_id: str`（必填）、`version: str`（必填）、`enabled: bool`（必填）。
- **响应 `200`**：`{"agent_id": "agt-uav01", "status": "ACCEPTED", "effective_capabilities": ["control.basic", "control.l2_waypoint", "telemetry.pose"]}`
- **异常示例（`409` 飞行中拒执）**：`{"error_code": 5001, "reason": "MAIN_TASK_CONFLICT", "message": "cannot switch primitive while active run or airborne", "detail": null}`

---

### A.3　预检、任务启停与安全控制

#### 9. `POST /api/runs/preflight`

- **请求体**：`package_id: str`（必填）、`version: str`（必填）、`participants: list[str]`（必填，`main_task` 至少 1 台）、`inputs: RunInputs`（可选，常驻服务可省略或 `spatial.type="none"`）、`enu_origin: ENUOrigin | null`（可选，室外未预设时自动锁定）。
- **响应 `200`（预检通过）**：

```json
{
  "ok": true,
  "error_code": null,
  "locked_enu_origin": {"lat_deg": 39.9001, "lon_deg": 116.4002, "alt_amsl_m": 52.3},
  "missing_capabilities": [],
  "suggested_actions": [],
  "message": "preflight passed"
}
```

- **响应 `200`（缺项可引导，C2 `3002`）**：

```json
{
  "ok": false,
  "error_code": 3002,
  "locked_enu_origin": null,
  "missing_capabilities": [{"agent_id": "agt-uav01", "capability": "vision.target_detect"}],
  "suggested_actions": [{"action_type": "start_service", "agent_id": "agt-uav01", "package_id": "pkg.service.target_detect", "version": "0.1.0"}],
  "message": "required service installed but not running"
}
```

#### 10. `POST /api/runs`

- **请求体**：与 `POST /api/runs/preflight` 相同（`main_task` 原子加锁互斥；`service` 不占互斥锁）。
- **响应 `201`（正常启动）**：返回完整新建 `Run` 对象（初始 `status: "STARTING"`，含分配的 `run_id`、`instances`、`participants`）。
- **异常示例（`409` 主任务互斥冲突 `5001`）**：

```json
{
  "error_code": 5001,
  "reason": "MAIN_TASK_CONFLICT",
  "message": "another main_task is currently active",
  "detail": {"active_run_id": "run-20261228-113000-a3f2"}
}
```

#### 11. `POST /api/runs/{run_id}/stop`

- **请求体**：可选 `{"reason": "operator_stop"}`（默认 `""`）。
- **响应 `200`**：`{"run_id": "run-20261228-113000-a3f2", "status": "STOPPING"}`（若已结束则幂等返回原终态）。
- **异常示例（`404`）**：`{"error_code": 5002, "reason": "RUN_NOT_ACTIVE", "message": "run_id not found", "detail": null}`

#### 12. `POST /api/agents/{agent_id}/emergency`

- **请求体**：`scope: "TASK" | "DEVICE"`（必填）、`action: "hold" | "land"`（必填）、`target_run_id: str | null`（`scope="TASK"` 时必填）、`reason: str | null`（可选）。
- **响应 `200`（明确受理）**：`{"agent_id": "agt-uav01", "cmd_id": "cmd-emg000000001", "outcome": "ACCEPTED", "error_code": null, "message": "emergency hold accepted"}`
- **响应 `200` / 异常（反馈超时 `TIMEOUT_UNKNOWN`，严禁自动重试）**：

```json
{
  "agent_id": "agt-uav01",
  "cmd_id": "cmd-emg000000002",
  "outcome": "TIMEOUT_UNKNOWN",
  "error_code": null,
  "message": "emergency sent but feedback timed out; verify live telemetry immediately"
}
```

#### 13. `POST /api/agents/{agent_id}/resume`

- **请求体**：可选 `{"run_id": "run-20261228-113000-a3f2"}`（缺省取当前主任务）。
- **响应 `200`**：`{"agent_id": "agt-uav01", "outcome": "ACCEPTED", "error_code": null, "message": "resumed"}`
- **异常示例（`409` `DETACHED` 禁止恢复）**：

```json
{
  "error_code": 2004,
  "reason": "RC_OVERRIDE_ACTIVE",
  "message": "cannot resume after rc takeover or detached state",
  "detail": {"control_state": "DETACHED"}
}
```

---

### A.4　`/ws/ui` 实时推送 3 类帧样例

- **建连首帧 `ui.snapshot`**：`{"type": "ui.snapshot", "ts_ms": 1766894400000, "data": {"agents": {}, "current_main_run": null, "active_services": {}, "recent_events": []}}`
- **高频合并推送 `ui.telemetry_batch`（5–10 Hz）**：

```json
{
  "type": "ui.telemetry_batch",
  "ts_ms": 1766894401200,
  "data": {
    "agt-uav01": {
      "agent_online": true,
      "device_connected": true,
      "telemetry_freshness": "FRESH",
      "control_state": "ACTIVE",
      "rtt_ms": 14.2,
      "rel_alt_m": 2.05,
      "z_up_m": null,
      "flight_mode": "OFFBOARD",
      "flight_health": {"flight_phase": "airborne", "landed": false, "offboard": true, "armable": true, "failsafe": null, "local_position_ok": true, "global_position_ok": true, "home_position_ok": true}
    }
  }
}
```

- **实时关键事件 `ui.event`（零延迟直推）**：

```json
{
  "type": "ui.event",
  "ts_ms": 1766894405100,
  "data": {
    "event_id": "evt-001122334455",
    "timestamp_ms": 1766894405100,
    "severity": "CRITICAL",
    "source": "agt-uav01",
    "run_id": "run-20261228-113000-a3f2",
    "code": "RC_OVERRIDE",
    "title": "物理遥控器接管，已退出自主控制",
    "detail": {"flight_mode": "POSCTL"}
  }
}
```
