# M2 · Agent 设备代理详细设计方案（v1.3 定稿）

> **模块设计定稿 · M2 v1.3** · 2026-12-28 · **逻辑模块**：`swarm_agent` · **文档状态**：已冻结
> **一句话定位**：M2 是每架无人机的**“专属机载大管家 / 副驾驶”**——1:1 静态绑定一台设备，把底层异构硬件封装成向 Ground 提供统一能力、安全受控、故障可隔离的标准集群节点。上游契约遵循 [M0 · 系统公共数据契约与状态机（v1.3 定稿）](M0-contracts.md) 与 [M4 · 通信与数据系统详细设计方案（v1.2 定稿）](M4-communication.md)，真机适配细节见 [M2.1 · 无人机真机接入与飞控适配方案（v1.0 定稿）](M2.1-px4-bridge.md)。
> **如何借助 AI 使用本文档**：直接对 AI 说——*“请严格按照本文档的非阻塞调度队列、四级优先级仲裁器、原语后台任务托管、子进程生命周期与通用 DeviceAdapter 契约实现 Agent 模块，核心严禁引入任何 ROS 依赖。”*

## 00　先看懂：Agent 的定位与两种部署形态

**大白话**：就算你的算法写炸了崩溃退出，或者地面站突然断网，**只要机载大管家（Agent）还活着，它就能第一时间接住飞机、让它悬停保护**。Agent 核心永远不碰 ROS，具体飞控差异全关在“适配器（DeviceAdapter）”盒子里。

| 部署形态 | 典型设备与运行位置 | 通信链路与断联主战场 | 对 Ground 的协议 |
| --- | --- | --- | --- |
| **机载型（Onboard）** | Jetson / 树莓派等机载电脑直连飞控 | 经局域网/Wi-Fi/5G 连 Ground；同时盯防地空 `agent_online` 与飞控 `device_connected` | 100% 同构 |
| **代理型（Proxy）** | 无机载算力的设备（如 Tello 或数传设备）；Agent 跑在地面/边缘主机 | 代理机与 Ground 走局域网，**真正易断的是代理到设备的 Wi-Fi/串口**（`device_connected` 超 `1.5 s`） | 100% 同构，对 Ground 透明 |

- **M2 负责**：1:1 静态绑定设备；本地预部署包扫描、双哈希与进程内 `primitive` 插件托管；四级优先级运动控制仲裁与看门狗保护；端侧 `main_task / service` 子进程托管与两阶段回收；通用 `DeviceAdapter` 抽象契约。
- **M2 明确不做**：不做运行期动态改绑；不内置硬编码默认返航（RTL）；绝不授予常驻 `service` 任何 `control.*` 权限；**核心零 ROS 依赖**；不在核心内耦合去中心化 P2P 或视频编解码。

---

## 01　内部逻辑架构与非阻塞调度边界

```mermaid
flowchart TD
    G["Ground 地面站"] <-->|"M4 双通道（/ws/control + /ws/stream）"| C["通信客户端"]
    C -->|"急停 / 心跳：立即非阻塞派发"| D["Agent 主装配（单事件循环）"]
    C -->|"耗时启停 / 原语切换：投递后台串行队列"| Q["后台调度队列（单消费者）"]
    Q --> D
    D --> P["包管理与原语插件托管"]
    D --> SUP["子进程托管器（两阶段回收）"]
    D --> A["运动控制仲裁器（四级优先级 / 看门狗 / motion_token）"]
    SUP --> IPC["本机 IPC（127.0.0.1 一次性令牌）"]
    IPC <--> W["端侧算法子进程（main_task / service）"]
    P -->|"进程内 primitive 插件"| A
    A -->|"受权动作 / 流 / 保护"| AD["DeviceAdapter（仿真 / PX4 桥接适配器）"]
    AD <-->|"遥测 / 心跳 / 接管状态"| HW["仿真器 或 独立 ROS 桥接进程"]
```

- **单事件循环串行仲裁**：所有授权状态变化与运动控制仲裁均在单一 `asyncio` 事件循环上串行完成，杜绝并发抢锁与状态竞态，**不跨设备 I/O 持锁**。
- **耗时调度绝不堵急停**：接收协程**严禁直接等待**耗时的 `run.start / run.stop / primitive.activate`（否则停止旧进程等待 `2 s SIGTERM` 时会堵死急停和心跳）。`control.emergency` 与 `sys.ping/pong` 收到后立即非阻塞派发；耗时调度指令一律投递到**后台串行调度队列**按序处理。

---

## 02　静态配置、本地包扫描与能力聚合

### 2.1 本机静态配置项

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `agent_id` / `device_id` | `str` | 静态唯一主键与物理/虚拟设备元数据 |
| `device_token` | `str` | 预共享凭据（**严禁在日志中输出明文**） |
| `source_type` / `device_type` | `"sim" \| "real"` / `str` | 虚实隔离标识与设备品类（默认 `"uav"`） |
| `adapter_type` | `str` | 选择加载的适配器（`"sim"`、`"px4_bridge"` 等开放字符串） |
| `ground_url` / `tls_ca_cert?` | `str` | Ground 基地址与可选 TLS 根证书（室外用 `wss://`） |
| `local_frame_offset?` | `LocalFrameOffset \| None` | 室内无 GPS 场景场地对齐偏置 |
| `packages_dir` / `builtin_primitives_dir` | 路径 | 外部预部署包目录与出厂内嵌原语目录 |
| `default_active_primitives` | `dict[str, str]` | 空闲态默认激活的 `control.* → package_id` 映射 |
| `adapter_config` | `dict` | 透传给具体适配器的专属配置（如 UDS 路径、速度限幅等） |
| `comm_config` | `CommConfig` | 透传给 M4 通信客户端的心跳、水位与退避参数 |

### 2.2 本地扫描、双哈希与有效能力聚合

1. 启动时扫描内嵌与外部包目录，校验 `manifest.yaml`（严格拦截 `service` 声明任何 `control.*`），计算 `manifest_hash` 与 `component_hashes["agent"]`；
2. 通过 `agent.hello` 将合法包摘要上报 Ground；
3. 按公式实时聚合 `effective_capabilities`；同一 `control.*` 标签同时仅允许 1 个激活提供者，配置冲突时启动直接报错阻断。

---

## 03　单机运动控制仲裁器（`MotionArbitrator`）与安全底线

### 3.1 四级优先级与统一校验流水线

从高到低：1. **物理遥控器接管 / 飞控原生保护** → 2. **经校验的高优急停（`hold / land`）** → 3. **看门狗悬停锁止（`HOLDING`）** → 4. **匹配 `(active_run_id, context_epoch)` 的受权控制链**。

所有控制指令严格按 M4 规定的 5 步顺序校验（含**入队后、真正执行前二次复核 `(run_id, context_epoch)`**）。

### 3.2 撤权与 `context_epoch` 变化真值表

| 行为 | `active_run_id` | `context_epoch` | 后续能否直接 `resume` |
| --- | --- | --- | --- |
| 看门狗触发 `HOLDING` | 保留 | 不变 | ✅ 满足条件后允许 |
| 任务主动请求常规 `control.basic:hold` | 保留 | 不变 | ✅ 任务内正常悬停 |
| 经校验的 `emergency.hold` / `emergency.land` | **清空**（若原非空） | 仅当由非空变 `null` 时 `+1` | ❌ **禁止恢复旧任务** |
| 飞手接管 / 保护拒执 / 设备断连导致 `DETACHED` | 本轮授权失效 | 撤销时 `+1` | ❌ **禁止恢复** |

### 3.3 急停异步执行与三种真实回执

急停校验通过后必须等待仲裁器完成“撤权 + 取消活跃原语 + 下发 Adapter”，并严格如实返回三种结果：

1. **已撤权且 Adapter 受理尝试执行** → 返回 `ACCEPTED`（物理保护状态仍以遥测确认为准）；
2. **仲裁器或 Adapter 明确拒绝** → 返回 `REJECTED` 与错误原因；
3. **已下发 Adapter 但等待反馈超时** → **严禁伪装成“明确拒绝”**；本机仍须立即完成撤权、停止自主输出、置 `DETACHED` 并报 `CRITICAL`，向调用方返回 `TIMEOUT_UNKNOWN` 提示人工核对遥测。

### 3.4 `motion_token` 根动作令牌与 L1 流式路由

- 主任务发起新离散指令或切换高频流源时，递增生成新的 `motion_token`，调用旧活跃原语的 `cancel()` 与 `adapter.cancel_motion()`（**注意：仅清旧输出，不退出飞控自主模式**）并切换 `active_motion_source`（`Last-Command-Wins`）；
- 活跃原语内部调用下层原语或 Adapter 时沿用同一 `motion_token`，不会自抢占；旧令牌失效后任何残留异步输出自动丢弃；
- **L1 流式路由**：仲裁器收到 `control.stream` 时，按目标模式对应的能力（`control.l1_velocity` / `control.l1_position` / `control.l0_*`）查询当前激活提供者：若为 `primitive` 插件则调用其 `on_stream()`，否则直发 `adapter.send_stream()`，杜绝绕过自定义 L1 控制器。

### 3.5 看门狗、平台无关 `HOLD` 三态确认与异常恢复总表

- **看门狗激活条件**：`armed == true && in_air == true && active_run_id != null && rc_override == false`。
- **触发条件**（单调时钟）：① 地空控制链路超时 `> 2000 ms`；或 ② 活跃流式控制断流 `> 500 ms` / 端到端新鲜度失效。
- **`control_state` 唯一权威来源**：`ACTIVE / HOLDING / DETACHED / IDLE` 由 `MotionArbitrator` 唯一维护；通信层仅负责上报流过期事实，**严禁越权覆写仲裁器已确定的控制状态（尤其是 `DETACHED`）**。
- **`HOLD` 三态确认（平台无关设计）**：显式区分 `SENT → ACCEPTED → CONFIRMED`。**仲裁器不硬编码飞控模式字符串（如 `"HOLD"`）**，而是轮询适配器的平台无关只读属性 **`adapter.in_safe_hold: bool`**（超时 `1 s` 未确认或拒执 → 停止自主输出、置 `DETACHED`、上报 `CRITICAL`）。
- **显式 `resume` 前置条件**：须同时满足 `control_state == "HOLDING"`、`device_connected == true`、`rc_override == false`、`takeover_seen == false`、`armed == true`、`in_safe_hold == true` 且 `(run_id, context_epoch)` 匹配。

| 异常场景（含代理型 Agent） | Agent 状态与动作 | 恢复后能否 `resume` |
| --- | --- | --- |
| 地空断联 `0–2.0 s` | 正常受控 | — |
| 地空断联 `2.0–5.0 s` | 切 `HOLDING` 请求保护悬停，保留 `active_run_id` | ✅ 满足全部条件且无接管时允许 |
| 地空断联 `> 5.0 s` | 保持 `HOLDING` 或 `DETACHED` | 视当前保护态决定 |
| **Agent 在线但设备断连 `> 1.5 s`** | 立即停控、调用会话释放（若可达）、置 `DETACHED` 并报 `CRITICAL` | ❌ 禁止自动恢复旧任务 |
| 遥测冻结或 `echo_age_ms` 超期 | 拦截高频流并保守切 `HOLDING` | ✅ 恢复新鲜后允许显式恢复 |
| 飞手接管 / 控制权丢失 / 已上锁 / 保护拒执 | 置 `DETACHED`、清空 `active_motion_source` 并报 `CRITICAL` | ❌ **禁止恢复** |

---

## 04　进程内 `primitive` 原语插件机制

**大白话**：控制原语（如航点跟踪）直接跑在 Agent 进程里以省掉 IPC 延迟，但它的启动函数 `start()` 必须**在几百毫秒内快速返回**——真正的长时跟踪循环要交给 Agent 托管的后台任务去跑，这样既不会触发启动超时，又能被新指令或急停随时打断。

### 4.1 最小接口契约（快速受理 + 后台托管）

- **`PrimitivePlugin` 逻辑接口**：`capability: str`、`start(cmd, motion_token, ctx) -> bool`（快速返回，禁写死循环）、`cancel()`（百毫秒内清理）、`reset()`；提供 L1 流能力时可选实现 `on_stream(frame, motion_token, ctx) -> bool`。
- **`PrimitiveContext` 逻辑接口**：`is_valid(motion_token) -> bool`、`get_telemetry() -> Sample`、`spawn(motion_token, coro)`（托管后台协程）、`finish(motion_token, status, message)`、`call_primitive(...)`、`send_stream(...)`、`execute_basic(...)`。
- **托管规则**：后台协程抛未捕获异常 → 自动切 `HOLDING`、上报 `PRIMITIVE_FAILED` 并推送 `control.status(FAILED)`；被新指令抢占/急停 → 自动取消旧协程、调 `cancel()` 并推送 `control.status(CANCELLED)`；正常结束未显式 `finish` 时由仲裁器在令牌仍有效的情况下补推终态。
- **空闲态静态激活**：仅在 `active_run_id == null && in_air == false` 时允许切换原语，飞行中拒执 `5001`。
- **进程内隔离边界**：明确单进程协作式异步边界——可隔离未捕获异常、协作取消/异步超时及抢占后的残留输出（依赖 `motion_token`）；**无法强杀阻塞事件循环的纯同步死循环或 C 扩展崩溃**，实验性插件须先通过仿真台架验证。

---

## 05　端侧子进程托管与本机 IPC 权限契约

### 5.1 启停、`ended_runs` 防复活与启动屏障

- **`run.start` 三场景**：集中式仅授予 `active_run_id` 不拉子进程；混合/分布式拉起子进程（收到 `run.running` 前门控禁控）并授予授权；常驻服务仅拉起子进程，**绝不修改 `active_run_id` 或 `context_epoch`**。
- **幂等与 `ended_runs` 边界**：以 `(run_id, host)` 为幂等键；内存维护有界 LRU `ended_runs`（初值 **`128` 条**），拦截同进程生命周期内最近 128 个已结束任务的重放（返 `5002`）。超过 128 个或 Agent 重启后由会话标识与 Ground 对账隔离（不承诺纯内存无限期防重放）。
- **提交前二次复核（防急停竞态）**：异步等待子进程初始化期间若发生急停、`run.stop` 或进入 `ended_runs`，提交前必须复核并**立即终止刚拉起的子进程**，绝不重建已撤销授权。
- **`run.stop` 精准目标限定**：仅当 `target_run_id == active_run_id` 时才撤销主任务授权并递增 `context_epoch`；停止常驻服务或迟到旧任务绝不影响当前主任务。撤权生效后异步执行两阶段回收（`2 s SIGTERM` + `1 s SIGKILL`）。

### 5.2 本机 IPC 权限矩阵

| 进程角色 | 允许的本机 IPC 消息 | 静态禁止 |
| --- | --- | --- |
| `main_task` | `instance.ready`、`run.activated`、`instance.progress`、`peer.msg/ack`、`capability.subscribe/data`、`control.discrete/ack`、`control.status`、`control.stream`、`control.resume`、`telemetry.get/push`、`run.result/ack` | 越权访问他机/未授权 Run |
| `service` | `instance.ready`、`instance.progress`、`capability.publish`、`run.result/ack` | **严禁任何 `control.*` 消息（拒执 `6002`）**；发布标签必须在清单 `provided_capabilities` 内 |

- **异常退出处置**：`service` 异常退出仅清空对应 Latest-Only 缓存、移除能力标签并广播 `CAPABILITY_LOST`，绝不干扰主任务；`main_task` 异常退出立即撤权并请求保护，待确认的 `RunResult` 独立保留支持重连补交。

---

## 06　通用 `DeviceAdapter` 抽象契约与适配器家族

**大白话**：M2 对所有飞控/仿真器只提出一张简洁的“统一遥控器接口”，不管底层是仿真、ROS 1 还是 ROS 2，都得按这张接口汇报状态和执行动作。

### 6.1 统一 `DeviceAdapter` 逻辑契约

| 类别 | 接口 / 属性 | 语义与硬性约束 |
| --- | --- | --- |
| 生命周期 | `connect()` / `disconnect()` | 异步建连与释放；重建底层会话时必须更新遥测 `session_id` |
| 状态属性 | `device_connected: bool`<br />`rc_override: bool`<br />`takeover_seen: bool`<br />`armed: bool` / `in_air: bool`<br />`flight_mode: str`<br />**`in_safe_hold: bool`** | `device_connected` 基于接收端单调时钟（`<= 1500 ms`）；**`in_safe_hold` 屏蔽不同飞控的模式命名差异**，供仲裁器确认保护悬停态 |
| 能力与约束 | `hardware_capabilities: list[str]`<br />`device_profile: DeviceInfo \| None` | 如实上报原生能力标签及可选精简只读约束；**`control.basic` 由 `DeviceAdapter` 原生直供（不作为可停用普通原语插件），其受理后的异步完成监测（如 `takeoff / land` 结合遥测推送 `control.status`）由 Agent 内部仲裁/动作状态跟踪逻辑负责** |
| 遥测采样 | `sample(session: str, seq: int) -> Sample` | 输出统一 `ENU / FLU` 遥测与可选 `flight_health`（未知填 `null`） |
| 离散动作 | `execute(action, params, motion_token) -> ExecResult` | `ExecResult` 含 `accepted: bool`、`error_code?: int`、`message: str`，用于透出底层真实拒执原因 |
| 运动输出取消 | **`cancel_motion() -> None`** | **仅终止当前运动跟踪/归零速度输出，不退出自主控制模式**（防止正常动作抢占时频繁切换飞控模式） |
| 会话释放 | **`release_control() -> None`** | 仅在任务结束、撤权或进入 `DETACHED` 时调用，请求退出自主控制会话 |
| 流式控制 | `send_stream(frame: Stream) -> bool` | **严格同步非阻塞**：绝不在事件循环内等待外部服务 RPC |
| 安全保护 | `emergency_hold() -> bool`<br />`emergency_land() -> bool` | 高优保护入口；需完成停止旧输出、退出自主控制会话并触发保护动作 |

- **坐标与安全隔离铁律**：NED/FRD → ENU/FLU 转换、室内 `local_frame_offset` 偏置、`z_up_m` 不可靠置 `null`、物理限幅、接管与保护态识别，全部必须在 Adapter 内部完成，严禁泄漏至系统总线或上层算法。

### 6.2 首版适配器家族（保持极简）

- **`SimAdapter`（内置仿真适配器）**：轻量三维运动学积分，内置故障注入开关（模拟断连、遥测冻结、飞手接管、保护拒执与超时），支撑全套系统与异常注入测试。
- **`Px4BridgeAdapter`（PX4 真机桥接适配器）**：通过本机独立 ROS 桥接进程隔离运行环境，**同一套适配器逻辑同时兼容 ROS 1（Noetic，优先）与 ROS 2（Humble）**，详细设计见 M2.1。
- **明确不建**：暂不建设独立的 `SimUavAdapter`，形成“内置仿真 → PX4 SITL → 真机”两级简洁验证链。
