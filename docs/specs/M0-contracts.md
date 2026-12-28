# M0 · 系统公共数据契约与状态机（v1.3 定稿）

> **模块设计定稿 · M0 v1.3** · 2026-12-28 · **逻辑模块**：`swarm_common` · **文档状态**：已冻结
> **一句话定位**：M0 是全系统的**“普通话词典 + 交通法规”**——地面站（Ground）、设备代理（Agent）、算法包、仿真器和真机适配器都必须共用同一套字段名、坐标系、状态机和错误码。M0 仅包含纯数据定义与规则，**零 ROS 依赖、零网络 I/O 依赖**。
> **如何借助 AI 使用本文档**：直接对 AI 说——*“请严格按照本文档的数据契约、字段约束、状态机真值表与错误码实现公共数据模块，并编写边界校验单元测试；不要引入任何 ROS 或网络通信依赖。”*

## 00　先看懂：为什么要有 M0？

把整个无人集群操作系统想象成一支**跨国联合飞行队**：A 机说 ROS 1（Noetic），B 机说 ROS 2（Humble），地面站是纯 Python Web 后端，算法同学写的是普通 Python 脚本。

如果大家各起各的名字——A 机把高度叫 `alt`，B 机叫 `z`，地面站把“失联”叫 `offline`、设备代理却叫 `disconnected`——联调时就会天天猜字段、写一堆互相打架的转换逻辑。

M0 只做一件事：**把全系统共享的“纯数据与规则”唯一地写死在一处**。

- **M0 负责定义**：全局唯一标识（Global ID）规则、室内外坐标系与三套高度基准、分层能力标签与可插拔原语栈、算法包清单（`manifest.yaml`）与双哈希一致性规则、核心运行时数据对象（含无人机可选健康结构 `FlightHealth`）、P1–P6 确定性生命周期状态机、断联保护四步闭环、双层控制状态语义、逻辑消息信封及 21 个统一错误码。
- **M0 明确不包含**：
  - 不依赖任何 ROS（`rospy` / `rclpy`）或飞控驱动库（如 MAVSDK）；
  - 不涉及网络传输协议与消息路由（由 M4 定义）；
  - 不涉及特定飞控型号的内部参数（如 Offboard 切换条件、服务超时，由 M2.1 定义）；
  - 不涉及地面站内部并发锁实现或前端界面样式（由 M1 定义）。

---

## 01　全局标识与静态身份规范（Global IDs）

**大白话**：每架飞机、每个算法包、每次飞行任务、每条指令都要有一张“身份证”，而且名字要**带可读前缀**——外场出问题翻日志时，一眼就能分清哪个是设备、哪个是任务、哪个是告警，不用对着一串无意义的随机字符发呆。

| 标识字段 | 格式规则 / 正则 / 示例 | 由谁在何时生成 | 职责与寻址规则 |
| --- | --- | --- | --- |
| 地面宿主标识 | 固定常量 `"ground"` | 系统内置常量 | 作为地面组件槽位 `host` 与消息路由源/目标 |
| `agent_id` | `^agt-[a-z0-9_-]{2,24}$`<br />如 `agt-uav01`、`agt-sim01` | Agent 本地静态配置写死 | **全系统设备寻址、任务选机、消息路由唯一主键** |
| `device_id`、`source_type` | `dev-<name>`、`"real" \| "sim"`<br />如 `dev-px4-01` | Agent 本地静态配置写死 | 仅作虚实隔离展示与物理机身身份核对，**不参与路由** |
| `device_type` | 开放字符串，默认 `"uav"`<br />典型值 `"uav" \| "ugv" \| "radar" \| "sensor"` | Agent 本地静态配置写死 | 标识设备品类，支撑分层 SDK 与异构扩展 |
| `adapter_type` | 开放字符串<br />典型值 `"sim" \| "px4_bridge" \| "ros1" \| "ros2" \| "mavlink" \| "tello"` | Agent 本地静态配置写死 | 决定 Agent 加载哪类设备适配器（新增设备类型无需修改 M0） |
| `package_id` | `pkg.<domain>.<name>`<br />如 `pkg.patrol.dual_area`、`pkg.builtin.l2_waypoint` | 算法作者在 `manifest.yaml` 声明 | 点分包名防冲突；与 `version`、`manifest_hash`、`component_hashes` 联合唯一标识包版本 |
| `run_id` | `run-<YYYYMMDD-HHMMSS>-<4位hex>`<br />如 `run-20261228-113000-a3f2` | **仅 Ground** 在预检通过正式创建 `Run` 时生成 | 全局运行唯一主键；同时作为 Agent 端 `active_run_id` 唯一授权令牌 |
| `instances` / `participants` 键名 | `Run.instances` 以宿主 `host`（`"ground"` 或 `agent_id`）索引；`Run.participants` 以 `agent_id` 索引 | 由 `Run` 结构确定性派生 | **不另行生成随机 `instance_id`**；需展示全局键时按 `"{run_id}:{host}"` 拼接 |
| `cmd_id` / `msg_id` / `event_id` | `cmd-<12hex>` / `msg-<12hex>` / `evt-<12hex>` | **发送方本地生成** | 支持断联状态下离线生成告警事件与指令回执配对 |

---

## 02　空间参考系、三套高度基准与单调时钟铁律

### 2.1 室外 `WGS84` 与室内 `LOCAL_ENU` 双参考系

**大白话**：最容易让无人机飞错地方的三个坑是——经纬度写反（`[lon, lat]` vs `[lat, lon]`）、角度和弧度混用、各飞各的“地面 0 米”。M0 用三条铁律一次堵死：

1. **显式键值坐标（严禁裸二元数组 `[x, y]`）**：
   - 室外 `WGS84`：必须写 `{"lat_deg": 39.9, "lon_deg": 116.4}`（十进制度 `deg`，`lat ∈ [-90, 90]`，`lon ∈ [-180, 180]`）；
   - 室内 `LOCAL_ENU`：必须写 `{"x_e_m": 1.5, "y_n_m": -2.0}`（米 `m`，禁止 `NaN` / `Inf`）。
2. **统一右手定则局部系 `ENU`（东-北-天）与机体系 `BODY_FLU`（前-左-上）**：
   - 飞控底层的 `NED`（北-东-地）/ `FRD`（前-右-下）到 `ENU` / `FLU` 的坐标轴与符号转换，**必须在设备适配层内部一次性完成**，严禁泄漏到系统总线或算法 SDK。
   - M0 不耦合 ROS 坐标系命名；ROS 局部系与集群 `ENU` / `BODY_FLU` 的具体映射规则由 M2.1 定义。
3. **统一国际单位制**：
   - 距离 `m`、线速度 `m/s`、角度 `rad`、角速度 `rad/s`；
   - ENU 偏航角 `yaw_rad`：**正东为 `0`，逆时针向北为 `+π/2`**，取值范围 `[-π, π]`（仅经纬度使用 `deg`）。

**多机公共水平原点对齐规则**：

- **室外 `WGS84`**：`Run` 启动时锁定公共原点 `enu_origin = {lat_deg, lon_deg, alt_amsl_m?}`（优先取场景预设基准点；未预设时由 Ground 自动取首架就绪参与设备的当前位置）。所有水平米制坐标 `(x_e_m, y_n_m)` 相对该原点换算。
- **室内 `LOCAL_ENU`**：全场地共享统一原点 `(0, 0, 0)`；Agent 静态配置支持可选初始位姿偏置 `LocalFrameOffset = {dx_m: 0, dy_m: 0, dz_m: 0, dyaw_rad: 0}`（全局动捕默认全 `0`，独立 VIO 按初始摆放位置标定）。

### 2.2 三套高度基准分工表

**大白话**：两架飞机分别从坡顶和坡底起飞，都说自己“相对起飞点高 5 米”，其实空中已经差了 10 米。因此 M0 显式区分三种高度：

| 字段名 | 类型与参考基准 | 用途与缺失处理 |
| --- | --- | --- |
| `rel_alt_m` | `float`（相对本机解锁起飞点 Home，向上为正） | **默认单机控高基准**，避免普通 GPS 海拔漂移引发钻地风险 |
| `z_up_m` | `float \| None`（相对集群公共原点 `enu_origin` 垂直高度，向上为正） | **多机三维编队、避碰与协同相对观测基准**；仅在仿真、动捕、RTK 固定解或已标定起飞高差时填充。普通单点 GPS 必须置 `null`。若请求 `z_mode="SWARM_ENU"` 而 `z_up_m` 为 `null`，**直接拒执并返回 `1003`** |
| `alt_amsl_m` | `float \| None`（平均海平面海拔高） | 仅作地理展示参考，**不得直接用于低空控高** |

### 2.3 单调时钟铁律与三态连接/新鲜度判定

**大白话**：两台电脑的北京时间只要差 3 秒，用“现在时间减去对方发来的时间”算超时就会全错。所以**所有超时、断联、看门狗判断，一律只看接收端自己的秒表（单调时钟 `monotonic_ms`），严禁跨机比对墙钟**。

| 状态字段 | 判定主体与默认阈值（可配置） | 系统含义与准入约束 |
| --- | --- | --- |
| `agent_online: bool` | Ground 距上次收到该 Agent 有效心跳/报文 `<= 5000 ms` | 仅反映 **Ground ↔ Agent 网络链路**存活 |
| `device_connected: bool` | Agent 距上次收到飞控/桥接/仿真器有效状态 `<= 1500 ms` 且底层会话正常 | 反映 **Agent ↔ 底层设备**连接正常 |
| `telemetry_freshness: "FRESH" \| "STALE"` | 仅当 `agent_online` 与 `device_connected` 均为 `true`，且**同一 `session_id` 内**源端递增序号 `sample_seq` 严格推进（无冻结、无重复/乱序旧帧）、Ground 距上次收到新采样帧 `< 1500 ms` 时为 `"FRESH"`，否则一律 `"STALE"` | 新任务启动预检要求三者同时就绪（`true`、`true`、`"FRESH"`） |
| 受控飞行看门狗超时 | 地空心跳默认 `2000 ms`；活跃流式控制断流默认 `500 ms`（Agent 单调时钟） | 受控空中态触发 `HOLDING` 悬停保护 |

> 传输字段 `timestamp_ms: int`（UTC 毫秒）仅用于展示与日志；`clock_offset_ms: int \| None` 仅预留监测，**首版不要求跨机 NTP/PTP 强时钟同步**。

---

## 03　分层能力标签与可插拔原语栈

**大白话**：不同无人机本事不一样，有的只会“起飞/悬停/降落”，有的能吃速度指令，有的装了识别相机。M0 用**扁平两段式标签**（如 `telemetry.pose`、`control.l2_waypoint`、`vision.target_detect`）表达“我有什么本事”，简单好懂又方便扩展。

```mermaid
flowchart TD
    L3["L3 主任务包（main_task：如双机巡检 / 协同搜索）"]
    L2["L2 机动原语插件（primitive：航点跟踪 / 自定义返航）"]
    L1["L1 控制原语插件（primitive：速度或位置控制器 / 或 Adapter 直供）"]
    SVC["独立常驻服务（service：感知/识别，严禁声明 control.*）"]
    AD["Device Adapter 硬件适配底座（真实接口 + HOLD / LAND 安全底线）"]

    L3 -->|"按 capability 调用"| L2
    L2 -->|"调用 L1 速度或位置原语"| L1
    L3 -.->|"也可直接调用 L1 或 control.basic"| L1
    L3 -.->|"订阅观测结果（标签即订阅键名）"| SVC
    L1 -->|"下发原生速度/位置/姿态/角速率"| AD
```

### 3.1 能力标签字典规范（正则 `^[a-z][a-z0-9_]*\.[a-z][a-z0-9_]*$`）

| 能力域前缀 | 核心内置 / 典型标签 | 提供方与权限规则 |
| --- | --- | --- |
| `telemetry.*` | `telemetry.pose`、`telemetry.battery` | Device Adapter 如实上报的基础遥测能力 |
| `sensor.*` | `sensor.camera_rgb`、`sensor.camera_depth`、`sensor.lidar` | Device Adapter 按硬件实际挂载上报 |
| **`control.*`（保留前缀）** | 底座：`control.basic`（仅含 `arm / disarm / takeoff / land / hold / resume`，**不含返航 RTL**）、`control.l0_attitude`、`control.l0_rate_thrust`<br />可插拔原语：`control.l1_velocity`、`control.l1_position`、`control.l2_waypoint`、以及扩展 `control.rtl`、`control.trajectory` | **安全审计与授权守门前缀**。`control.basic` 与 L0 由 Adapter 按实提供；L1/L2 及扩展原语可由 `primitive` 插件提供（若飞控原生支持，Adapter 也可直供 `control.l1_*`） |
| 开放感知 / 计算域 | 如 `vision.target_detect`、`mapping.elevation` | 由 `service` 常驻服务提供，**严禁使用 `control.*` 前缀**；标签名兼任本地观测发布/订阅键名 |

### 3.2 有效能力聚合与轻量化边界

- **有效能力聚合公式**：<br />`effective_capabilities = hardware_capabilities ∪ 本机 RUNNING service 的 provided_capabilities ∪ 本机已激活 primitive 的 provided_capabilities`
- **单提供者互斥**：同一台 Agent 上，任意 `control.*` 标签在同一时刻**至多有 1 个激活提供者**，冲突必须拒收报错。
- **首版 `primitive` 三条轻量化约束**：
  1. 默认由 Agent 宿主**进程内直接加载（In-Process）**，不建独立 `Run` 和跨进程 IPC；
  2. 仅在**空闲态（无活跃主任务且未在空中）静态激活**，不支持飞行中途热替换控制器；
  3. 严禁阻塞 Agent 核心通信/看门狗/急停主循环，抛错或协作超时立即撤销运动输出权。

> **无内置默认返航（RTL）原则**：平台与 Adapter 不硬编码返航路线，需要返航的任务可以自行编写 `control.rtl` 原语包。平台级急停底线仅保留 `emergency.hold` 与 `emergency.land`。

---

## 04　统一算法包清单契约（`manifest.yaml`）与双哈希算法

**大白话**：每个算法包都要带一张标准“说明书” `manifest.yaml`。为了防止“同学改了代码忘了升版本号，导致 A 机跑新版、B 机跑旧版”，系统自动算两个“指纹”（哈希）：一个是**说明书指纹** `manifest_hash`，一个是**按组件源码指纹** `component_hashes`。

### 4.1 三种包角色（`kind`）对比表

| `kind` 取值 | 典型示例 | `spatial_type` 约束 | `control.*` 权限规则 | 运行与并发形态 |
| --- | --- | --- | --- | --- |
| `"main_task"` | 双机区域巡检、协同搜索 | `none \| point \| polyline \| polygon` | 可在 `required_capabilities` 声明所需控制能力 | 独立 `Run`，**全局单主任务互斥（冲突 `5001`）**；`decision_mode` 必填 |
| `"service"` | 目标识别、建图服务 | 固定 `"none"` | **严禁在 `required` 或 `provided` 中出现任何 `control.*`** | 独立 `Run`，支持多服务并存；无运动控制权；主任务结束不被误停 |
| `"primitive"` | L1 速度控制器、L2 航点跟踪、自定义返航 | 固定 `"none"` | 可依赖下层 `control.*`，在 `provided` 暴露上层 `control.*` | 首版 Agent 进程内加载（不建独立 `Run`）；仅在主任务调用时受托透传授权 |

### 4.2 双哈希精确计算规则

1. **`manifest_hash`（清单一致性）**：
   - 将解析校验后的标准契约字典转为紧凑规范 JSON（键按字典序排序、无多余空格、`ensure_ascii=False`、UTF-8 编码）；
   - 计算 SHA-256 并取前 16 位十六进制，格式：`"sha256:<16hex>"`（免疫注释、缩进与换行符差异）。
2. **`component_hashes`（按组件源码一致性，键为 `"ground"` 或 `"agent"`）**：
   - 仅针对声明了对应组件的节点计算，兼容 Ground 与 Agent 按组件分别预部署；
   - 收集该组件入口模块及清单声明的共享 `.py` 源码文件（若为并列单文件入口如地面与端侧各一个独立文件，则互不包含以免互相污染摘要），排除缓存与虚拟环境目录，校验所有路径均在包根目录内；
   - 按相对 POSIX 路径排序，统一把 `\r\n` 归一化为 `\n`，将相对路径（UTF-8）+ 零字节分隔符 + 8 字节大端文件长度 + 文件内容依次送入 SHA-256；
   - 取前 16 位十六进制，格式：`"sha256:<16hex>"`。

### 4.3 标准 `manifest.yaml` 样例

```yaml
manifest_version: "1.0"
package_id: "pkg.patrol.dual_area"
name: "双机协同区域巡检"
version: "0.1.0"
kind: "main_task"
decision_mode: "hybrid"        # "centralized" | "hybrid" | "distributed"

inputs:
  spatial_type: "polygon"      # "none" | "point" | "polyline" | "polygon"
  default_params:
    altitude_rel_m: 10.0
    speed_mps: 2.0

components:                    # ground 与 agent 至少声明其一
  ground:
    entrypoint: "ground.main:main"
  agent:
    entrypoint: "agent.main:main"
    required_capabilities:
      - "telemetry.pose"
      - "control.basic"
      - "control.l2_waypoint"
      - "vision.target_detect"
    provided_capabilities: []
```

---

## 05　核心数据对象 Schema 与显式未知态

### 5.1 严格字段校验基类与兼容性铁律

所有跨进程、跨网络通信对象必须启用**严格模式与禁止未知字段**约束：

- 类型严格匹配（不做隐式字符串/数字/布尔强转）；
- 禁止出现未定义的额外字段（`extra="forbid"`）。

**可选字段缺失 vs 显式 `null` 通用契约**：

| 字段类别 | 省略该键 | 显式传入 `null` |
| --- | --- | --- |
| **必填字段（类型不含 `null`）** | ❌ 拒绝（`1001`） | ❌ 拒绝（`1001`） |
| **必填字段（类型显式允许 `null`）** | ❌ 拒绝（`1001`） | ✅ 合法 |
| **可选字段（默认值为 `null`）** | ✅ 合法，按 `null` 解析 | ✅ 合法，与省略完全等价（同版本内） |
| **可选字段（默认值为非空，如 `""` / `[]` / `1000`）** | ✅ 合法，取声明默认值 | ❌ 拒绝（`1001`，类型不符） |
| **跨版本新增可选字段（对端可能为旧版）** | ✅ 必须省略该键 | ❌ **禁止发送 `null`**（旧版 `extra="forbid"` 会拒收整条消息） |

> **兼容性铁律**：由于禁止未知字段，**旧版本接收端只要看到一个不认识的新增字段（哪怕值是 `null`），都会拒绝整条消息**。因此新增可选字段（如 `reason`、`flight_health`）时，新接收端必须允许缺省，发送端面向可能未升级的旧接收端时必须省略该字段。

### 5.2 六大核心对象全景表

| 核心对象 | 回答的核心问题 | 典型数量（双机巡检） |
| --- | --- | --- |
| `PackageManifest` | 跑什么算法？需要什么能力？ | 1 个主任务 + 可选服务/原语 |
| `AgentState` | 这台设备代理与底层设备现在什么状态？ | 2 个（`agt-uav01`、`agt-uav02`） |
| `Run` | 当前是哪一次任务运行？ | 1 个（唯一 `run_id`） |
| `InstanceSlot`（内嵌 `Run.instances`） | 算法进程分别在哪些机器上跑？ | 集中式 1 个 / 混合式 3 个 / 分布式 2 个 |
| `RunParticipant`（内嵌 `Run.participants`） | 哪些无人机参与了任务、各自受控状态如何？ | 始终为 2 个 |
| `RunResult`（内嵌 `Run.result`） | 本次任务业务上算不算成功？ | 1 个主汇总 + 按宿主 `node_results` |

### 5.3 `AgentState` 与 `TelemetrySnapshot`（线上载荷 `Sample`）

**`AgentState` 字段表**：

| 分组 | 字段名 | 类型 / 约束 | 语义说明 |
| --- | --- | --- | --- |
| 身份与包 | `agent_id`、`device_id` | `str` | 全局主键与物理/虚拟设备元数据 |
| 身份与包 | `source_type` | `"real" \| "sim"` | 虚实隔离标识 |
| 身份与包 | `device_type` | `str`（默认 `"uav"`） | 设备品类标识（如 `"uav" \| "ugv" \| "radar" \| "sensor"`） |
| 身份与包 | `adapter_type` | `str`（开放字符串） | 适配器类型（如 `"sim" \| "px4_bridge" \| "ros1" \| "ros2" \| "mavlink" \| "tello"`） |
| 身份与包 | `local_frame_offset` | `LocalFrameOffset \| None` | 室内无 GPS 场景可选场地坐标对齐偏置 |
| 身份与包 | `hardware_capabilities` | `list[Capability]` | 硬件原生能力标签 |
| 身份与包 | `installed_packages` | `list[InstalledPackageSummary]` | 本地预装包摘要（含 `package_id`、`version`、`manifest_hash`、`component_hashes`、`kind`、`is_builtin`、`active_as_primitive`、`components`、`provided_capabilities`） |
| 三态连接 | `agent_online` / `device_connected` / `telemetry_freshness` | `bool` / `bool` / `"FRESH" \| "STALE"` | 详见 2.3 节 |
| 控制归属 | `control_state` | `"IDLE" \| "ACTIVE" \| "HOLDING" \| "DETACHED"` | Agent 权威上报（消除 2–5s 短断联状态空白） |
| 控制归属 | `active_run_id` / `context_epoch` / `active_motion_source` | `str \| None` / `int >= 1` / `str \| None` | 当前授权任务 ID、授权上下文版本号、当前驱动控制源 |
| 能力与时钟 | `effective_capabilities` / `clock_offset_ms` | `list[Capability]` / `int \| None` | 聚合后有效能力与预留时钟偏移 |
| 遥测 | `telemetry` | `TelemetrySnapshot \| None` | 最新一帧快照 |

**`TelemetrySnapshot`（线上复用 `Sample`）字段表**：

| 字段名 | 类型与约束 | 语义说明 |
| --- | --- | --- |
| `session_id` / `sample_seq` | `str` / `int >= 1` | 每次底层会话重建更新 `session_id`；同会话内单调递增 |
| `lat_deg` / `lon_deg` | `float \| None` | WGS84 经纬度（`deg`）；室内无 GPS 允许 `null` |
| `rel_alt_m` | `float` | 相对本机起飞点 Home 的高度（`m`） |
| `z_up_m` / `alt_amsl_m` | `float \| None` | 相对公共原点高度 / 平均海平面海拔（`m`） |
| `enu_pose` | `{x_e_m, y_n_m, z_rel_m, z_up_m, yaw_rad} \| None` | 局部 ENU 位姿（不可靠分量置 `null`） |
| `enu_vel` | `{vx_e_mps, vy_n_mps, vz_u_mps}` | 局部 ENU 线速度（`m/s`） |
| `armed` / `in_air` / `rc_override` | `bool` | 解锁状态、空中状态、物理遥控器人工接管标志 |
| `flight_mode` | `str` | 飞控当前原始模式字符串（如 `"OFFBOARD"`、`"HOLD"`、`"POSCTL"`） |
| `battery_percent` | `float \| None`（`[0, 100]`） | 剩余电量百分比 |
| `updated_at_ms` | `int` | 遥测采集时间戳（UTC ms，仅展示） |
| `echo_ping_id` / `echo_age_ms` | `str \| None` / `int \| None` | 端到端新鲜度回显字段（见 M4） |
| `flight_health` | `FlightHealth \| None = None` | 无人机专属可选健康扩展对象（非无人机设备填 `null`） |

### 5.4 `FlightHealth` 无人机健康扩展与五态有效性规则

**大白话**：飞控还没报告健康状态时，如果程序偷懒把 `failsafe` 填成 `False`，操作员就会误以为“飞控肯定没问题”。`FlightHealth` 把无人机专属状态收成独立可选对象，**不确定就填 `null`（未知），绝不填 `False` 假装健康**。

| 字段名 | 类型与约束 | 含义说明 |
| --- | --- | --- |
| `flight_phase` | `"ground" \| "taking_off" \| "airborne" \| "landing" \| "" \| None` | 细粒度飞行阶段（用于精确判断起飞/降落完成） |
| `landed` | `bool \| None` | 是否已确认安全落地 |
| `offboard` | `bool \| None` | 是否处于外部自主控制模式 |
| `armable` | `bool \| None` | 飞控是否满足解锁前健康检查 |
| `failsafe` | `bool \| None` | 是否处于飞控保护态（底层无法获取时**必须**为 `null`） |
| `local_position_ok` | `bool \| None` | 局部定位估计是否有效 |
| `global_position_ok` | `bool \| None` | 全局定位（GPS）是否有效 |
| `home_position_ok` | `bool \| None` | Home 点是否已建立 |

**五态有效性统一约定**：

| 真实情况 | 表达方式 | 严禁做法 |
| --- | --- | --- |
| 数据有效且为真 | `true` | — |
| 数据有效且为假 | `false` | — |
| 飞控尚未报告 / 当前驱动不支持（未知） | `null` | **严禁填 `false` 冒充健康** |
| 设备不是无人机（不支持整组字段） | `flight_health: null` | 填一堆无意义的假 `false` |
| 数据超时过期（陈旧） | 外层 `telemetry_freshness = "STALE"` 或 `device_connected = false` | 用新时间戳掩盖冻结旧帧 |

### 5.5 轻量协作与展示对象

- **`ActionStatus`（动作执行状态）**：`cmd_id: str`、`status: "RUNNING" \| "SUCCEEDED" \| "FAILED" \| "CANCELLED"`、`error_code: int \| None = None`、`message: str = ""`。
  - **两条公共不变式**：① **允许重复推送**：执行端可重复推送同一 `cmd_id` 的相同 `ActionStatus`，消费端按 `cmd_id` 幂等去重；② **终态不可逆**：一旦某 `cmd_id` 进入终态（`SUCCEEDED` / `FAILED` / `CANCELLED`），后续任何迟到的 `RUNNING` 或其他状态更新一律忽略，绝不覆盖既有终态。
- **`InstanceProgress`（算法进度快照）**：`run_id: str`、`host: Host`、`stage: str`、`progress: float \| None`（`[0.0, 1.0]`）、`message: str = ""`、`updated_at_ms: int`。
- **`DeviceInfo`（面向算法的精简只读设备信息）**：`agent_id`、`device_type`、`source_type`、`adapter_type`、`max_speed_mps: float \| None = None`、`takeoff_alt_range_m: [float, float] \| None = None`。

> **克制原则**：不把飞控内部超时、Offboard 切换参数、导航容差等底层细节塞进 M0 公共设备模型；物理安全限幅由各机型适配器内部兜底，仅按需向算法暴露真正用于任务决策的极少数约束。

### 5.6 `Run` 及其内嵌对象

- **`Run`**：`run_id`、`package_id`、`version`、`manifest_hash`、`component_hashes`、`kind ("main_task" | "service")`、`decision_mode`（主任务必填）、`enu_origin`（室内为 `null`）、`inputs (RunInputs)`、`status (RunStatus)`、`has_data_gap: bool`（发生过 `LOST` 后**单向永久锁存为 `true`**）、`instances: dict[Host, InstanceSlot]`、`participants: dict[AgentID, RunParticipant]`、`result: RunResult \| None`、`node_results: dict[Host, RunResult]`、`created_at_ms`、`ended_at_ms`。
- **`InstanceSlot`**：`host`、`component_role ("ground" | "agent")`、`status ("STARTING" | "RUNNING" | "STOPPING" | "SUCCEEDED" | "FAILED" | "STOPPED" | "LOST")`、`updated_at_ms`、`state_seq`、`message`。其中 `STARTING / RUNNING / STOPPING` 为存活/未回收活跃态。
- **`RunParticipant`**：`agent_id`、`status ("ACTIVE" | "HOLDING" | "LOST" | "DETACHED")`、`has_data_gap`、`silent_duration_ms`、`message`。
- **`RunInputs`**：`spatial: {frame: "WGS84"|"LOCAL_ENU", type: "none"|"point"|"polyline"|"polygon", points: list[dict]}`、`params: dict`（合法 JSON 对象）。点数约束：`none=0`、`point=1`、`polyline>=2`、`polygon>=3` 且首尾不重复。
- **`RunResult`**：`business_success: bool \| None`（**平台绝不自动推断补 `true`**）、`reported_by`、`summary`、`metrics: dict[str, int|float|str|bool]`（必须扁平）、`overlays: list[MapOverlay]`。
- **`SystemEvent`**：`event_id`、`timestamp_ms`、`severity ("INFO" | "WARN" | "ERROR" | "CRITICAL")`、`source`、`run_id?`、`code`、`title`、`detail?`。

---

## 06　确定性生命周期状态机（P1–P6）与断联四步闭环

### 6.1 `RunStatus` 7 态迁移图

```mermaid
stateDiagram-v2
    [*] --> STARTING
    STARTING --> RUNNING: "全部必需节点 READY 且完成放行"
    STARTING --> FAILED: "任一节点启动/放行失败或超时"
    STARTING --> STOPPING: "P1 操作员在启动期取消"
    RUNNING --> STOPPING: "P1 操作员停止或急停"
    RUNNING --> FAILED: "P2 进程崩溃 或 P3 全部设备不可用"
    RUNNING --> DEGRADED: "P4 在线进程完成但部分设备异常"
    RUNNING --> SUCCEEDED: "P5 全部进程完成且全部设备 ACTIVE"
    STOPPING --> STOPPED: "2s SIGTERM + 1s SIGKILL（LOST 等 3s）"
```

### 6.2 P1–P6 唯一终态判定优先级表

仅 `main_task` 在 `STARTING / RUNNING / STOPPING` 三态持有全局 `5001` 互斥锁，进入任意终态瞬间释放锁并通知在线参与 Agent 撤销授权。

| 优先级 | 判定条件 | 平台确定性动作 | 目标 `Run.status` |
| --- | --- | --- | --- |
| **P1（最高）** | 操作员在 `STARTING` 或 `RUNNING` 主动停止或急停（即使全部设备已失联也优先响应） | 两阶段限时回收：在线进程先发 `SIGTERM` 等 `2000 ms`，未退则 `SIGKILL`（限 `1000 ms`）；`LOST` 节点最多等 `3000 ms` | `STOPPED` |
| **P2** | 任一必需 `InstanceSlot` 失败（`FAILED`） | **Fail-Fast**：立即回收其余进程并清空授权（需容忍单机业务异常请在算法内捕获） | `FAILED` |
| **P3** | 全部 `participants` 均为 `LOST` 且从最后一台掉线起持续 `>= 15.0 s`；或全部为 `DETACHED`；或在线进程结束瞬间无在线 `ACTIVE / HOLDING` 设备 | 回收地面进程，释放互斥锁 | `FAILED` |
| **P4** | 在线 `InstanceSlot` 全部 `SUCCEEDED`，但部分参与设备仍处于 `LOST / DETACHED / HOLDING` | 保留真实异常状态（严禁篡改为 `STOPPED`），释放锁 | `DEGRADED` |
| **P5** | 全部 `InstanceSlot` 均 `SUCCEEDED` 且全部参与设备均在线且处于 `ACTIVE` | 正常收尾释放锁（若曾发生失联仍保留 `has_data_gap=true`） | `SUCCEEDED` |
| **P6（默认）** | 其他运行场景（包括部分设备失联但仍有在线可用设备且未结束） | 继续运行；若发生过 `LOST` 单向锁存 `has_data_gap=true` | `RUNNING` |

> **常驻服务崩溃规则**：`kind="service"` 未收到停止指令却异常退出时，仅将自身 `Run` 标为 `FAILED`、移除能力并广播 `CAPABILITY_LOST`；**绝不强杀正在运行的主任务**。

### 6.3 断联保护四步闭环（通信自动恢复 / 运动控制显式恢复）

```mermaid
flowchart TD
    A["正常运行（ACTIVE）"] -->|"断联或流中断满 2.0s"| B["Agent 切入 HOLDING 并请求保护悬停"]
    B -->|"拒执或未确认保护态"| F["停止自主输出，置 DETACHED + CRITICAL 告警"]
    B -->|"2~5s 短断联恢复"| G["Ground 按上报 control_state 同步为 HOLDING"]
    B -->|"断联满 5.0s"| C["Ground 标 LOST，永久锁存 has_data_gap=true"]
    C -->|"恢复心跳对账"| D{"原 Run 仍 RUNNING 且无接管/保护/上锁?"}
    D -->|"否"| E["清理旧授权与残余进程（DETACHED）"]
    D -->|"是"| G
    G -->|"算法调用 resume 或操作员确认"| A
```

1. **断联满 `2.0 s`（Agent 看门狗）**：切入 `HOLDING`（保留 `active_run_id` 但拦截所有运动下发），请求保护悬停。显式区分保护三态：**`SENT`（已发出）→ `ACCEPTED`（底层已受理）→ `CONFIRMED`（遥测确认进入安全悬停态）**。若拒执或超时未确认，立即停控置 `DETACHED` 并报 `CRITICAL`。
2. **2–5 s 短断联恢复**：Ground 依据心跳中 Agent 权威上报的 `control_state=="HOLDING"` 同步 `RunParticipant.status="HOLDING"`，同样需要显式恢复。
3. **断联满 `5.0 s`**：Ground 标记 `LOST` 并单向永久锁存 `has_data_gap=true`。
4. **恢复对账与显式 `resume`**：仅当原 `Run` 仍 `RUNNING` 且未发生过 `rc_override`、保护拒执、控制权丢失或上锁时，允许在遥测恢复后显式调用 `resume` 切回 `ACTIVE`；`DETACHED` 状态本轮严禁恢复自主控制。

---

## 07　运动控制契约与两层状态分离

### 7.1 四级运动控制优先级铁律（低优永不覆盖高优）

1. **物理遥控器接管（`rc_override == true`）/ 飞控原生保护**
2. **经校验的操作员最高优先级急停（`emergency.hold` / `emergency.land`）**
3. **看门狗悬停锁止（`HOLDING`；拒执或超时转 `DETACHED`）**
4. **携带匹配 `(active_run_id, context_epoch)` 的受权控制链**（活跃 `main_task` 或受托调用的 `primitive` 插件）

### 7.2 双层状态分离模型（指令交付 vs 动作执行）

**大白话**：“外卖平台接单了”和“骑手把餐送到你手里”是两件事。无人机起飞也是如此——飞控 0.1 秒后回复 `ACCEPTED`（收到指令），但可能在第 3 秒爬升时遇到异常失败。因此全系统严格拆开两层，**不合并为单一混合枚举**：

```mermaid
flowchart LR
    CMD["算法提交控制指令"] --> L1["第一层：指令交付<br/>ControlResult.outcome"]
    L1 --> A["ACCEPTED（已受理）"]
    L1 --> B["REJECTED（明确拒绝）"]
    L1 --> C["NOT_SENT（发送前断线）"]
    L1 --> D["TIMEOUT_UNKNOWN（结果未知，禁盲重试）"]
    A --> L2["第二层：动作执行<br/>ActionStatus.status"]
    L2 --> R["RUNNING"]
    L2 --> S["SUCCEEDED"]
    L2 --> F["FAILED"]
    L2 --> X["CANCELLED"]
```

### 7.3 控制载荷契约

- **离散指令（`Command`）**：`context_epoch >= 1`、`cmd_id`、`cmd_seq >= 1`（按 `(run_id, sender, target_agent_id)` 独立递增）、`ttl_ms`（默认 `1000`，接收端单调时钟判排队超时）、`run_id`、`capability`、`action`、`params`、`timestamp_ms`。
  - `control.basic` 仅包含：`arm`、`disarm`、`takeoff`、`land`、`hold`、`resume`。
  - **离散指令幂等与作用域口径**：幂等载荷指纹仅覆盖业务语义字段 `(run_id, capability, action, params)`，排除 `timestamp_ms` 等传输元信息与宿主自增序号；本机 IPC 与地空控制共享同一按 `run_id` 隔离的幂等与排队超时语义。
- **同步受理回执（`Ack`）**：`cmd_id`、`status ("ACCEPTED" | "REJECTED")`、`error_code: int | None`、`reason: RejectReason | None`、`message`、`timestamp_ms`。
- **高频流式指令（`Stream`，无逐帧 ACK）**：`context_epoch`、`run_id`、`seq`、`mode ("velocity" | "position" | "l0_raw")`、`frame ("ENU" | "BODY_FLU")`、`z_mode ("REL_HOME" | "SWARM_ENU"，仅 position 使用)`、`timestamp_ms`、`payload`。
  - `velocity`：`{vx_mps, vy_mps, vz_mps, yaw_rate_radps}`（支持 `ENU` 或 `BODY_FLU`）；
  - `position`（**仅限 `frame="ENU"`**）：`{x_e_m, y_n_m, z_rel_m, z_up_m, yaw_rad}`；
  - `l0_raw`（流模式名，能力发现使用 `control.l0_attitude` / `control.l0_rate_thrust`）：姿态 `{q_wxyz, thrust_norm}` 或角速率 `{wx_radps, wy_radps, wz_radps, thrust_norm}`。
- **高优急停（`Emergency`）**：`scope ("TASK" | "DEVICE")`、`context_epoch`、`cmd_id`、`action ("hold" | "land")`、`link_session_id`、`expected_boot_id`、`emergency_seq`、`ttl_ms`、`target_run_id?`、`reason?`。

---

## 08　逻辑消息信封与 21 个统一错误码

### 8.1 `MessageEnvelope`

| 字段 | 类型 / 约束 | 说明 |
| --- | --- | --- |
| `schema_version` | 固定 `"1.0"` | 线协议主版本（向后兼容修订不升） |
| `msg_id` / `reply_to` | `msg-<12hex>` / 可选 | 唯一消息 ID / RPC 关联响应 ID |
| `msg_type` | `str` | 逻辑消息类型（完整路由表见 M4） |
| `timestamp_ms` | `int` | 发送端 UTC 毫秒（仅展示与日志） |
| `sender` / `target` | `Host` / `Host \| "broadcast"` | 发送与目标节点 |
| `run_id` | `str \| None` | 关联运行 ID |
| `payload` | `dict` | 具体消息载荷 |

### 8.2 6 段 21 个统一错误码字典

| 分段 | 错误码与常量名 | 触发场景与处理语义 |
| --- | --- | --- |
| `1xxx` 输入契约 | `1001 INVALID_SCHEMA`<br />`1002 INVALID_SPATIAL_INPUT`<br />`1003 UNSUPPORTED_COORDINATE_FRAME` | 字段/清单格式非法（含 `service` 声明 `control.*`）；空间标绘点数/类型不符；不支持的坐标系或 `SWARM_ENU` 下 `z_up_m=null` |
| `2xxx` 设备状态 | `2001 AGENT_OFFLINE`<br />`2002 TELEMETRY_DISCONNECTED_OR_STALE`<br />`2003 DEVICE_NOT_READY`<br />`2004 RC_OVERRIDE_ACTIVE` | Agent 离线；设备断连或遥测 `STALE`；设备未就绪/拒执/不支持该动作；物理遥控器接管禁抢杆与自动恢复 |
| `3xxx` 能力与 C2 | `3001 CAPABILITY_MISSING`<br />`3002 SERVICE_REQUIRED_NOT_RUNNING`<br />`3003 SERVICE_START_FAILED` | 硬缺能力；缺项可由已预装未启用服务/原语补齐（C2 引导）；引导启用失败 |
| `4xxx` 包与组件 | `4001 PACKAGE_NOT_REGISTERED`<br />`4002 COMPONENT_NOT_INSTALLED`<br />`4003 VERSION_OR_HASH_MISMATCH` | 包未登记；缺执行组件；版本、`manifest_hash` 或 `component_hashes[role]` 不一致 |
| `5xxx` 运行调度 | `5001 MAIN_TASK_CONFLICT`<br />`5002 RUN_NOT_ACTIVE`<br />`5003 INSTANCE_EXEC_FAILED` | 全局单主任务互斥冲突；Run 不存在或已进入终态；进程启动超时或崩溃 |
| `6xxx` 控制安全 | `6001 ACTIVE_RUN_MISMATCH`<br />`6002 SERVICE_CONTROL_FORBIDDEN`<br />`6003 CONTROL_HOLDING_NEEDS_RESUME`<br />`6004 EMERGENCY_TRIGGERED`<br />`6005 STALE_OR_OUT_OF_ORDER_COMMAND` | `run_id != active_run_id`；服务越权控机；`HOLDING` 驻留待 `resume`；急停已撤权；序号过期/排队超时/授权上下文版本不匹配 |

`6005` 可选结构化 `RejectReason` 枚举：`CONTEXT_EPOCH_MISMATCH`、`STALE_SEQUENCE`、`TTL_EXPIRED`。
