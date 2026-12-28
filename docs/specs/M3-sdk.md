# M3 · SDK 与算法体系详细设计方案（v1.1 定稿）

> **模块设计定稿 · M3 v1.1** · 2026-12-28 · **逻辑模块**：`swarm_sdk / algo_packages` · **文档状态**：已冻结
> **一句话定位**：M3 是写给**算法研究同学**的“极简开发工具箱”——你不用懂 WebSocket 双通道、`context_epoch`、滑动窗口去重或 ROS，只要写一个入口函数和一份 `manifest.yaml` 清单，就能把算法放到仿真和真机上跑。上游契约遵循 [M0 · 系统公共数据契约与状态机（v1.3 定稿）](M0-contracts.md)、[M4 · 通信与数据系统详细设计方案（v1.2 定稿）](M4-communication.md)、[M1 · Ground 地面站详细设计方案（v1.3 定稿）](M1-ground.md) 与 [M2 · Agent 设备代理详细设计方案（v1.3 定稿）](M2-agent.md)。
> **如何借助 AI 使用本文档**：直接对 AI 说——*“请按照本文档的 SwarmSDK API、双层控制语义（交付 + 等待完成）和 C1 双机巡检模板，帮我编写一个可离线测试纯算法逻辑、并遵循标准 manifest.yaml 的集群算法包。”*

## 00　5 分钟看懂：算法同学需要关心的 3 件事

**大白话**：写一个集群算法包，就像往手机里装一个 App——手机操作系统（Ground + Agent + M4）已经帮你管好了网络、电池监测、防撞锁和急停。你只需要：

1. **把“纯研究算法”和“平台胶水”分开写**：纯数学规划/识别逻辑放独立模块（方便用离线数据单独调试），入口模块只负责调用 `SwarmSDK` 收发数据和发控指令。
2. **明确自己属于哪类开发者**：
   - **任务规划与决策研究人员**：只需要掌握 `ctx`、遥测快照、`comm`、`control`、`uav()`；
   - **感知与识别研究人员（`service`）**：只需要掌握 `capability.publish`、生命周期与优雅退出；
   - **控制算法研究人员（`primitive`）**：只需要掌握 `PrimitivePlugin`、`PrimitiveContext`。
3. **写一份 `manifest.yaml`**：告诉平台你这个包叫什么、装在地面还是飞机上、需要哪些能力标签。

### 首版核心设计决策与不做清单

- **分层 SDK（1 个通用底座 + N 个设备薄封装）**：通用内核提供 `ctx / control / comm / capability / events / progress`；设备专属操作按 `device_type` 拆为薄封装（首版落地 `sdk.uav()`，后续按需扩展 `ugv()` / `sensor()`）。
- **L1/L2 与核心 SDK 解耦**：航点跟踪、自定义返航等作为独立 `primitive` 原语插件，不硬编码进核心 SDK。
- **首版明确不做**：不做多语言 SDK、不做完整 ROS SDK（ROS 隔离在 M2.1）、不做远程包分发/依赖自动安装、不做运行期热替换原语、不做去中心化 P2P、不做历史数据回放库。

---

## 01　SDK 双路径架构

```mermaid
flowchart TD
    subgraph PATH_A["路径 A：独立子进程算法（main_task / service）"]
        ALG["业务算法逻辑 + 平台胶水入口"]
        subgraph SDK["swarm_sdk"]
            UAV["uav 薄封装（仅封装 control.basic）"]
            CORE["核心层（ctx / control / comm / capability / events / progress）"]
            UAV --> CORE
        end
        ALG --> UAV
        ALG --> CORE
    end
    CORE <-->|"127.0.0.1 本机 IPC（一次性令牌）"| HOST["Ground / Agent 宿主"]

    subgraph PATH_B["路径 B：进程内控制原语（primitive，仅 Agent 端）"]
        PRIM["原语插件（basic_motion / l1 / l2 / custom_rtl）"]
        PCTX["PrimitiveContext（is_valid / spawn / finish / stream / basic）"]
        PRIM <--> PCTX
    end
    PCTX <--> ARB["Agent 运动仲裁器"]
    ARB <--> AD["DeviceAdapter（仿真 / PX4 桥接）"]
```

---

## 02　运行上下文（`sdk.ctx`）、权限矩阵与参数归属

### 2.1 宿主通过一次性环境变量注入不可变上下文

| 环境变量 | 格式 / 类型 | 语义与安全规则 |
| --- | --- | --- |
| `SWARM_LOCAL_ENDPOINT` | `ws://127.0.0.1:<port>` | 宿主回环 IPC 地址 |
| `SWARM_LOCAL_TOKEN` | 随机一次性字符串 | **SDK 读取后立即从环境变量移除**，防泄漏给孙进程 |
| `SWARM_RUN_ID` / `SWARM_HOST` | `run-...` / `"ground"` 或 `agent_id` | 当前运行 ID 与执行宿主 |
| `SWARM_COMPONENT_ROLE` / `SWARM_PACKAGE_KIND` | `"ground"\|"agent"` / `"main_task"\|"service"` | 组件角色与包类型 |
| `SWARM_PARTICIPANTS` / `SWARM_PEERS` | JSON `list[str]` | 本次任务全部参与设备 / 可通信对端宿主（不含自身） |
| `SWARM_RUN_INPUTS` / `SWARM_ENU_ORIGIN` | JSON → `RunInputs` / `ENUOrigin \| None` | 空间与参数快照 / 室外公共原点 |
| `SWARM_CAPABILITIES` | JSON `dict[str, list[str]]` | 启动时刻各参与设备的有效能力集 |
| `SWARM_DEVICE_PROFILES` | JSON `dict[str, DeviceInfo]` | 精简只读设备信息（含可选限幅） |

### 2.2 `sdk.ctx` 常用只读属性与方法

- `run_id` / `host` / `role` / `kind` / `participants` / `peers` / `inputs` / `enu_origin`
- `capabilities_of(agent_id) -> frozenset[str]`、`has_capability(tag, target=None) -> bool`
- `device_info(agent_id=None) -> DeviceInfo`
- `wgs84_to_enu` / `enu_to_wgs84`（仅 `enu_origin` 非空时可用）

### 2.3 数据与控制权限矩阵

| 能力 | Ground 主任务 | Agent 主任务 | 常驻 `service` |
| --- | --- | --- | --- |
| 获取本机遥测 | 不适用 | 支持 | 按需只读 |
| 获取指定参与机遥测 | 支持 | 首版经 `comm` 协同交换 | 不适用 |
| 获取全部参与机快照 | 支持 | 后续按需扩展 | 不适用 |
| 控制指定参与机 | 按授权支持 | 默认限本机 | **静态禁止（`6002`）** |
| 读取本机常驻服务观测 | 按本地服务支持 | 支持 | 不适用 |

### 2.4 参数归属边界（不要放错地方）

| 参数类别 | 示例 | 归属层 |
| --- | --- | --- |
| 算法参数 | 搜索迭代次数、优化权重 | 算法包自身（`default_params`） |
| 任务参数 | 巡检区域、期望高度、巡航速度 | `RunInputs` |
| 设备物理限幅 | 最大速度、起飞高度范围、机体尺寸 | Adapter / 飞控内部兜底 |
| 控制器参数 | PID 增益、到达半径阈值 | `primitive` 配置 |
| 通信与保护参数 | RPC 超时、重传次数、看门狗超时 | M4 通信配置 / M2 安全配置 |

---

## 03　生命周期、全局启动屏障与优雅退出

区分三个阶段，杜绝“A 机已经起飞发消息，B 机还没启动完”的竞态：

- **`READY`**：子进程完成 IPC 握手与初始化（发 `instance.ready`）；
- **`ACTIVATED`**：Agent 完成本地授权准备（响应 `run.activate`，门控仍关）；
- **`RUNNING`**：Ground 确认全员就绪且协同路由建立完毕，单向通知 `run.running`，宿主推 `run.activated` 给子进程正式放行。
- **`auto_wait=True`（默认）**：进入 `async with SwarmSDK() as sdk:` 时自动报就绪并阻塞等到全局放行（`service` 无需等待）。
- **`auto_wait=False`**：适用于启动期需要加载大模型的算法——先加载模型，再调 `await sdk.signal_ready()` 和 `await sdk.wait_activated()`。
- **优雅退出（2 秒窗口）**：收到 `SIGTERM` 或 IPC 断开立即置位 `sdk.stop_event` 与 `sdk.is_stopping = True`；**所有阻塞等待接口**（`sleep`、`comm.recv`、`wait_activated`、`control.wait_done`、`capability.wait`）必须立即唤醒返回，保证在 2 秒回收窗口内干净退出。

---

## 04　`SwarmSDK` 分域 API 与设备薄封装

### 4.1 生命周期、遥测、进度与结果

| 接口 | 返回 / 语义 |
| --- | --- |
| `SwarmSDK(auto_wait=True)` | 异步上下文管理器 |
| `await sdk.signal_ready()` / `await sdk.wait_activated(timeout=None)` | 显式就绪与等待全局放行 |
| `sdk.is_stopping` / `sdk.stop_event` / `await sdk.sleep(seconds) -> bool` | 退出信号与可中断休眠（到期 `True`，被停唤醒 `False`） |
| `await sdk.get_telemetry(target=None) -> Sample` | 单机最新遥测（含可选 `flight_health`） |
| `await sdk.get_telemetry_all() -> dict[str, TelemetryView]` | 全部参与机快照（含 `sample / online / fresh / telemetry_age_ms`）；注：非跨机强同步同一瞬时 |
| `await sdk.report_progress(stage, progress=None, message="")` | 轻量单向通知 `instance.progress`（`progress ∈ [0, 1]`） |
| `await sdk.report_result(summary, *, business_success=None, metrics=None, overlays=None)` | **`business_success` 默认 `None`**（平台绝不自动补 `True`）；`metrics` 必须扁平 |

### 4.2 设备薄封装（首版落地 `sdk.uav`）

- `sdk.uav(target=None)` 仅封装基础动作：`arm()`、`disarm()`、`takeoff(alt_rel_m)`、`land()`、`hold()`（转发 `control.basic`）与 `resume()`（委托 `sdk.control.resume()`）。**不含 L2 航点或返航。**
- `sdk.ugv()`、`sdk.sensor()` 仅作后续扩展预留。

---

## 05　双层控制语义（先受理、再等待完成）

**新手最容易犯的错**：刚调完 `await uav.takeoff(5)` 拿到 `ACCEPTED` 就立刻发航点——其实飞机才刚通电还没离开地面！正确做法是**先检查交付结果，再 `wait_done` 等真正完成**：

- **第一层 · 指令交付 `ControlResult`**：`outcome ("ACCEPTED" | "REJECTED" | "NOT_SENT" | "TIMEOUT_UNKNOWN")`、`cmd_id`、`error_code?`、`reason?`、`message`。**收到 `TIMEOUT_UNKNOWN` 严禁换新 ID 盲目重试！**
- **第二层 · 动作执行 `ActionStatus`**：`cmd_id`、`status ("RUNNING" | "SUCCEEDED" | "FAILED" | "CANCELLED")`、`error_code?`、`message`。

| 接口 | 说明 |
| --- | --- |
| `await sdk.control.call(capability, action, params=None, *, target=None, ttl_ms=1000) -> ControlResult` | 发起离散控制或原语调用；仅代表交付受理 |
| `await sdk.control.wait_done(cmd_id, *, timeout=None) -> WaitResult` | 等待动作进入终态；**不吞异常、不伪造动作终态**，正交返回动作实际状态与等待结束原因（见 5.3 节） |
| `await sdk.control.resume(*, target=None) -> ControlResult` | 从 `HOLDING` 显式恢复自主控制（`DETACHED` 禁止恢复） |
| `await sdk.control.stream(mode, frame, payload, *, z_mode="REL_HOME", target=None)` | 高频流式控制（无逐帧回执）。`velocity` 允许 `ENU \| BODY_FLU`；**`position` 仅限 `ENU`**；`l0_raw` 仅作流模式名 |

### 各类动作完成判据

| 动作类型 | 终态判据 |
| --- | --- |
| `arm` / `disarm` / `hold` | 底层状态或 `in_safe_hold` 快速确认后推 `SUCCEEDED / FAILED` |
| `takeoff` / `land` | 后台结合遥测 **`flight_health.flight_phase`**（若可用）与高度容差确认离地到位或安全落地后推 `SUCCEEDED` |
| `control.l2_waypoint` / `control.rtl` 等长时原语 | 由原语后台任务调用 `ctx.finish(motion_token, status, message)` 报告 |
| L1 / L0 高频流 | 无逐帧回执，不进入 `wait_done()` |

### 5.3　`wait_done()` 返回模型与异常边界真值表

**核心原则**：**“本地等待结束”绝不等于“设备动作实际结束”**。保持 M0 线协议 `ActionStatus` 严格 4 态（`RUNNING / SUCCEEDED / FAILED / CANCELLED`）不变；SDK 层的 `wait_done()` 统一返回不可变对象 `WaitResult`，把**动作实际终态**和**等待结束原因**正交分开：

```py
@dataclass(frozen=True)
class WaitResult:
    cmd_id: str
    # 设备动作实际状态；未收到确切终态前一律为 "UNKNOWN"，绝不伪造 "FAILED" / "CANCELLED"
    status: Literal["SUCCEEDED", "FAILED", "CANCELLED", "UNKNOWN"]
    # 本次 wait_done() 为何结束
    wait_reason: Literal[
        "ACTION_TERMINATED",  # 已收到执行端确切终态
        "WAIT_TIMEOUT",       # 本地等待 timeout 到期
        "DEVICE_LOST",        # 目标设备通信失联（LOST）
        "DEVICE_DETACHED",    # 目标设备已丧失自主控制权（DETACHED）
        "SDK_STOPPING",       # 收到 SIGTERM / stop_event 停止信号
        "UNKNOWN_CMD_ID",     # 该 cmd_id 不存在或未被本 SDK 受理
    ]
    error_code: int | None = None
    message: str = ""

    @property
    def succeeded(self) -> bool:
        return self.status == "SUCCEEDED"

    @property
    def action_finished(self) -> bool:
        return self.wait_reason == "ACTION_TERMINATED"
```

| 场景 | 是否抛异常 | `status` | `wait_reason` | 精确语义与算法建议处置 |
| --- | --- | --- | --- | --- |
| **正常到达终态** | ❌ | `SUCCEEDED \| FAILED \| CANCELLED` | `ACTION_TERMINATED` | 动作已确切结束；仅 `res.succeeded == True` 可进入下一阶段 |
| **等待超时（`timeout` 到期）** | ❌ | `UNKNOWN` | `WAIT_TIMEOUT` | **仅等待到期，不代表动作已停止**；算法可继续等待、查遥测或显式发 `hold` |
| **目标设备进入 `LOST`** | ❌ | `UNKNOWN` | `DEVICE_LOST` | 链路断开无法确认结果，立即返回避免死等；可记录缺口并转交降级策略 |
| **目标设备进入 `DETACHED`** | ❌ | 若已收到终态则返回该终态，否则 `UNKNOWN` | `ACTION_TERMINATED`（若先有终态）或 `DEVICE_DETACHED` | 控制权已永久丢失（如飞手接管），算法必须停止对该机后续发控 |
| **收到 `SIGTERM` / `stop_event`** | ❌ | `UNKNOWN` | `SDK_STOPPING` | 仅中断本地等待，**不伪报设备 `CANCELLED`**；算法应尽快收尾退出 |
| **查询不存在/未受理的 `cmd_id`**<br />（含 `REJECTED` / `NOT_SENT` / 超缓存淘汰） | ❌ | `UNKNOWN` | `UNKNOWN_CMD_ID` | 立即返回不阻塞（避免拼错 ID 死等） |
| **动作已完成（或早于 `wait_done()` 已推完终态）后再次等待** | ❌ | 已记录的终态 | `ACTION_TERMINATED` | **支持幂等重入**：SDK 在 `control.call()` 获 `ACCEPTED` 时即预登记跟踪，按当前 Run 保留有界动作终态缓存（建议最近 `256` 条），重复或并发等待均直接返回既有终态 |
| **本机 IPC 连接意外断开** | ✅ **抛 `ConnectionError`** | — | — | 置位 `stop_event` 并与全 SDK 致命连接中断语义保持一致 |

> **两项配套机制**：
>
> 1. **设备失联与控制权丢失唤醒机制**：SDK 通过宿主本机 IPC 实时推送的 `event.push`（`code="PARTICIPANT_STATE_CHANGED"`，`detail` 含 `{agent_id, status, reason?}`）感知目标机进入 `LOST` / `DETACHED`，立即写入 `sdk.events` 并唤醒对应目标机挂起的 `wait_done()`（具体字段见 M4 附录 A.5）。
> 2. **256 条终态缓存淘汰边界与防复活**：完整终态查询与幂等重入仅在 **最近 `256` 条有界 LRU 终态缓存有效范围内** 保证；当第 `257` 条记录进入并淘汰最旧记录后，再次查询已淘汰的 `cmd_id` 返回 `status="UNKNOWN", wait_reason="UNKNOWN_CMD_ID"`。同时，SDK 收到终态后在该记录仍驻留缓存期间忽略任何迟到 `RUNNING`；对于已不在活跃跟踪表中的 `cmd_id`，收到迟到的 `control.status(RUNNING)` 一律直接忽略，绝不使已结束指令重新进入运行状态。

**推荐用法示例**：

```py
res = await sdk.control.wait_done(takeoff.cmd_id, timeout=30.0)
if res.succeeded:
    ...  # 安全进入航点巡检阶段
elif res.wait_reason == "WAIT_TIMEOUT":
    await uav.hold()  # 等待超时不代表飞机已停，主动请求悬停保护
elif res.wait_reason in ("DEVICE_DETACHED", "DEVICE_LOST"):
    ...  # 停止对该机下发后续运动控制
elif res.wait_reason == "SDK_STOPPING":
    return  # 优雅退出
```

---

## 06　`Primitive` 控制原语开发规范

### 6.1 快速受理 + 托管后台任务（防 300 ms 启动超时）

控制原语的 `start()` 必须在 `300 ms` 内快速返回，长时闭环控制一律交给 `ctx.spawn()` 托管协程：

```py
class PrimitiveContext(Protocol):
    def is_valid(self, motion_token: int) -> bool: ...
    def get_telemetry(self) -> Sample: ...
    def spawn(self, motion_token: int, coro: Awaitable[None]) -> None: ...
    def finish(self, motion_token: int, status: Literal["SUCCEEDED", "FAILED"], message: str = "") -> None: ...
    async def call_primitive(self, capability: str, action: str, params: dict, motion_token: int) -> bool: ...
    def send_stream(self, mode: str, frame: str, payload: dict, motion_token: int) -> bool: ...
    async def execute_basic(self, action: str, params: dict, motion_token: int) -> bool: ...

class PrimitivePlugin(Protocol):
    capability: str
    async def start(self, cmd: Command, motion_token: int, ctx: PrimitiveContext) -> bool: ...
    async def cancel(self) -> None: ...
    async def reset(self) -> None: ...
    # 若提供 L1 流能力，可选实现：
    # def on_stream(self, frame: Stream, motion_token: int, ctx: PrimitiveContext) -> bool: ...
```

- **能力标签统一归属**：
  - `control.basic`：严格限定为 `arm / disarm / takeoff / land / hold`（**不含 `goto_enu`**），由 `DeviceAdapter` 原生直供（不作为可停用普通原语插件），受理后的异步完成监测与 `control.status` 推送由 Agent 内部动作状态跟踪逻辑负责；
  - `control.l0_attitude` / `control.l0_rate_thrust`：能力发现细粒度标签（`l0_raw` 仅作流模式名）；
  - `control.l1_velocity`：`{vx_mps, vy_mps, vz_mps, yaw_rate_radps}`，支持 `ENU / BODY_FLU`；
  - `control.l1_position`：仅限 `ENU`，支持 `z_mode="REL_HOME" | "SWARM_ENU"`；
  - `control.l2_waypoint`：承接 `goto` 与 `follow_waypoints`，后台闭环跟踪并调 `ctx.finish()`。

---

## 07　协同通信（`sdk.comm`）、观测（`sdk.capability`）与事件

### 7.1 `sdk.comm`（复用 M4 分级交付）

- `await sdk.comm.send(target, data, *, topic="default", delivery="BEST_EFFORT")`（`RELIABLE` 走控制通道并有限重传 1 次，返回四态结果）；
- `await sdk.comm.broadcast(data, *, topic="default", delivery="BEST_EFFORT")`（`RELIABLE` 拆分多路单播返回 `dict[str, RpcResult]`）；
- `await sdk.comm.recv(*, topic=None, timeout=None) -> PeerMessage | None`。
- **`topic` 筛选规则**：在单一有界收件箱（`capacity=100, window=256`）内按序查找匹配 `topic` 的消息，**未匹配消息保留在原队列中**，不为每个 `topic` 建无限缓存。

| 场景 | SDK 统一行为 |
| --- | --- |
| `recv(timeout=1.0)` 超时 | 返回 `None` |
| 等待中收到任务停止信号 | 立即唤醒结束等待 |
| 本机 IPC 断开 | 置位 `stop_event`，挂起 RPC 抛 `ConnectionError` |
| `RELIABLE` 队满 | 拒绝入队且不推进窗口，回 `REJECTED(full)` |
| `RELIABLE` 重复包 | 按 `msg_id` 与载荷指纹幂等回发已有确认 |

### 7.2 常驻服务观测（`sdk.capability`，Latest-Only）

- `await sdk.capability.publish(tag, value)`：仅 `service` 允许，且 `tag` 必须声明在其清单 `provided_capabilities` 内、严禁 `control.*`。
- `sdk.capability.latest(tag, max_age_s=None) -> CapabilityData | None`：明确区分——返回 `None` 表示无数据/已过期/服务崩溃；返回 `CapabilityData(value={"detections": []})` 表示服务健康但当前帧无目标。
- `await sdk.capability.wait(tag, timeout=None)`：响应 `stop_event`，超时返回 `None`。
- `CAPABILITY_LOST` 立即清空本地缓存；`sdk.events` 使用独立有界队列不与 `sdk.comm` 混杂。

---

## 08　6 套标准算法包模板与 C1 双机巡检基准示例

### 8.1 6 套标准模板清单

| 模板名称 | 用途 | 部署节点 |
| --- | --- | --- |
| `minimal_centralized` | 纯集中式（Agent 零装业务包） | Ground |
| `minimal_distributed` | 纯分布式端侧协同 | 目标 Agent |
| `minimal_hybrid` | 混合式 + 全局启动屏障 | Ground + 目标 Agent |
| `minimal_service` | 常驻感知服务（静态禁 `control.*`） | 目标 Agent |
| `minimal_primitive` | 长时原语（`spawn / cancel / finish`） | 目标 Agent |
| `patrol_dual_area` | **C1 完整双机巡检基准包** | Ground + 目标 Agent |

### 8.2 C1 双机巡检端到端流程（伪代码逻辑示例）

```mermaid
flowchart TD
    A["Ground 获取多边形与参数"] --> B["区域划分 + 生成弓字形航点"]
    B --> C["RELIABLE 分发各机任务（含 frame / z_mode）"]
    C --> D["Agent 校验并订阅 vision.target_detect"]
    D --> E["uav.arm → wait_done → uav.takeoff → wait_done"]
    E --> F["调用 control.l2_waypoint:follow_waypoints"]
    F --> G["循环轮询 latest(max_age_s=0.5) 累计目标并报进度"]
    G --> H["wait_done 确认巡检完成"]
    H --> I["uav.land → wait_done 确认安全落地"]
    I --> J["RELIABLE 回传 Ground 并各自 report_result"]
    J --> K["Ground 严格核对每台成功标记，汇总扁平 metrics 与 overlays"]
```

**Ground 侧关键调用骨架**：

```py
async with SwarmSDK() as sdk:
    plans = split_polygon_and_plan_paths(
        sdk.ctx.inputs.spatial.points,
        len(sdk.ctx.participants),
        sdk.ctx.inputs.params["lane_spacing_m"],
    )
    for agent_id, plan in zip(sdk.ctx.participants, plans):
        res = await sdk.comm.send(
            agent_id,
            {"frame": sdk.ctx.inputs.spatial.frame, "z_mode": "REL_HOME", **plan},
            topic="patrol_task",
            delivery="RELIABLE",
        )
        if res.outcome != "ACCEPTED":
            await sdk.report_result(f"分发 {agent_id} 失败: {res.outcome}", business_success=False)
            return

    done = {}
    while len(done) < len(sdk.ctx.participants) and not sdk.is_stopping:
        msg = await sdk.comm.recv(topic="agent_done", timeout=1.0)
        if msg is not None:
            done[msg.origin] = msg.data
            await sdk.report_progress("patrolling", len(done) / len(sdk.ctx.participants))

    all_ok = len(done) == len(sdk.ctx.participants) and all(d["success"] for d in done.values())
    await sdk.report_result(
        "双机巡检结束" if all_ok else "双机巡检存在失败",
        business_success=all_ok,
        metrics={"total_agents": len(sdk.ctx.participants), "succeeded_agents": sum(d["success"] for d in done.values())},
        overlays=[...],
    )
```

**Agent 侧关键调用骨架**：

```py
async with SwarmSDK() as sdk:
    msg = await sdk.comm.recv(topic="patrol_task", timeout=10.0)
    if msg is None or sdk.is_stopping:
        await sdk.report_result("未收到任务或已停止", business_success=False)
        return
    await sdk.capability.subscribe("vision.target_detect")
    uav = sdk.uav()

    arm = await uav.arm()
    if arm.outcome != "ACCEPTED" or (await sdk.control.wait_done(arm.cmd_id, timeout=10)).status != "SUCCEEDED":
        await sdk.report_result("解锁失败", business_success=False)
        return

    takeoff = await uav.takeoff(msg.data["alt_rel_m"])
    if takeoff.outcome != "ACCEPTED" or (await sdk.control.wait_done(takeoff.cmd_id, timeout=30)).status != "SUCCEEDED":
        await sdk.report_result("起飞未完成", business_success=False)
        return

    patrol = await sdk.control.call("control.l2_waypoint", "follow_waypoints", msg.data)
    detections = 0
    if patrol.outcome == "ACCEPTED":
        waiter = asyncio.create_task(sdk.control.wait_done(patrol.cmd_id, timeout=180))
        while not waiter.done() and not sdk.is_stopping:
            obs = sdk.capability.latest("vision.target_detect", max_age_s=0.5)
            if obs is not None:
                detections += len(obs.value.get("detections", []))
            await sdk.sleep(0.2)
        patrol_ok = waiter.done() and (await waiter).status == "SUCCEEDED"
    else:
        patrol_ok = False

    land = await uav.land()
    land_ok = land.outcome == "ACCEPTED" and (await sdk.control.wait_done(land.cmd_id, timeout=30)).status == "SUCCEEDED"
    ok = patrol_ok and land_ok
    await sdk.comm.send("ground", {"success": ok, "detection_count": detections}, topic="agent_done", delivery="RELIABLE")
    await sdk.report_result("单机完成" if ok else "单机失败", business_success=ok, metrics={"detection_count": detections, "land_ok": land_ok})
```
