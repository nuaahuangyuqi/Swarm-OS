# M4 · 通信与数据系统详细设计方案（v1.2 定稿）

> **模块设计定稿 · M4 v1.2** · 2026-12-28 · **逻辑模块**：`swarm_comm` · **文档状态**：已冻结
> **一句话定位**：M4 是全系统的**“特种快递物流公司”**——不关心飞机怎么飞、也不关心 ROS 是什么版本，只负责把 Ground、Agent 与算法子进程之间的消息**安全、准时、不堵死、不串台、重启能对账**地送达。上游公共数据模型遵循 [M0 · 系统公共数据契约与状态机（v1.3 定稿）](M0-contracts.md)。
> **如何借助 AI 使用本文档**：直接对 AI 说——*“请严格按照本文档的双通道背压规则、五级会话标识、RPC 四态、滑动窗口去重和消息路由表实现通信层，严禁引入 ROS 依赖或数据库。”*

## 00　先看懂：为什么通信层要这么设计？

普通人写多机通信，最容易把所有消息（急停、心跳、20 Hz 位置流、大块协同数据）全塞进一条连接里——结果一发大包，急停就被堵在后面 2 秒过不去；或者网断了一瞬间，重连后把 3 秒前的旧起飞指令又执行了一遍。

M4 用 5 个极简设计解决这些真痛点：

1. **双通道分流（`/ws/control` + `/ws/stream`）**：急停和任务启停走“专线”，高频遥测和速度流走“直播流”（只留最新 1 帧，旧的直接盖掉）。
2. **控制写缓冲（`SO_SNDBUF` 与高低水位）**：不让操作系统内核偷偷吞掉几十条过期数据。
3. **不用对时也能抓旧数据（`echo_age_ms`）**：用接收端自己的秒表减去对方回显的本地等待时长，算出帧龄上界，消除心跳周期误差。
4. **超时就是“生死未知”（RPC 四态）**：发之前断线叫 `NOT_SENT`（安全）；发出去了等超时没回音叫 `TIMEOUT_UNKNOWN`（**严禁换新编号盲目重发**，防止同一动作做两遍）。
5. **纯内存轻量化、零 ROS、零数据库**：外层保留极薄 `Transport` 抽象接口，方便未来按需扩展其他传输后端。

- **M4 明确不做**：零 ROS 1 / ROS 2 依赖；不做去中心化 P2P 组网；不引入 SQLite、Redis 或历史归档回放。Ground 后端采用**单工作进程**纯内存模式。

---

## 01　通信拓扑、传输抽象与身份加密边界

### 1.1 系统通信拓扑

```mermaid
flowchart TD
    UI["操作员浏览器（operator_token）"] <-->|"/ws/ui（5-10Hz 节流 / 事件直推）"| G["Ground 单进程后端"]
    G <-->|"127.0.0.1 本机 IPC（SWARM_LOCAL_TOKEN）"| GP["地面算法子进程（main_task / service）"]
    G <-->|"/ws/control（device_token，link_session_id）"| A1["Agent A（静态 1:1）"]
    G <-->|"/ws/stream（绑定 link_session_id）"| A1
    G <-->|"/ws/control（device_token，link_session_id）"| A2["Agent B（静态 1:1）"]
    G <-->|"/ws/stream（绑定 link_session_id）"| A2
    A1 <-->|"127.0.0.1 本机 IPC（SWARM_LOCAL_TOKEN）"| AP1["端侧算法子进程（main_task / service）"]
    A1 ---|"进程内调用"| PR1["primitive 原语插件"]
    A1 --- AD1["Device Adapter（仿真 / ROS 桥接隔离层）"]
    A2 --- AD2["Device Adapter（仿真 / ROS 桥接隔离层）"]
```

- **单向主动建连**：每台 Agent 仅配置 Ground 地址，主动出站建连，无需固定机载 IP 或配置入站端口。

### 1.2 极薄 `Transport` 抽象与 `RpcResult` 四态

- **`RpcOutcome`**：`"ACCEPTED" | "REJECTED" | "NOT_SENT" | "TIMEOUT_UNKNOWN"`。
- **`RpcResult`**：`outcome: RpcOutcome`、`response: MessageEnvelope | None`、`error_code: int | None`、`message: str`。
- **`Transport` 逻辑接口**：`connect()`、`close()`、`send(envelope, priority)`、`request(envelope, timeout_ms=1500) -> RpcResult`、`subscribe(msg_type, handler)`。

### 1.3 跨节点身份认证与加密边界

| 通信关系 | 最低认证与权限规则 | 加密与安全红线 |
| --- | --- | --- |
| **Ground ↔ Agent** | 每台设备静态配置独立预共享 `device_token`；鉴权通过后才允许绑定 `agent_id` 并顶替旧连接 | 强制由已认证连接锁定 `sender`（忽略伪造自报）；重复 ID 鉴权失败直接拒绝，绝不挤掉合法连接；若同 `(agent_id, device_token)` 在 `10 s` 内出现两个不同 `agent_boot_id` 交替顶替，判 **`DUPLICATE_AGENT_CONFLICT`**，停控并报 `CRITICAL` |
| **浏览器 ↔ Ground** | 操作员令牌 `operator_token` 与 WebSocket `Origin` 来源白名单校验 | 急停不受普通 `active_run_id` 限制，但必须来自已认证且具急停权限的操作员连接 |
| **算法子进程 ↔ 宿主** | 宿主随机生成一次性令牌 `SWARM_LOCAL_TOKEN` | 仅监听 `127.0.0.1` 回环地址，拒绝无令牌或非本机连接 |
| **传输加密** | 本机与隔离仿真内网允许 `ws://` | **室外及共享局域网真机实飞要求启用 `wss://`（TLS 加密）**，严禁明文暴露凭据 |

---

## 02　双通道隔离与 TCP 写缓冲背压治理

| 通道路径 | 承载内容 | 队列与优先级策略 | 断线与过期边界 |
| --- | --- | --- | --- |
| **控制与安全通道**<br />`/ws/control` | 握手、心跳、启停调度、原语激活、`instance.status`、`run.result/ack`、`control.discrete/ack`、**`control.emergency/ack`**、`RELIABLE peer.msg/ack`、`agent.state_sync`、`event.report`、`run.running`、`control.status`、`instance.progress` | 可靠顺序送达；发送端采用 **P0–P3 四级优先级**：<br />  • `P0`：急停及其回执<br />  • `P1`：心跳与关键调度/控制回执<br />  • `P2`：普通调度、离散控制、状态同步、事件、有界 `peer.ack`<br />  • `P3`：`RELIABLE peer.msg`<br />（避免低优消息永久饥饿；注意无法抢占已写入 OS TCP 缓冲的字节） | **Drop-on-Disconnect**：断线瞬间清空待发队列中全部未发出的普通控制指令并立即返回 `NOT_SENT`。**急停绝不跨断联/跨任务自动补发**，无回执报 `TIMEOUT_UNKNOWN` |
| **高频流与尽力协同通道**<br />`/ws/stream` | `agent.telemetry`（10–20 Hz）、`control.stream`（20–50 Hz）、`BEST_EFFORT peer.msg` | 遥测与 L1 流采用 `maxsize = 1` 最新覆盖；`peer.msg` 独立有界队列（`maxsize = 100` 且受字节上限约束） | 叠加下方 4 条背压与新鲜度硬约束 |

### 2.1 高频流写缓冲背压 4 条硬约束

1. **高低水位背压与冷却探针（防永久停发）**：仅当前一次发送未返回或库输出缓冲高于 `high_water_mark` 时进入拥塞跳过态；缓冲回落至 `low_water_mark` 或经过短冷却探测窗（如 `100 ms`）即自动放行一帧试探并刷新耗时，绝不永久死锁停发。
2. **消费端 `drain`、序号拒旧与 `echo_age_ms` 三层新鲜度**：
   - 第一层：校验会话有效且 `control.stream.seq` 按 `(run_id, sender, target_agent_id)` 单调递增；
   - 第二层：校验接收端本地排队时长未超限；
   - 第三层：发送端在**数据原始生成时刻**（严禁推迟到网络发送时刻）用本机单调时钟填入最近收到的 `echo_ping_id` 及本地流逝时长 `echo_age_ms >= 0`；接收端计算帧龄上界：

$$
\text{age\_upper\_ms} = (t_{\text{recv}} - t_{\text{ping\_sent}}) - \text{echo\_age\_ms}
$$

`ping_id` 必须属于当前会话（否则新鲜度未知）；无法证明端到端新鲜时停止交付高频控制处理器，并保守触发 `HOLDING`。<br />3. **流式拥塞超时强制重建**：`/ws/stream` 连续拥塞或单次写阻塞超 `1000 ms` 时，优先强制断开（`abort`，而非排空缓冲的普通 `close`）并重建，同时生成新的本地 `stream_conn_id`，确保旧连接的异步回调绝不污染新连接。<br />4. **双通道逻辑会话绑定**：`/ws/stream` 首帧必须携带当前已认证 `/ws/control` 签发的 `link_session_id`。一旦控制通道重连签发新 ID，Ground 立即强制关闭旧 `stream` 连接。

### 2.2 控制通道背压与 Socket 参数约束

- `/ws/control` 写缓冲达高水位时**暂停发送新的 `P3`（`RELIABLE peer.msg`）**，回落至低水位恢复，保护 `P0` 急停与 `P1` 心跳。
- 独立于写协程持续监测控制连接写阻塞时长；**流通道的 1000 ms 强制重建规则不直接套用于 `/ws/control`**。
- 启用 `TCP_NODELAY`（启动时读取记录生效值）；`SO_SNDBUF` 显式可配置并在启动时记录实际生效值。

---

## 03　五级会话标识与双向重启对账

### 3.1 五级会话与授权上下文标识

| 标识 | 格式与生成时机 | 解决的核心问题 |
| --- | --- | --- |
| `ground_boot_id` | `gboot-<12hex>`；Ground 每次启动生成 | 让 Agent 识别地面站冷启动/重启 |
| `agent_boot_id` | `aboot-<12hex>`；Agent 每次启动生成 | 区分“网络抖动重连”与“Agent 进程重启” |
| `link_session_id` | `link-<12hex>`；每次 `/ws/control` 认证握手签发 | 锁定配对的 `/ws/stream`，旧流立即失效 |
| `context_epoch` | `int`（初始 `1`）；Agent 在本启动周期内维护 | 隔离同连接下不同任务授权时期，阻断跨任务滞留旧指令 |
| `session_id` | 沿用 M0 遥测快照；底层设备会话每次重建更新 | 隔离重启后的 `sample_seq` 归 1 |

**`context_epoch` 递增与防回滚规则**：

- 启动为 `1` → 授权任务 R1 升为 `2`（重复 `run.start(R1)` 保持 `2`）→ 停止或急停撤销 R1 升为 `3`（重复 `run.stop(R1)` 保持 `3`）→ 授权 R2 升为 `4`；
- 普通网络重连、常驻服务启停、空闲态急停或重复急停，**均不递增** `context_epoch`；
- `agent.hello`、`agent.state_sync`、`run.start_ack`、`run.stop_ack` 必须携带 `context_epoch`；Ground 在同一 `agent_boot_id` 下**仅允许单调推进**，防止迟到旧回执回滚版本号。

### 3.2 握手报文与双向重启对账流程

- **`agent.hello`（Agent → Ground）**：`agent_id`、`device_token`、`device_id`、`source_type`、`device_type`、`adapter_type`、`agent_boot_id`、`last_ground_boot_id?`、`hardware_capabilities`、`installed_packages`、`effective_capabilities`、`control_state`、`active_run_id`、`context_epoch`、`active_motion_source`、`device_connected`、`running_instances`、`clock_offset_ms?`。
  - `running_instances` 单项：`{run_id, kind: "main_task" | "service", package_id, version, status, state_seq}`。`SUCCEEDED / FAILED / STOPPED` 末态不计入存活残余实例，对账确认或超 `60 s` 或启动新任务后清理（未确认的 `RunResult` 独立保留）。
- **`ground.hello_ack`（Ground → Agent）**：`accepted`、`ground_boot_id`、`link_session_id`、`reconcile_action ("KEEP_AND_SYNC" | "REVOKE_AND_STOP")`、`expected_run_id`、`server_time_ms`、`heartbeat_interval_ms`（默认 `500`）、`reason?`。

```mermaid
flowchart TD
    S["收到 /ws/control 握手（agent.hello）"] --> AUTH{"device_token 鉴权通过?"}
    AUTH -->|"否"| DENY["拒绝（不挤掉现有合法连接）"]
    AUTH -->|"是"| DUP{"10s 内不同 boot_id 交替顶替?"}
    DUP -->|"是"| CONF["判 DUPLICATE_AGENT_CONFLICT，禁控并报 CRITICAL"]
    DUP -->|"否"| T["签发新 link_session_id，关闭同 agent_id 旧 control 与旧 stream"]
    T --> HIST{"Ground 有该设备历史记录?"}
    HIST -->|"无，且无旧任务"| NEW["首次注册"]
    HIST -->|"无，且带旧任务"| GR["Ground 冷启动对账：常驻服务重新登记；主任务 REVOKE_AND_STOP 并标 RECONCILING"]
    HIST -->|"有，且 boot_id 不同"| R1["Agent 重启：仅重置该机遥测 session_id 与水位；REVOKE_AND_STOP"]
    HIST -->|"有，且 boot_id 相同"| C["普通网络重连：同步 running_instances"]
    C --> D{"核对任务参与资格与本地活跃主任务"}
    D -->|"非参与者 + 无旧任务"| IDLE["KEEP_AND_SYNC，空闲上线"]
    D -->|"存在不匹配的旧主任务"| K2["REVOKE_AND_STOP，清旧授权并标 RECONCILING"]
    D -->|"参与者 + 任务匹配"| K1["KEEP_AND_SYNC，按上报 control_state 同步"]
    D -->|"参与者 + 本地已无授权/实例"| LOST_AUTH["不自动重授权：按 FAIL-FAST 或 DETACHED 处置"]
```

- **Ground 冷启动对账原则**：以 Ground 历史记录为主、`last_ground_boot_id` 为辅；旧主任务一律不盲恢复，下发 `REVOKE_AND_STOP` 并置 `RECONCILING`；仍在运行的独立常驻服务经摘要核验后自动重新登记（**摘要来源规则**：`running_instances` 保持精简字段不重复冗余哈希；Ground 按 `(package_id, version)` 关联同一次 `agent.hello` 上报并缓存在当前会话内的 `installed_packages`，核验其 `manifest_hash` 与 `component_hashes` 一致性，未命中或不一致则拒绝重新登记，严禁仅凭包名恢复）；保活心跳每 `500 ms` 双向发 `sys.ping / sys.pong`，断线退避 `0.5s → 1s → 2s → 4s`（封顶 `4s`）。

---

## 04　RPC 四态、多机独立 `cmd_seq` 与三层联合幂等

### 4.1 RPC 四态与超时处置铁律

| `outcome` | 精确含义 | 调用方处置规则 |
| --- | --- | --- |
| `ACCEPTED` | 执行端明确受理并尝试执行 | 若为控制动作，继续监听 `control.status` 等待执行终态 |
| `REJECTED` | 执行端明确拒绝（带 `error_code` 与可选 `reason`） | 按错误码处理，不盲重试 |
| `NOT_SENT` | 发送前确认断线或被 Drop-on-Disconnect 丢弃 | **保证未到达执行端**，可安全告知用户未发出 |
| `TIMEOUT_UNKNOWN` | 已写入传输层但超 `rpc_timeout_ms`（控制默认 `1500 ms`）未收到回执 | **严禁换用新 `cmd_id` 盲目重试！** 须先查状态同步/遥测确认实况，或发送显式安全覆盖动作 |

### 4.2 多机独立 `cmd_seq` 与三层联合幂等（适用于 `control.discrete`）

- **`cmd_seq` 作用域**：严格细化为 **`(run_id, sender, target_agent_id)`**，发送端计数与接收端水位分别管理。单台 Agent 重启只重置它自己的水位，绝不影响发往另一台飞机的序号。同作用域内不同 `cmd_id` 复用同一 `cmd_seq` 直接拒执 `6005`。
- **三层联合校验**（按每个活跃 `run_id` 隔离维护；**载荷指纹仅覆盖业务语义字段 `(run_id, capability, action, params)`**，排除 `timestamp_ms` 与宿主自增序号；**本机 IPC 与地空控制共享同一幂等与排队超时语义**）：
  1. **处理中表（`in_flight_cmds`）**：同 `cmd_id` 且载荷一致则合并等待原回执；载荷不一致报 `1001`；
  2. **已完成 LRU 缓存（容量 128 条）**：同 `cmd_id` 且载荷一致原样返回历史回执；载荷不一致报 `1001`；
  3. **严格递增水位**：前两步未命中时，要求同作用域内 **`cmd_seq > last_accepted_seq`（严格大于，相等也拒执 `6005`）**。

### 4.3 统一控制指令 5 步校验顺序与 `6005` 结构化原因

`收到消息 → 连接及启动身份校验 → scope / run_id / context_epoch 校验 → 三层幂等与序号校验 → 本地单调时钟排队 ttl_ms 校验 → 入队后执行前二次复核 (run_id, context_epoch) → 业务处理`

- **单条非法控制载荷隔离原则**：当能够识别消息信封、请求 ID 与来源时，单条控制载荷校验失败必须独立返回 `REJECTED (1001 INVALID_SCHEMA)` 并保留请求关联关系，**绝不得导致控制连接异常断开或影响心跳及其他任务**。

| `error_code` | `reason` | 含义 |
| --- | --- | --- |
| `6005` | `CONTEXT_EPOCH_MISMATCH` | 授权上下文已变化 |
| `6005` | `STALE_SEQUENCE` | 序号过期或冲突 |
| `6005` | `TTL_EXPIRED` | 接收端本地排队超时 |

> **严格字段兼容规则**：由于线协议启用 `extra="forbid"`，新增可选字段（如 `reason`、`flight_health`）时，新接收端必须允许缺省；向可能未升级的旧接收端发送时必须省略新增字段（连值为 `null` 的键也不能发）。

---

## 05　完整 `msg_type` 路由总表与本机 IPC

全系统并发 RPC 统一通过 `MessageEnvelope.reply_to == 原请求 msg_id` 配对。

### 5.1 线协议消息总表

| 通道 | `msg_type` | 方向 / 模式 | 关键语义与默认超时 |
| --- | --- | --- | --- |
| `/ws/control` | `agent.hello` / `ground.hello_ack` | 握手 | `device_token` 鉴权，签发 `link_session_id` 与对账动作 |
| `/ws/control` | `sys.ping` / `sys.pong` | 双向（`500 ms`） | 带 `ping_id`，顺带估算展示用 `rtt_ms` 与 `clock_offset_ms` |
| `/ws/control` | `run.start` / `run.start_ack` | Ground → Agent（RPC `5000 ms`） | 按 `(run_id, host)` 幂等；`ended_runs`（`128` 条）拦截已终止任务重放返 `5002` |
| `/ws/control` | `run.activate` / `run.activate_ack` | Ground → Agent（RPC `3000 ms`） | 混合/分布式全员 `READY` 后并发下发，携带 `run_id / context_epoch` |
| `/ws/control` | `run.running` | Ground → Agent（单向通知） | Ground 建完路由并切 `RUNNING` 后下发，正式放行业务逻辑 |
| `/ws/control` | `run.stop` / `run.stop_ack` | Ground → Agent（RPC `3500 ms`） | 对不存在或已停止任务幂等返回 |
| `/ws/control` | `primitive.activate` / `primitive.activate_ack` | Ground → Agent（RPC） | 仅允许在空闲态激活/停用原语，飞行中拒执 `5001` |
| `/ws/control` | `instance.status` | Agent → Ground（单向可靠） | 带递增 `state_seq`，Ground 仅接收更大序号 |
| `/ws/control` | `instance.progress` | Agent → Ground（单向通知） | 携带 `stage / progress? / message / updated_at_ms`，Ground 内存 Latest-Only |
| `/ws/control` | `control.status` | Agent → Ground（单向通知） | 携带 `cmd_id / run_id / status / error_code? / message`；迟到 `RUNNING` 不得覆盖终态 |
| `/ws/control` | `run.result` / `run.result_ack` | Agent → Ground（RPC） | 回执 `STORED \| EXPIRED`；旧任务过期结果严禁写入新任务 |
| `/ws/control` | `control.discrete` / `control.ack` | Ground → Agent（RPC `1500 ms`） | `ttl=1000 ms`，必须携带 `context_epoch`；断线 Drop-on-Disconnect |
| `/ws/control` | `control.emergency` / `control.emergency_ack` | Ground → Agent（`P0` 置顶） | 强绑定 `link_session_id / expected_boot_id / context_epoch / emergency_seq / scope ("TASK"\|"DEVICE")`，严禁省略 `run_id` 隐式跨任务，严禁自动重放 |
| `/ws/control` | `agent.state_sync` / `event.report` | Agent → Ground（可靠） | 全量精简快照（变化即推、`1 Hz` 兜底）与系统事件 |
| `/ws/control` | `peer.msg`（`RELIABLE`） / `peer.ack` | 双向中转（RPC） | 端到端交付至目标算法收件箱后由目标 SDK 回 `peer.ack` |
| `/ws/stream` | `agent.telemetry` | Agent → Ground（10–20 Hz） | `maxsize=1`、写缓冲水位、含 `echo_age_ms` |
| `/ws/stream` | `control.stream` | Ground → Agent（20–50 Hz） | `maxsize=1`、递增 `seq`、携带 `context_epoch` 与 `echo_age_ms` |
| `/ws/stream` | `peer.msg`（`BEST_EFFORT`） | 双向中转 | 独立有界队列 `maxsize=100` |

### 5.2 `run.start` 三场景语义表

| 任务类型 | 是否拉起端侧算法子进程 | 是否授予/覆盖 `active_run_id` 与递增 `context_epoch` |
| --- | --- | --- |
| 集中式主任务（`kind="main_task"`，仅地面组件） | 否 | 是 |
| 混合式 / 分布式主任务（`kind="main_task"`，含端侧组件） | 是（放行前保持门控禁控） | 是 |
| 独立常驻服务（`kind="service"`，`component_role="agent"`） | 是 | **否（严禁覆写主任务授权）** |

### 5.3 本机子进程 IPC 规范（`127.0.0.1`）

- 采用回环地址 WebSocket + 宿主启动时随机注入的一次性 `SWARM_LOCAL_TOKEN`；
- 涵盖：`instance.ready`、`run.activated`、`instance.progress`、`control.status`、`control.discrete / ack`、`control.stream`、`control.resume`（地空总线映射为 `control.discrete (control.basic:resume)`）、`telemetry.get / push`、`run.result / ack`、`peer.msg / ack`、`capability.publish / subscribe / data`；
- **静态越权拦截**：`kind="service"` 严禁发送任何 `control.*` 消息（拒执 `6002`），且发布标签必须位于其清单 `provided_capabilities` 内。

---

## 06　三向分级协同交付与无线带宽预算

### 6.1 `BEST_EFFORT` 与 `RELIABLE` 分级交付

`PeerMessagePayload = {topic: str, data: dict, delivery: "BEST_EFFORT" | "RELIABLE", peer_seq?: int}`。

- **`BEST_EFFORT`**：走 `/ws/stream`，单播与广播均允许覆盖或丢弃，适合周期状态共享。
- **`RELIABLE`**：走 `/ws/control`，承诺端到端交付至目标算法子进程接收队列并由目标回发 `peer.ack`；目标未就绪或队列满时**严禁宿主代为提前确认**（返 `REJECTED`）。
  - 可靠广播由发送端拆分为多个独立可靠单播并发发送，向上返回 `dict[str, RpcResult]`。
  - 单次等待 `1500 ms`，**单连接最多自动重传 `1` 次**（保持原 `msg_id`、`peer_seq` 与载荷）；明确拒绝不重传；再次超时返回 `TIMEOUT_UNKNOWN`；Run 结束或跨连接禁止补发。

### 6.2 `RELIABLE peer.msg` 接收滑动窗口去重（初值 `W = 256`）

作用域为 `(run_id, origin, target)`，`peer_seq` 从 `1` 递增。设窗口内最大已接收序号为 `M`：

| 条件 | 处理方式 |
| --- | --- |
| `seq <= M - W` | 拒绝（超出窗口） |
| `M - W < seq <= M` 且未接收 | 允许乱序补交 |
| 窗口内已接收且 `msg_id` 与载荷指纹一致 | 幂等回发已有 `peer.ack`（不重复入队） |
| 窗口内已接收但 `msg_id` 或载荷指纹冲突 | 拒绝（`1001`） |
| `M < seq <= M + W` | 正常推进窗口 |
| `seq > M + W` | 拒绝异常跳号，不推进窗口 |

> **两条铁律**：① **只有成功入队到目标消费队列后才允许推进窗口**（队列满拒收绝不提前推进水位）；② 去重表仅存 `msg_id`、`peer_seq`、载荷指纹与确认态，不长期保存完整载荷。

### 6.3 广播中转两步校验与独立预算（参考初值）

1. 先校验 `run_id` 处于 `STARTING` 或 `RUNNING` 且 `sender ∈ {"ground"} ∪ Run.participants`；
2. 再分流：若 `target == "broadcast"`，展开为其余**实际运行着本 Run 算法进程的合法宿主**逐一投递；否则校验 `target` 在允许集合内。

| 限制项 | 参考初值 | 作用 |
| --- | --- | --- |
| `RELIABLE` 单包上限 / 单节点预算 | `8 KiB` / `10 msg/s` 且 `32 KiB/s` | 防大包挤占 `/ws/control` 急停与心跳 |
| `BEST_EFFORT` 单包上限 / 单节点预算 | `64 KiB` / `50 msg/s` 且 `256 KiB/s` | 防高配节点打满共享 Wi-Fi |
| Ground 全局中转总预算 | `1 MiB/s`（按扇出实际字节计费） | 防多机广播放大雪崩 |
| 协同队列双重有界 | `100` 条 且 `512 KiB` | 防小内存机载电脑 OOM |

---

## 07　纯内存实时数据系统与浏览器推送

- **4 个纯内存容器（零数据库）**：`agents`（设备状态）、`current_main_run`（保留当前或最近一次主任务结果与图层，下次启动覆盖）、`active_services`（活跃常驻服务）、`recent_events`（环形上限 `500` 条）。
- **`/ws/ui` 实时推送**：经 `operator_token` 与 `Origin` 校验后建立；建连立即推全量 `ui.snapshot`；高频遥测按 `5–10 Hz`（`100–200 ms`）合并节流推送；状态跃迁、失联、急停与系统事件零延迟直推；慢观察端队列满（`128` 条）或写超时（`0.5 s`）立即强制踢出，避免拖垮主系统。
- **本机滚动日志**：按大小滚动（`10 MB × 5`），统一携带 `[run_id][agent_id][cmd_id]` 前缀；**严禁打印明文 `device_token` 或 `SWARM_LOCAL_TOKEN`**。

---

## 附录 A　跨模块线协议与本机 IPC 完整字段级接口规格

> **通用约束**：以下所有线协议消息均封装在 M0 `MessageEnvelope`（含 `schema_version`、`msg_id`、`reply_to`、`msg_type`、`timestamp_ms`、`sender`、`target`、`run_id`、`payload`）内；下文表格只展开 `payload` 字段。严格遵守 M0 5.1 节\*\*“可选字段缺失 vs 显式 `null`”\*\*规则；禁止出现表中未定义的额外字段。

### A.1　握手与保活

#### 1. `agent.hello` / `ground.hello_ack`

- **请求 `agent.hello`**：

| 字段 | 类型 | 必填 | 默认值 / 约束 |
| --- | --- | --- | --- |
| `agent_id` | `str` | ✅ | 正则 `^agt-[a-z0-9_-]{2,24}$` |
| `device_token` | `str` | ✅ | 预共享凭据（禁打印日志） |
| `device_id` | `str` | ✅ | 静态物理/虚拟设备元数据 |
| `source_type` | `"sim" \| "real"` | ✅ | 虚实隔离标识 |
| `device_type` | `str` | ❌ | 默认 `"uav"` |
| `adapter_type` | `str` | ✅ | 开放字符串（如 `"sim"` / `"px4_bridge"`） |
| `agent_boot_id` | `str` | ✅ | `aboot-<12hex>` |
| `last_ground_boot_id` | `str \| None` | ❌ | 默认 `null` |
| `hardware_capabilities` | `list[str]` | ✅ | 原生能力标签 |
| `installed_packages` | `list[InstalledPackageSummary]` | ✅ | 本地预装包摘要列表 |
| `effective_capabilities` | `list[str]` | ✅ | 当前有效能力标签 |
| `control_state` | `"IDLE" \| "ACTIVE" \| "HOLDING" \| "DETACHED"` | ✅ | 当前本机控制状态 |
| `active_run_id` | `str \| None` | ✅ | 无活跃主任务时显式传 `null` |
| `context_epoch` | `int` | ✅ | `>= 1` |
| `active_motion_source` | `str \| None` | ✅ | 无活跃控制源时显式传 `null` |
| `device_connected` | `bool` | ✅ | 底层设备连接状态 |
| `running_instances` | `list[dict]` | ✅ | 单项 `{run_id, kind, package_id, version, status, state_seq}` |
| `clock_offset_ms` | `int \| None` | ❌ | 默认 `null`（仅监控展示） |

- **响应 `ground.hello_ack`**：

| 字段 | 类型 | 必填 | 默认值 / 约束 |
| --- | --- | --- | --- |
| `accepted` | `bool` | ✅ | 鉴权与冲突检查是否通过 |
| `ground_boot_id` | `str` | ✅ | `gboot-<12hex>` |
| `link_session_id` | `str` | ✅ | `link-<12hex>`（拒绝时仍可为空串或新签发值，仅 `accepted=true` 生效） |
| `reconcile_action` | `"KEEP_AND_SYNC" \| "REVOKE_AND_STOP"` | ✅ | 权威对账动作 |
| `expected_run_id` | `str \| None` | ✅ | 无期望任务时显式 `null` |
| `server_time_ms` | `int` | ✅ | Ground UTC 毫秒 |
| `heartbeat_interval_ms` | `int` | ❌ | 默认 `500` |
| `reason` | `str \| None` | ❌ | 默认 `null`（拒绝时填原因，如 `"AUTH_FAILED"` / `"DUPLICATE_AGENT_CONFLICT"`） |

- **正常示例（`ground.hello_ack`）**：

```json
{
  "accepted": true,
  "ground_boot_id": "gboot-8f1a2b3c4d5e",
  "link_session_id": "link-112233445566",
  "reconcile_action": "KEEP_AND_SYNC",
  "expected_run_id": null,
  "server_time_ms": 1766894400123,
  "heartbeat_interval_ms": 500
}
```

- **异常示例（鉴权失败）**：

```json
{
  "accepted": false,
  "ground_boot_id": "gboot-8f1a2b3c4d5e",
  "link_session_id": "",
  "reconcile_action": "REVOKE_AND_STOP",
  "expected_run_id": null,
  "server_time_ms": 1766894400125,
  "heartbeat_interval_ms": 500,
  "reason": "AUTH_FAILED"
}
```

#### 2. `sys.ping` / `sys.pong`

| 消息 | 字段 | 类型 | 必填 | 默认值 / 约束 |
| --- | --- | --- | --- | --- |
| `sys.ping` | `ping_id` / `sender_mono_ms` | `str` / `int` | ✅ | 单调时钟毫秒 |
| `sys.pong` | `ping_id` / `sender_mono_ms` / `server_time_ms` | `str` / `int` / `int \| None` | 前两项 ✅，`server_time_ms` ❌ | 默认 `null` |

---

### A.2　任务调度与全局启动屏障

#### 3. `run.start` / `run.start_ack`（超时 `5000 ms`）

- **请求 `run.start`**：

| 字段 | 类型 | 必填 | 默认值 / 说明 |
| --- | --- | --- | --- |
| `run_id` | `str` | ✅ | `run-<YYYYMMDD-HHMMSS>-<4hex>` |
| `kind` | `"main_task" \| "service"` | ✅ | 独立运行类型 |
| `package_id` | `str` | ✅ | 目标包 ID |
| `version` | `str` | ✅ | 锁定包版本 |
| `manifest_hash` | `str` | ✅ | `"sha256:<16hex>"` |
| `component_hashes` | `dict[str, str]` | ✅ | 键为 `"ground"` / `"agent"`，值为 `"sha256:<16hex>"` |
| `component_role` | `"agent" \| None` | ❌ | 默认 `null`（集中式主任务省略或 `null`；端侧主任务或常驻服务必须为 `"agent"`） |
| `grant_control` | `bool` | ✅ | 主任务为 `true`；常驻服务**必须为 `false`** |
| `enu_origin` | `ENUOrigin \| None` | ❌ | 默认 `null`（室外 `WGS84` 主任务提供，室内/服务为 `null`） |
| `inputs` | `RunInputs \| None` | ❌ | 默认 `null`（常驻服务可省略或传 `spatial.type="none"`） |
| `peers` | `list[str]` | ❌ | 默认 `[]`（可通信对端宿主列表，不含自身） |
| `participants` | `list[str]` | ❌ | 默认 `[]`（本次运行全部参与设备 `agent_id` 列表，与不含自身且可能含 `"ground"` 的 `peers` 区分，供端侧注入 `SWARM_PARTICIPANTS`） |
| `capabilities` | `dict[str, list[str]]` | ❌ | 默认 `{}`（启动时刻各参与设备初始 `effective_capabilities` 快照，供注入 `SWARM_CAPABILITIES`） |
| `device_profiles` | `dict[str, DeviceInfo]` | ❌ | 默认 `{}`（各参与设备精简只读信息快照，供注入 `SWARM_DEVICE_PROFILES`） |

> **兼容性提示**：以上三个可选上下文快照字段（`participants` / `capabilities` / `device_profiles`）面向旧版接收端时遵循 M0 5.1 节跨版本新增可选字段规则，须省略未升级对端不认识的键。

- **响应 `run.start_ack`**：

| 字段 | 类型 | 必填 | 默认值 / 说明 |
| --- | --- | --- | --- |
| `run_id` | `str` | ✅ | 对应请求 `run_id` |
| `status` | `"READY" \| "REJECTED"` | ✅ | 受理并完成初始化后返回 `READY` |
| `context_epoch` | `int` | ✅ | `>= 1`（授权生效后的当前版本号） |
| `instance_status` | `"STARTING" \| None` | ❌ | 默认 `null`（拉起了端侧子进程时返回 `"STARTING"`） |
| `error_code` | `int \| None` | ❌ | `REJECTED` 时**必填**；`READY` 时省略或 `null` |
| `message` | `str` | ❌ | 默认 `""` |

- **正常示例（混合式端侧 `READY`）**：

```json
{
  "run_id": "run-20261228-113000-a3f2",
  "status": "READY",
  "context_epoch": 2,
  "instance_status": "STARTING",
  "message": ""
}
```

- **异常示例（已停止任务重放拒绝 `5002`）**：

```json
{
  "run_id": "run-20261228-110000-0011",
  "status": "REJECTED",
  "context_epoch": 3,
  "error_code": 5002,
  "message": "RUN_NOT_ACTIVE: run already ended"
}
```

#### 4. `run.activate` / `run.activate_ack`（超时 `3000 ms`）

| 方向 | 字段 | 类型 | 必填 | 默认值 / 约束 |
| --- | --- | --- | --- | --- |
| 请求 | `run_id` / `context_epoch` | `str` / `int` | ✅ | `context_epoch >= 1` |
| 响应 | `run_id` | `str` | ✅ | 对应请求 `run_id` |
| 响应 | `status` | `"ACTIVATED" \| "REJECTED"` | ✅ | 同一活跃上下文重复收到幂等返回 `"ACTIVATED"` |
| 响应 | `error_code` / `reason` / `message` | `int \| None` / `str \| None` / `str` | ❌ | 拒收时填 `error_code`（如 `5002` / `6005`） |

- **正常示例**：`{"run_id": "run-20261228-113000-a3f2", "status": "ACTIVATED", "message": ""}`
- **异常示例**：`{"run_id": "run-20261228-113000-a3f2", "status": "REJECTED", "error_code": 6005, "reason": "CONTEXT_EPOCH_MISMATCH", "message": "epoch mismatch"}`

#### 5. `run.running`（单向放行通知，无 ACK）

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `run_id` | `str` | ✅ | 目标主任务 ID |
| `context_epoch` | `int` | ✅ | `>= 1`，须匹配当前授权上下文，否则丢弃 |
| `started_at_ms` | `int` | ✅ | Ground 切入 `RUNNING` 的 UTC 毫秒时间戳 |

- **规则**：重复收到幂等忽略；任务已进入终态或 `context_epoch` 不匹配时直接丢弃，绝不误放行。
- **示例**：`{"run_id": "run-20261228-113000-a3f2", "context_epoch": 2, "started_at_ms": 1766894401200}`

#### 6. `run.stop` / `run.stop_ack`（超时 `3500 ms`）

| 方向 | 字段 | 类型 | 必填 | 默认值 / 约束 |
| --- | --- | --- | --- | --- |
| 请求 | `run_id` | `str` | ✅ | 待停止任务 ID |
| 请求 | `reason` / `force_after_ms` | `str` / `int` | ❌ | 默认 `""` / `2000`（`SIGTERM` 等待窗口） |
| 响应 | `run_id` / `status` / `context_epoch` | `str` / `"STOPPED" \| "NOT_FOUND" \| "FAILED"` / `int` | ✅ | 重复停止或不存在均幂等成功 |
| 响应 | `final_instance_status` / `message` | `str \| None` / `str` | ❌ | 默认 `null` / `""` |

- **正常示例**：`{"run_id": "run-20261228-113000-a3f2", "status": "STOPPED", "context_epoch": 3, "final_instance_status": "STOPPED", "message": ""}`
- **异常/幂等示例（任务不存在或已清理）**：`{"run_id": "run-20261228-100000-dead", "status": "NOT_FOUND", "context_epoch": 3, "message": "already stopped"}`

#### 7. `primitive.activate` / `primitive.activate_ack`

| 方向 | 字段 | 类型 | 必填 | 默认值 / 约束 |
| --- | --- | --- | --- | --- |
| 请求 | `capability` / `package_id` / `version` / `enabled` | `str` / `str` / `str` / `bool` | ✅ | 仅空闲态允许 |
| 响应 | `status` / `effective_capabilities` | `"ACCEPTED" \| "REJECTED"` / `list[str]` | ✅ | 更新后的有效能力集 |
| 响应 | `error_code` / `message` | `int \| None` / `str` | ❌ | 飞行中或有活跃任务返 `5001` |

- **正常示例**：`{"status": "ACCEPTED", "effective_capabilities": ["control.basic", "control.l2_waypoint", "telemetry.pose"], "message": ""}`
- **异常示例**：`{"status": "REJECTED", "effective_capabilities": ["control.basic", "telemetry.pose"], "error_code": 5001, "message": "agent busy or airborne"}`

---

### A.3　控制指令与执行状态

#### 8. `control.discrete` / `control.ack`（超时 `1500 ms`）

- **请求 `control.discrete`**：`context_epoch: int`（必填 `>=1`）、`cmd_id: str`（必填 `cmd-<12hex>`）、`cmd_seq: int`（必填 `>=1`）、`ttl_ms: int`（可选，默认 `1000`）、`run_id: str`（必填）、`capability: str`（必填）、`action: str`（必填）、`params: dict`（可选，默认 `{}`）、`timestamp_ms: int`（必填）。
- **响应 `control.ack`**：`cmd_id: str`（必填）、`status: "ACCEPTED" | "REJECTED"`（必填）、`error_code: int | None`（可选，默认 `null`）、`reason: RejectReason | None`（可选，默认 `null`；旧接收端省略）、`message: str`（可选，默认 `""`）、`timestamp_ms: int`（必填）。
- **正常示例**：`{"cmd_id": "cmd-010203040506", "status": "ACCEPTED", "message": "", "timestamp_ms": 1766894402000}`
- **异常示例**：`{"cmd_id": "cmd-010203040507", "status": "REJECTED", "error_code": 6005, "reason": "CONTEXT_EPOCH_MISMATCH", "message": "stale context epoch", "timestamp_ms": 1766894402010}`

#### 9. `control.emergency` / `control.emergency_ack`（`P0` 置顶）

- **请求 `control.emergency`**：`scope: "TASK" | "DEVICE"`（必填）、`context_epoch: int`（必填）、`cmd_id: str`（必填）、`action: "hold" | "land"`（必填）、`link_session_id: str`（必填）、`expected_boot_id: str`（必填）、`emergency_seq: int`（必填 `>0`）、`ttl_ms: int`（可选，默认 `1000`）、`target_run_id: str | None`（`scope="TASK"` 时**必填**，`DEVICE` 时 `null` 或省略）、`reason: str | None`（可选，默认 `null`）。
- **响应 `control.emergency_ack`**：同 `control.ack` 结构。
- **正常示例（`DEVICE` 级急停请求）**：`{"scope": "DEVICE", "context_epoch": 2, "cmd_id": "cmd-emg000000001", "action": "hold", "link_session_id": "link-112233445566", "expected_boot_id": "aboot-aabbccddeeff", "emergency_seq": 1, "ttl_ms": 1000, "reason": "operator_stop"}`
- **异常示例（任务级上下文不匹配）**：`{"cmd_id": "cmd-emg000000002", "status": "REJECTED", "error_code": 6005, "reason": "CONTEXT_EPOCH_MISMATCH", "message": "context epoch changed", "timestamp_ms": 1766894403000}`

#### 10. `control.status`（单向执行状态通知）

| 字段 | 类型 | 必填 | 默认值 / 规则 |
| --- | --- | --- | --- |
| `cmd_id` | `str` | ✅ | 对应 `control.discrete` 的 `cmd_id` |
| `run_id` | `str` | ✅ | 所属任务 ID |
| `status` | `"RUNNING" \| "SUCCEEDED" \| "FAILED" \| "CANCELLED"` | ✅ | 终态不可逆；允许重复推送相同状态，消费端幂等去重 |
| `error_code` | `int \| None` | ❌ | 默认 `null`（`FAILED` 时建议填统一错误码） |
| `message` | `str` | ❌ | 默认 `""` |
| `updated_at_ms` | `int` | ✅ | 状态更新 UTC 毫秒 |

- **正常示例（完成）**：`{"cmd_id": "cmd-010203040506", "run_id": "run-20261228-113000-a3f2", "status": "SUCCEEDED", "message": "reached target altitude 2.0m", "updated_at_ms": 1766894406500}`
- **异常示例（失败）**：`{"cmd_id": "cmd-010203040506", "run_id": "run-20261228-113000-a3f2", "status": "FAILED", "error_code": 2003, "message": "takeoff timeout", "updated_at_ms": 1766894420000}`

#### 11. `control.stream`（高频单向，无 ACK）

- **字段**：`context_epoch: int`（必填）、`run_id: str`（必填）、`seq: int`（必填递增）、`mode: "velocity" | "position" | "l0_raw"`（必填）、`frame: "ENU" | "BODY_FLU"`（必填）、`z_mode: "REL_HOME" | "SWARM_ENU"`（可选，默认 `"REL_HOME"`，仅 `position` 使用）、`timestamp_ms: int`（必填）、`payload: dict`（必填）、`echo_ping_id: str | None`（可选）、`echo_age_ms: int | None`（可选）。
- **`velocity` 示例**：`{"context_epoch": 2, "run_id": "run-20261228-113000-a3f2", "seq": 42, "mode": "velocity", "frame": "BODY_FLU", "timestamp_ms": 1766894407000, "payload": {"vx_mps": 0.8, "vy_mps": 0.0, "vz_mps": 0.0, "yaw_rate_radps": 0.0}}`

---

### A.4　状态、进度、结果、协同与事件

#### 12. `instance.status` 与 `instance.progress`

- **`instance.status`**：`run_id`（必填）、`host`（必填）、`component_role: "ground"|"agent"`（必填）、`status`（必填 7 态）、`state_seq: int`（必填递增）、`updated_at_ms: int`（必填）、`message: str | None`（可选默认 `null`）。
- **`instance.progress`**：

| 字段 | 类型 | 必填 | 默认值 / 约束 |
| --- | --- | --- | --- |
| `run_id` / `host` | `str` / `Host` | ✅ | 所属任务与报告宿主 |
| `stage` | `str` | ✅ | 非空阶段名（如 `"dispatching"` / `"patrolling"`） |
| `progress` | `float \| None` | ❌ | 默认 `null`；**非空时严格约束 `[0.0, 1.0]`，越界拒收报 `1001`** |
| `message` | `str` | ❌ | 默认 `""` |
| `updated_at_ms` | `int` | ✅ | UTC 毫秒（Ground 按宿主 Latest-Only 覆盖） |

- **正常示例**：`{"run_id": "run-20261228-113000-a3f2", "host": "ground", "stage": "patrolling", "progress": 0.5, "message": "已完成 1/2", "updated_at_ms": 1766894412000}`
- **非法示例说明**：`progress: 1.5` 或 `progress: -0.1` 违反 `[0.0, 1.0]` 约束，接收端直接丢弃并记 `1001 INVALID_SCHEMA`。

#### 13. `agent.state_sync`、`agent.telemetry` 与 `event.report`

- **`agent.state_sync`**：`context_epoch`、`control_state`、`active_run_id`、`active_motion_source`、`device_connected`、`effective_capabilities`、`running_instances`、`state_seq`（全必填）。
- **`agent.telemetry`**：完整复用 M0 `TelemetrySnapshot`（`Sample`）字段表；`flight_health` 未知项必须填 `null`（不得填 `false`）。
- **`event.report`**：完整复用 M0 `SystemEvent`（`event_id`、`timestamp_ms`、`severity`、`source`、`run_id?`、`code`、`title`、`detail?`）。

#### 14. `run.result` / `run.result_ack`

- **请求**：`run_id: str`（必填）、`host: Host`（必填）、`result: RunResult`（必填）。
- **响应**：`run_id: str`（必填）、`host: Host`（必填）、`status: "STORED" | "EXPIRED"`（必填）。
- **正常示例**：`{"run_id": "run-20261228-113000-a3f2", "host": "agt-uav01", "status": "STORED"}`
- **异常示例（过期任务迟到结果）**：`{"run_id": "run-20261228-100000-old1", "host": "agt-uav01", "status": "EXPIRED"}`

#### 15. `peer.msg` / `peer.ack`

- **请求 `peer.msg`**：`topic: str`（必填非空）、`data: dict`（必填 JSON 对象）、`delivery: "BEST_EFFORT" | "RELIABLE"`（可选默认 `"BEST_EFFORT"`）、`peer_seq: int | None`（`RELIABLE` 必填 `>=1`，`BEST_EFFORT` 省略或 `null`）。
- **响应 `peer.ack`（仅 `RELIABLE`）**：`msg_id: str`（必填）、`peer_seq: int`（必填）、`status: "ACCEPTED" | "REJECTED"`（必填）、`reason: str | None`（可选，拒收时填 `"full" | "offline" | "window_exceeded" | "conflict"`）。
- **正常示例**：`{"msg_id": "msg-aabbccddeeff", "peer_seq": 1, "status": "ACCEPTED"}`
- **异常示例（队满拒收，不推进滑动窗口）**：`{"msg_id": "msg-aabbccddeeff", "peer_seq": 2, "status": "REJECTED", "reason": "full"}`

---

### A.5　本机 IPC 专有消息精简字段表

| `msg_type` | 方向 | 必填字段 | 可选字段（默认值） |
| --- | --- | --- | --- |
| `instance.ready` | 子进程 → 宿主 | `run_id`、`host` | `message`（`""`） |
| `run.activated` | 宿主 → 子进程 | `run_id` | `context_epoch`（`null`；**端侧 Agent 宿主必填，Ground 宿主省略或 `null`**，因多机各设备的授权版本由 Ground 内部按目标机独立维护并代填，地面算法 SDK 不直接管理）、`started_at_ms`（`null`） |
| `control.resume` | 主任务 → 宿主 | `cmd_id`、`run_id` | `target`（本机）、`ttl_ms`（`1000`） |
| `telemetry.get` | 主任务 → 宿主 | `run_id` | `target`（`null`，Ground 端必填） |
| `telemetry.push` | 宿主 → 主任务 | 完整 `Sample` 载荷 | — |
| `capability.publish` | 服务 → 宿主 | `tag`、`value: dict` | `updated_at_ms`（宿主补齐） |
| `capability.subscribe` | 主任务 → 宿主 | `tag` | — |
| `capability.data` | 宿主 → 主任务 | `tag`、`value: dict`、`updated_at_ms` | — |
| `event.push` | 宿主 → 算法子进程 | 完整 `SystemEvent` 载荷（复用 M0） | 实时传递 `CAPABILITY_LOST` 与参与设备状态变更 `PARTICIPANT_STATE_CHANGED`（`detail` 含 `{agent_id, status: "ACTIVE"\|"HOLDING"\|"LOST"\|"DETACHED", reason?}`），用于写入 `sdk.events` 并唤醒挂起的 `wait_done()` |
