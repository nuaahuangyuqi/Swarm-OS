# 无人集群操作系统 · 第 0 阶段差异审查与开发清单

基线为 Git `c23257111c4ff2a6d738848ef6860fc4143358ea`，审查开始时工作区干净。依据 [Notion 开发文档](https://app.notion.com/p/444f008194df814fb5cdd443c59bee75) 全部 8 篇已冻结正文，含最后一轮四项修订。只审查 Ground 后端、Agent、公共包、算法包、配置及测试。排除 Web UI 设计和实现，保留后端对外接口。行号均指本提交。

## 先做什么

**首个开发目标是证明任一必需节点未完成放行时，全队没有有效运动输出。** 现有程序能运行旧版 mock，但启动、控制交付、动作完成、可靠协同各有一段未接通。保留旧通信底座，分批替换边界。首批先用现有双机实验夹具复现早放行，再做最小契约和调度修正。不要把升级后的示例包当作验证底层的唯一手段。

| 交付节点 | 具体顺序 | 退出条件 |
|---|---|---|
| 1 启动与保护 | T01 → T02–T04 → T05 → T06 → T07–T10 | 延迟一机、取消、重放、按组件预部署、非法控制载荷、子进程崩溃均不会越权或断链。急停不等待普通调度，回收状态可核对 |
| 2 单机动作闭环 | T11 → T12 → T13 → T14 → T15 | 同一 cmd_id 可从交付跟踪到终态，超时和失联不伪造动作结果 |
| 3 双机协同与地面接口 | T16–T19，随后 T20–T24 | 真实 SDK 完成端到端确认，服务隔离，后端按冻结样例交互。接口工作可按下表依赖提前 |
| 4 仿真交付 | T25 → T26 → T27 → T28 | 三模式及 C/E 行均有新证据，前端展示单列延期 |
| 5 设备接入 | T29 可从第 1 天核验，T30–T32 可与仿真并行，T33 → T34 | 先验证外部驱动与桥接，再按 M5 分层记录 SITL、台架和联合验证结果 |

这是建议的开发顺序。00 §7 的上游接口核验从开始即可同步开展，仿真无需依赖外部驱动。任务表的前置列表示直接依赖。P0 阻断安全控制或基本闭环，P1 阻断仿真交付，P2 为真机链路专属工作，进入该阶段后同样必须完成。每项应同时更新对应测试，T28 负责整体验收。

## 基线证据

- 在临时目录解出该提交的 packages、两个后端应用、algo_packages、tests、configs。使用 swarmos 环境和副本的 PYTHONPATH，关闭 .pyc 与 pytest 缓存。单元与集成测试共 **75 passed，26.16 s**。M4 双节点 smoke **通过**，4 秒内 16 次 RPC，两节点各 80 个样本，missed 和 pending 均为 0。只说明本机短时基线。
- 直接调用 Schedule.start 和 activate，以空的模拟启动函数隔离状态机。READY 时 activated=False，调用 activate 后立即变 True，instance_status 已为 RUNNING，期间没有 run.running。结合 client.can_control 与 MotionArbitrator.check 可见缺少最终门控。未向设备发送指令。
- 用 M1 样例字段直接构造请求模型。Start 拒绝 version、participants 并要求 agent_ids，EmergencyRequest 拒绝 target_run_id，DeviceCreate 拒绝 device_type。属于模型验证结果，未向在线服务提交请求。
- 静态核对及运行时自省确认 Sample 没有 flight_health，AgentState.adapter_type 仍为固定枚举，SDK.report_result 默认 business_success=True。其他发现均为静态判断或待补验收，不等同于实际故障复现。
- 复现方式为在同等隔离副本根目录设置 PYTHONPATH 包含 packages、apps 和根目录，使用 swarmos 的 Python。先运行 `python -m pytest -p no:cacheprovider -q tests/unit tests/integration`，再到 tests/comm_lab 运行 `python run_m4.py smoke`。未跑全量 comm_lab 故障、压力、长稳、跨机 LAN、外部 ROS、SITL 或真机。未评估前端。没有把历史实验结果计作本次验收。

## 保留的实现与改动边界

| 位置 | 已有能力及复用方式 |
|---|---|
| packages/swarm_common | 保留 Wire 严格校验、21 个错误码、空间点校验、双哈希、能力合并与 states.py 的 P1–P6 判定。补齐模型和调用边界，避免另写一套状态机 |
| packages/swarm_comm | 保留双通道、优先级、背压、新鲜度、会话身份、Calls、Ledger、EmergencyGate、Router、Inbox、PeerSender、GroundRecovery 与 PendingResults。公共实验夹具和应用必须使用同一套新消息定义 |
| apps/swarm_ground | 保留锁内复检、按执行组件比对摘要、按机 epoch、迟到回执清理、服务重建和单机隔离。区分领域方法与 HTTP 返回时机 |
| apps/swarm_agent | 保留单机仲裁、motion_token、插件限时调用、进程分阶段回收、独立结果补交、SimAdapter 故障注入。补齐保护语义和异步动作 |
| packages/swarm_sdk、algo_packages | 保留单读协程、reply_to 配对、一次性凭据和现有 mock。旧 mock 用于回归，另验收 M3 标准模板 |
| tests、tools/lan_bench、docs/m4_experiments | 复用单测、集成夹具、故障实验与测网工具。旧实验报告不改写。线协议改动时同步核对实验端和测网端的序列化 |

下表路径简称 **C** 为 packages/swarm_common，**W** 为 packages/swarm_comm，**G** 为 apps/swarm_ground，**A** 为 apps/swarm_agent，**K** 为 packages/swarm_sdk。未注明后缀的 Python 模块均为 .py。

## 1　基础契约、启动和保护

| 任务与前置 | 现有差异与定位 | 修改范围和完成判据 |
|---|---|---|
| [ ] T01 · P0 基线用例 · 无 | tests/integration/test_ground:100–165、170 起只覆盖旧返回格式、激活超时后的清理等，未证明其他节点等待时零输出 | 增加两机夹具，一机延迟 READY 或激活，记录另一机 Adapter 调用、状态与 IPC 时间线。先复现早放行。另保存冻结请求、响应和坏样例，区分旧行为与新要求 |
| [ ] T02 · P0 身份与遥测 · T01 | C/__init__:32–92、C/models:91–113、G/scheduler:69、A/config。Hello 无 device_type，last_ground_boot_id 不能缺省。Sample 与 TelemetrySnapshot 对可空电量、位姿定义不同。run_id 直接用 uid 随机串 | 按 M0 §1、5 和 M4 A.1 统一实际收发模型，开放 adapter_type，加入 DeviceInfo、FlightHealth 和可空分量。按日期时间加随机后缀生成 Run ID。区分必填可空、可选默认和面向旧接收端省略新增字段。逐项往返验证，不允许用 false 代替未知 |
| [ ] T03 · P0 消息契约 · T01 | C/__init__:87 起、C/models:115 起，W/channel:132–167，W/schedule:18，W/server:114–128、169–172，W/client:149–195、249、260。Command.params 必填，Stream 缺 z_mode，心跳毫秒为浮点，实例快照缺 state_seq；鉴权/冲突直接 ws.close(1008) 未发拒绝握手；state_sync 夹带非法 event.report 实验残留（pongs/stream_seq）；控制载荷 ValidationError 未在单消息边界捕获会拉崩 TaskGroup | 按 M4 A.1–A.5 补实际用到的调度、进度、动作、结果与错误载荷校验；run.start 补充可选字段 participants、capabilities、device_profiles（注意兼容规则）。鉴权或冲突失败先回 ground.hello_ack(accepted=false, reason=...) 再关连。清理非法 event.report 残留并同步检查通信实验对 peer_pongs/peer_seq 的统计依赖。单条非法控制载荷独立回 1001 INVALID_SCHEMA，不得断链或影响心跳。统一心跳整数、默认参数、状态序号、控制状态 updated_at_ms 和信封与载荷 run_id |
| [ ] T04 · P0 清单与按组件预部署 · T02 | C/manifest:47–60、G/registry:16–38、G/preflight:34–42、61–72、A/packages:65–78。Ground 初始化对缺 agent 源码的包调用 compute_component_hashes 直接 FileNotFoundError 阻断启动（已复现）；预检仅与 Ground 单机比对，未跨多机核验 agent 摘要；ground 与 agent required_capabilities 混合要求设备满足 | Ground 对称排除缺失源码的 agent 组件（仅算本地存在源码摘要），同步调整 Package.matches、providers、valid_service、run.start 摘要与 C2 引导。多执行节点以首节点为参考交叉核验 component_hashes["agent"]（不一致报 4003）。明确集中式 ground.required_capabilities 仍适用于参与设备，混合/分布式按执行组件分别核验。校验决策模式与宿主组合，保持集中式不要求 Agent 装包 |
| [ ] T05 · P0 子进程就绪和上下文 · T02、T03 | G/supervisor:20–38、A/supervisor:22–40、W/local:35–100、K/__init__:13–36。以 clients 中出现连接充当就绪，缺 instance.ready。G/scheduler:100 将所有 participants 作为 peers（集中式地面 peers 误含无端侧进程的设备且含接收方自己）；Ground launch() 缺局部异常清理（虽有上层 scheduler.reap 兜底，但需测竞态） | 区分 IPC 鉴权与算法初始化，补 signal_ready、wait_activated、auto_wait 和 sdk.ctx。按 M3 §2 和 M4 A.2 注入包类型、参与设备、仅从 Run.instances 排除自身得出的 peers（集中式为空）、输入、ENU 原点、能力和设备信息。已连接未就绪必须超时回收，服务无需等待主任务放行；补充 Ground 启动取消/超时竞态无残留进程测试。同步迁移旧 mock |
| [ ] T06 · P0 全局启动屏障 · T05 | W/schedule:30–57、94，W/client:69、213–225、293，G/scheduler:97–146，A/daemon:263–295，A/arbitrator:60–71。激活即开门，Ground 只给地面子进程发空载荷 | 混合与分布式分开记录已准备和已放行。全员激活、路由就绪、Ground 切 RUNNING 后逐机发 run.running。Agent 校验 run_id、epoch、未终止状态，再发 run.activated。端侧必须带 epoch，地面省略或 null。集中式无端进程，服务不动授权。重复、迟到、断线、取消均不得误放行，覆盖离散与流两路 |
| [ ] T07 · P0 停止与清理 · T06 | G/scheduler:156–206、284–310，G/link:75–130，W/recovery:44–81。stop 同一调用内置 STOPPED，回收另行运行。短暂 offline 即锁存 gap，LOST 判据另用 >5000 ms | 按 M0 §6、M1 §4 区分停止请求、终态和逐机清理。核对 2/5/15 s、P1–P6 优先级和 gap 锁存时点。先撤权并关闭路由，清理中的设备不复用，其他已清设备不受阻。迟到 READY 再停原 Run，验证 128 条重放边界、冷启动及同机多服务；服务恢复按同次握手 installed_packages 核验摘要（重启/替换连接清理旧缓存，缺失或不一致拒绝恢复） |
| [ ] T08 · P0 Adapter 契约 · T02 | A/adapters/base:6–22、sim:81–152，A/arbitrator:40–57、75–89。execute 只回 bool，缺 device_profile、in_safe_hold、release_control。用字面 HOLD 判断保护态 | 按 M2 §6 增加 ExecResult 和状态属性，先由 SimAdapter 实现。抢占只 cancel_motion，结束、撤权、脱离时释放控制会话。保留拒执原因。验证模式名称不同但保护确认、拒绝与未确认三类情况 |
| [ ] T09 · P0 保护与异常退出 · T06、T08 | A/daemon:114–122、286–299，W/schedule.remove，W/client:257–260，A/arbitrator:139–196。主任务异常先 remove，撤权变 IDLE，未见主动请求保护。client.py 同步时无条件用 holding_epoch 覆盖 control_state，存在覆写 DETACHED 风险（虽正常撤权会推进 epoch）。看门狗依赖有效通道和设备布尔值 | 主任务异常立即作废令牌并请求保护，避免先清状态使 hold 提前返回。收回 control_state 唯一权威归 MotionArbitrator（通信层仅上报流过期事实，严禁覆写 DETACHED）。服务崩溃只清能力。验证断联 2 s、断流 500 ms、设备状态超期、人工接管、掉锁及保护拒执。SENT→ACCEPTED→CONFIRMED 分离，未确认则 DETACHED 和 CRITICAL。恢复须满足 M2 全部条件且显式请求 |
| [ ] T10 · P0 急停时序 · T07、T09 | W/traffic:34–50、W/client:176–207、G/link:177–199、A/arbitrator.emergency。已有多重校验与超时处理，启动中、收尾中及作用范围需联验 | 保留 P0 优先、异步启动二次校验及逐机目标绑定。过期连接或旧任务不得影响新任务，受理、拒绝、未发、已发未知逐一核对。超时不可盲重发。分别记录判定、撤权和进程退出时间 |

## 2　控制结果、动作与 SDK

| 任务与前置 | 现有差异与定位 | 修改范围和完成判据 |
|---|---|---|
| [ ] T11 · P0 四态交付与统一幂等 · T03、T06 | W/rpc:84–118 已有四态，但 Ledger 按裸 cmd_id 跨 Run 共享且用完整 cmd==original 判断等价。G/daemon:94–121 对 TIMEOUT_UNKNOWN 直接 return，缺 ACK 时合成 REJECTED 2001。G/link:168–175 的 cmd_seq 挂在 NodeSession 跨任务累加。A/daemon:149–168 端侧 IPC 绕过 Ledger 幂等与 TTL（且每次自增 local_seq）。K/__init__:66–91 只传 Ack | 地空 ACK 保留两态，宿主向 SDK 返回 ControlResult 四态。端侧 IPC 与地空控制统一经过按 run_id 隔离的 Ledger（幂等指纹仅覆盖 (run_id, capability, action, params)，排除 timestamp_ms 与宿主自增序号），并按 (run_id, sender, target) 独立管理发送 cmd_seq。单条非法控制载荷独立返 1001，不得断链。模拟写前断线、发送后超时、明确拒绝、受理；IPC 断开抛 ConnectionError，严禁自动换 ID 重发 |
| [ ] T12 · P0 基础动作与原语 · T08、T11 | A/daemon:301–310 默认加载 basic_motion。A/arbitrator:99–138 所有离散动作找插件，流直接进 Adapter。algo_packages/builtin_primitives/basic_motion 把 goto_enu 归到 control.basic | 采用方案 B：按 M0 §3、M2 §6 由 DeviceAdapter 原生直供 control.basic 及底层能力（不作为可停用普通原语插件），迁移并解耦 basic_motion 插件避免双提供者冲突。L1 优先调用已启用的 on_stream，原生能力才直达。补 PrimitiveContext 的令牌校验、spawn、finish、嵌套调用、撤销与后台异常回收。start 限时 300 ms，旧令牌零输出 |
| [ ] T13 · P0 动作状态回传 · T12 | A/arbitrator.discrete 仅返回受理，G/link.receive 与 W/local 缺 control.status 分派。K 只处理 RPC 和通用队列 | 在 Agent 内部仲裁/动作状态跟踪逻辑中实现基础动作（尤其 takeoff / land）受理后的异步遥测完成监测，并建立 Agent → 端侧 SDK 及 Agent → Ground → 地面 SDK 两条 control.status 回传通道。按 Run、来源和 cmd_id 关联，受理不等于完成。抢占发 CANCELLED。允许终态先于等待，重复或乱序不得覆盖终态 |
| [ ] T14 · P0 事件与退出 · T05、T07、T09 | W/local:107–122 发 event.report 简化体，且 finally 广播 CAPABILITY_LOST 时未捕获 ConnectionClosed（任一客户端断连会跳过后续通知与 on_lost）；G/scheduler.observe/monitor 改状态但未通知算法。K/__init__:42–64 通用队列只放一个断开标记 | 按 M4 A.5 发 event.push，复用 SystemEvent。PARTICIPANT_STATE_CHANGED 带 agent_id、status、可选 reason；CAPABILITY_LOST 逐个捕获断连异常确保所有在线客户端及 on_lost 均执行。SDK 独立有界事件队列，SIGTERM 或 IPC 关闭唤醒全部等待，区分主动停止和连接异常。双机仅唤醒目标机等待者 |
| [ ] T15 · P0 SDK 动作等待 · T11、T13、T14 | K/__init__:80–111 无 sdk.control、sdk.uav、wait_done。单一 2 s 等待不能代替动作终态 | 按 M3 §4–5 实现基础薄封装、call、resume、stream、WaitResult。覆盖 ACTION_TERMINATED、WAIT_TIMEOUT、DEVICE_LOST、DEVICE_DETACHED、SDK_STOPPING、UNKNOWN_CMD_ID。并发等待共享结果，单个超时不取消其他人。终态 LRU 256 条，第 257 条淘汰后查旧 ID 返回 UNKNOWN，迟到 RUNNING 不复活 |

## 3　协同、服务、坐标及后端 API

| 任务与前置 | 现有差异与定位 | 修改范围和完成判据 |
|---|---|---|
| [ ] T16 · P0 可靠协同 · T05、T06 | W/delivery:18–132 已有 Inbox、PeerSender，但 packet 固定 mock，receipt、W/route:94 使用 accepted 布尔值。K/__init__:22、99–107 未接入，返回消息 ID，可靠广播直接报错 | 按 M4 A.4 统一 topic、msg_id、peer_seq、status、reason，保留 reply_to。复用窗口和重试逻辑，核对 K/pyproject 依赖，避免复制实现。目标 SDK 实际入队才 ACK；单连接最多补发一次。广播拆单播逐机四态，容量 100、窗口 256，按 topic 取消息不丢其他主题 |
| [ ] T17 · P1 服务权限与观测 · T04、T14 | W/local:72–95、118–122 按角色允许发布，未校验 tag 是否在清单；capability.data 多发了 source 且缺真实更新时间戳 updated_at_ms。K 只有发布和订阅，观测进入通用队列 | 宿主绑定运行包声明，拒绝未声明、control.* 和越权目标；服务控制拒绝 6002。capability.data 对齐 tag/value/updated_at_ms，updated_at_ms 仅在发布新观测时更新（重订阅不得刷新）。实现 latest、wait、过期与独立清理。服务 10 Hz 更新保留最新值，不积压协同队列。崩溃与同机多服务重连分别检查 |
| [ ] T18 · P0 空间和流语义 · T02、T08、T12 | C/coords 已校验几何，G/preflight:46–61 可选择 WGS84 原点。A/adapters/sim:59–79、111–133 固定读取 z_up_m，l0_raw 当速度。G/daemon:94–108 与 A/daemon:149–157 均未传 z_mode | 统一空间原点、偏置、ENU 与 BODY_FLU、REL_HOME 与 SWARM_ENU。position 仅 ENU，无可靠公共高度时拒绝 SWARM_ENU，按 1003 处理且不为高频帧添加 ACK。核对能力声明，禁止把未支持 L0 当速度执行。测两机不同起点、垂直偏移和未知高度 |
| [ ] T19 · P1 遥测、进度与结果 · T02、T05、T14 | G/daemon:78–92 缺样本时不回；G/link:113 起缺 instance.progress。A/daemon:129–147、K/__init__:108 默认报告业务成功的风险来自 SDK 的 True 默认值 | 补 get_telemetry_all 的在线、新鲜、年龄及可空快照。report_progress 仅接受 0–1 或 null，Ground 按 Run 与宿主保留最新。business_success 默认 None。保留 PendingResults 和按机去重，区分本地 QUEUED 与地空 STORED/EXPIRED，验证迟到不污染和失败不报成功 |
| [ ] T20 · P1 REST 统一错误与设备 · T02、T03 | G/api:16–121、151 起和 G/link:34–41。GroundError 一律 409，重复 ID 用 1001，设备接口多返回 ok。packages 使用 packages/installed_packages | 对照 M1 A.0–A.2 逐条校验 #1–8。修正 ground_packages/agent_packages、设备类型、更新非空、设备创建 201、断开原因及操作结果。重复 ID 为 409/null/DEVICE_EXISTS。保留鉴权、轮换断开、占用保护和脱敏，验证错误体不泄露 token |
| [ ] T21 · P1 预检与能力引导 · T04、T20 | G/api:37–42、122–132，G/preflight:14–79、G/registry。Start 缺 version，字段为 agent_ids；建议项用 action，成功仅 ok。已有端侧 3003 分支；按组件预部署后 C2 引导需适配无 agent 源码时的 provider 匹配 | #9–10 接收 version、participants，校验请求版本和实际执行节点双哈希（复用 T04 首节点参考核验），区分 1002/1003。预检返回锁定原点、缺项、action_type，适配无 agent 源码时的 C2 引导。验证缺包 3001、可启用 200/3002、取消零写入、启动服务或原语后完整复检、失败 3003。仅验后端，不做弹窗 |
| [ ] T22 · P1 启停返回时机 · T07、T21 | G/scheduler:65–85 等 startup 完成，196–206 同步转 STOPPED；G/api:130–136 直接返回领域方法结果。tests/integration/test_ground:119–125 断言旧行为 | #10 返回 201 和 STARTING 快照，#11 接收 reason，返回 STOPPING 或已结束原状态，未知任务 404/5002。保留锁内二次检查。用状态查询等待最终结果，验证启动取消、重复停止、主任务并发与服务隔离 |
| [ ] T23 · P0 急停和恢复接口 · T10、T11、T20 | G/api:44–49、138–145，G/link:177–199。请求用 run_id，缺 reason；应答混合 status、Ack 和例外 | #12–13 按附录使用 target_run_id 和 reason，TASK 必填，DEVICE 省略或空。透传真实 outcome、目标机及错误；反馈超时返回未知。DETACHED、接管和无授权禁止恢复。逐机并发不能相互替代结果 |
| [ ] T24 · P1 后端快照和推送 · T14、T19、T20 | W/realtime:10–74 使用 msg_type/payload 且 event() 混入非法 recorded 字段；W/server:124 的 DUPLICATE_AGENT_CONFLICT 只写自有队列未进 RealtimeStateStore；G/scheduler.event、G/daemon.lifespan 等事件字段不完整；旧测试读取 payload | 按 M1 A.4 输出 type、ts_ms、data 三类帧，核对 5–10 Hz 合并数据、实时事件、状态快照、500 条事件环。移除对外事件对象中的 recorded 字段，将 DUPLICATE_AGENT_CONFLICT 转发至 RealtimeStateStore 作为正式 CRITICAL SystemEvent。补齐 SystemEvent 来源与严重级，保留 Origin、令牌校验和慢连接隔离。只测服务器 |

## 4　模板、系统验收及真机边界

| 任务与前置 | 现有差异与定位 | 修改范围和完成判据 |
|---|---|---|
| [ ] T25 · P1 标准模板 · T15–T19 | algo_packages 现有 basic_motion、mock_central、mock_hybrid、mock_patrol、mock_perception。mock_patrol 反复尝试 arm，mock_hybrid 只协同采样 | 按 M3 §8 提供 minimal_centralized、minimal_distributed、minimal_hybrid、minimal_service、minimal_primitive 五个可独立部署模板。保留旧回归夹具用途，迁移不得依赖轮询控机探测放行。集中式不装端侧业务包，分布式不拉地面算法 |
| [ ] T26 · P1 C1 第六套模板 · T21、T22、T25 | 尚无 patrol_dual_area，basic_motion 的 goto_enu 不能替代 L2 巡检原语。现有混合任务成功只证明采样链可用 | 补齐仿真所需 L2 提供者和双机区域巡检基准。1 Run、2 participants、3 instances。分离纯算法与 SDK 入口。每段先判交付再等终态，含观测有效期、进度、扁平指标和图层数据。注入单机失败检查业务结果，展示延期 |
| [ ] T27 · P1 可复现部署 · T25、T26 | README 只列两个公共包安装及 smoke，configs 有两机名单但只给一台 Agent 示例。W 与 K 的安装依赖不同，源码 PYTHONPATH 成功不证明新环境可运行 | 以 environment.yml 和各 pyproject 核对 SDK、两个应用、算法子进程独立安装和路径。补双机最小配置及无 UI 启停方式，使用占位凭据。干净环境验证启动、重启、替换算法、同版本篡改与收尾无残留 |
| [ ] T28 · P1 仿真回归 · T10、T15–T27 | 单元/集成和 comm_lab 各有覆盖。tests/comm_lab/experiment 的试验进程与正式 SDK 不等价 | 先相关单测，再真实进程双机和故障注入，最后按下表核销 C、模式和 E。复查 W/channel、transport、server、rpc、route、recovery 的回归及 tools/lan_bench 兼容性。记录提交、配置、条件、日志、预期和实际。性能项用专门实验，勿以 smoke 代替 |
| [ ] T29 · P2 上游接口 · 无，可先核实 | M2.1 §1 的 drone_ws v2.1-ros1 在本仓库外，未验证实际版本与接口 | 核对上游提交、/drone/state、各服务类型及 /drone/control/hold，记录已知健康与接管信号限制。区分必加与建议项，验证落地后释放和断连清理。不引入外部 UDP 地面站或 sim_uav |
| [ ] T30 · P2 桥接与配置 · T02、T08、T29 | A/daemon:24–30 仅自动创建 sim；A/config 和 configs/agent.example.yaml 无 adapter_config 与 device_type。仓库内未见 PX4 适配或 ROS Bridge | 按 M2.1 §2、7 支持 px4_bridge 和独立 ROS 1 进程，UDS JSON Lines，先假桥验证状态、请求与回执关联、超时及重连。SITL 的 source_type=sim 也可选桥接。核心进程不导入 ROS，ROS 2 仅预留 |
| [ ] T31 · P2 真机遥测 · T18、T30 | W/client:91–93 按发送节拍加序号；A/daemon.sample 只在断连时冻结。真机应区分底层状态更新与重复转发 | 按 M2.1 §2–3 区分四段链路、新鲜度与故障原因。新底层会话更新 session_id，旧样本重发不得伪装为新采样。核验单位、坐标、健康未知值、设备约束与断桥。对应 S1、S9、S10 |
| [ ] T32 · P2 真机动作与保护 · T09、T13、T31 | 当前只有 SimAdapter 的即时动作，无法证明实际完成或飞控会话状态 | 按 M2.1 §4–5 落实非阻塞会话、受理与遥测完成分离、抢占与会话释放分离、保护确认、接管及异常脱离。拒绝和超时分别记录，不能静默重获控制。对应 S2–S8 |
| [ ] T33 · P2 SITL 与台架 · T28、T32 | 本次无真实驱动或硬件验收证据 | 逐行执行 S1–S10，保存版本、时间线、实际状态、告警和恢复记录。通过后单独核对拆桨台架。任一关键保护未确认则保留阻塞项 |
| [ ] T34 · P2 联合验证 · T33 | FLY 需要独立现场证据 | 核实设备、人员、环境与监护条件，按 M5 逐机记录同一 Run 的版本、反馈和结果。仿真不能替代现场验收。UI 相关人工展示项留待前端阶段核销 |

## 5　M5 验收追踪表

按原表共 52 行，含 6 个 C、M-C、M-D、FLY、33 个 E 子项（E21 分 A/B）和 10 个 S。下列均为待核销项。“部分”指相关流程已有测试或代码但仍缺断言，“回归”指可直接复用已有实验或夹具重新核验。列出的入口是证据起点，不代表覆盖整行。C1 图层显示、C2 弹窗等前端行为保留原标准，暂缓验收。

IG 和 IA 分别指 tests/integration 下的 test_ground.py 和 test_agent.py。UG、UA、UC 分别指 tests/unit 下的 test_swarm_ground.py、test_swarm_agent.py、test_swarm_common.py。LAB 指 tests/comm_lab/run_m4.py 子命令或 experiment/faults.py 场景。

| 编号 | 场景 | 主责任务 | 现状与入口 | M5 核销条件 |
|---|---|---|---|---|
| C1 | 双机协同区域巡检（混合式） | T26 | 缺基准包，旧混合采样不覆盖巡检 | 1 个 Run 挂载 2 个 participants 与 3 个 instances；takeoff → patrol → land 严格等 wait_done 串行推进；累计带有效期感知；任一机失败绝不报 business_success=true；扁平指标与图层正常展示 |
| C2 | 缺失能力引导启用 | T21 | 部分，IG:100；补三分支和启用失败 | 分别验证：① 缺未安装能力报 3001；② 缺已预装未启用服务/原语报 3002 并弹窗引导；③ 取消零脏状态；④ 确认启用复查通过正常起飞；⑤ 启用失败报 3003 |
| C3 | 独立常驻服务 | T17 | 部分，IA:251；补真实 SDK 观测隔离 | 10 Hz 发布观测不淹没协同消息；服务无需控制权独立运行；主任务启动与结束绝不误停常驻服务；服务崩溃仅发 CAPABILITY_LOST 并清空缓存 |
| C4 | 单主任务互斥 | T07/T22 | 部分，IG:100；补新旧缓存隔离 | 主任务运行期间再次启动第二项主任务被拒返回 5001；结束后可启动新任务，新旧 run_id 与消息/缓存完全隔离 |
| C5 | 部分设备失联与恢复 | T14/T15 | 部分，补等待唤醒和降级终态 | 令单机断连满 5 s，Ground 标 LOST 并单向永久锁存 has_data_gap=true；wait_done 及时结束不死等；通信恢复后保持 HOLDING 绝不自动恢复控权；结束时按 P4 判定 DEGRADED |
| C7 | 第三方算法独立替换 | T04/T27 | 部分，UG:40；补外部独立替换 | 非平台开发人员仅靠 M3 与模板按执行节点预部署新包即可运行，零修改平台源码；篡改源码但保持同版本号触发 4003 |
| M-C | 纯集中式任务 | T25 | 部分，IG:100；移除两端业务包再跑 | 两台 Agent 均未安装业务算法包时仍可正常运行 |
| M-D | 纯分布式最小闭环 | T16/T25 | 部分，补纯端到端协同 | 无 Ground 算法进程时仍可经中转完成 Agent ↔ Agent 协同通信 |
| FLY | 双机联合实飞 | T34 | 待现场验证 | 至少两架真机同场参与同一次 Run，完成拆桨台架前置核对，现场核对逐机状态、版本、控制反馈与结果 |
| E1 | 地空通信中断 3 s 后恢复 | T09 | 部分，IA:221；核对短断联保持 | 未达 5 s LOST，但恢复后依据 Agent 上报 control_state=="HOLDING" 同步状态，须显式 resume 才回 ACTIVE |
| E2 | 地空通信中断 8 s 后恢复 | T07/T14 | 部分，补长断联锁存 | 标记 LOST 并锁存 has_data_gap=true；恢复后保持 HOLDING 须显式 resume |
| E3 | 全部参与设备同时失联 | T07 | 部分，UC:87；补最后一机计时 | 从最后一台进入 LOST 起满 15 s 按 P3 收敛为 FAILED |
| E4 | Agent 心跳正常但飞控遥测冻结 | T02/T31 | 部分，LAB faults.freeze；联验预检 | 源端 sample_seq 不推进时，Ground 准确判为 STALE 并拦截启动预检 |
| E5 | Agent 进程重启 | T07 | 回归，LAB e15；联验旧任务隔离 | agent_boot_id 与 session_id 更新、允许 sample_seq 归 1，旧 run_id 隔离清理 |
| E6 | 并发双击发起两个主任务 | T22 | 补并发 HTTP 双发和锁内复检 | 原子互斥锁确保仅 1 个成功、另 1 个稳定返回 5001 |
| E7 | 重复、延迟、乱序离散控制指令 | T11 | 回归，LAB faults.idempotency；补排队超期 | 同 cmd_id 幂等、乱序/等序号旧 cmd_seq 拒执 6005、本地排队超 ttl_ms 丢弃 |
| E8 | 主任务运行期间依赖的常驻服务崩溃 | T17 | 部分，IA:251；补事件和缓存 | 服务自身 Run 标 FAILED、移除能力、广播 CAPABILITY_LOST，不强杀主任务 |
| E9 | 进程内 primitive 异常抛错或超时 | T12 | 部分，UA:83；补后台异常与急停并发 | 不阻塞核心通信/看门狗/急停主循环，异常原语输出权立即撤销并切 HOLDING |
| E10 | 飞控拒执 HOLD 或未确认进入保护态 | T09 | 部分，UA:104；补受理后未确认 | 区分 SENT / ACCEPTED / CONFIRMED，超时/拒执立即停控置 DETACHED 并报 CRITICAL |
| E11 | 普通控制指令延迟 1.7 s 到达 | T11 | 部分，LAB faults.late_delivery；补 SDK 四态 | 调用端准确拿到 TIMEOUT_UNKNOWN，严禁换新 cmd_id 盲重试 |
| E12 | 网络拥塞后恢复 | T28 | 回归，LAB e12 | 写缓冲高低水位跳过、流通道 abort 重建、echo_age_ms 拦截陈旧帧不交付高频处理器 |
| E13 | /ws/control 重连但旧 /ws/stream 仍活 | T28 | 回归，LAB faults.reconnect | 新 link_session_id 立即关闭旧流，无跨会话串流回调 |
| E14 | Ground 后端强杀冷启动 | T07 | 回归，LAB e14、UG:72 | 新 ground_boot_id 触发旧主任务 REVOKE_AND_STOP 并置 RECONCILING；未收快照确认前绝不解锁 |
| E15 | 双机运行中仅重启 Agent A | T28 | 回归，LAB e15 | 仅重置 A 水位，Ground 发往 B 的 cmd_seq 不归零、不影响 B |
| E16 | 重连期间常驻服务退出或崩溃 | T17 | 回归，LAB e16 | 握手 running_instances 准确同步服务状态与能力集 |
| E17 | RELIABLE peer.msg 丢包/抖动/乱序 | T16 | 部分，LAB e17；正式 SDK 需重验 | 单连接最多重传 1 次；滑动窗口（W=256）乱序补交、跳号拒收、队满不推进窗口；广播保留四态 |
| E18 | 重复 agent_id 错误或相同凭据注册 | T20/T28 | 回归，LAB faults.identity；补 CRITICAL 可见性 | 错误凭据拒绝不顶号；同凭据不同 boot_id 交替顶替报 DUPLICATE_AGENT_CONFLICT；支持单机解除冲突 |
| E19 | 多路并发 RPC 与迟到响应 | T11/T28 | 回归，LAB faults.concurrent | reply_to 准确配对，迟到响应安全丢弃 |
| E20 | 高负载协同消息持续发送 | T28 | 回归，LAB e20 | RELIABLE 独立预算与高水位暂停 P3 生效，心跳与急停延迟受控 |
| E21-A | 旧连接上的紧急请求滞留 | T10 | 回归，LAB e21 旧连接 | 强绑定 link_session_id 与 agent_boot_id，旧连接帧一律丢弃 |
| E21-B | 同连接跨任务切换前后的紧急请求滞留 | T10 | 回归，LAB e21 同连接旧授权 | context_epoch 与显式 scope 校验拦截旧请求，返 6005 (CONTEXT_EPOCH_MISMATCH) |
| E22 | 任务结果传输期间断网或已起新任务 | T19 | 回归，LAB e22；联验正式 SDK | run.result / run.result_ack (STORED \| EXPIRED) 去重，旧结果绝不污染新任务 |
| E23 | 多机启动/放行阶段部分节点失败或超时 | T06 | 部分，IG:170；补放行前零输出 | 全部已启动/已放行节点统一补发幂等 run.stop；分别统计判定、撤权与回收耗时，未清完节点保持 RECONCILING |
| E24 | STARTING 阶段操作员取消 | T06/T07 | 部分，IG:228、391 | 优先响应回收；迟到 READY 不得重新激活任务并补发 run.stop |
| E25 | R1 回收期间立即启动 R2 | T07 | 部分，IG:228、391；核对独立设备解锁 | 未清完节点受 RECONCILING 隔离；停常驻服务或迟到旧任务 run.stop 绝不误清当前主任务授权 |
| E26 | 重放已停止任务的 run.start | T07 | 部分，IG:228；补容量和重启边界 | ended_runs（128 条）覆盖内返 5002；明确验证超容量与重启会话隔离边界 |
| E27 | 启停耗时 250 ms–2 s 期间收到急停 | T10 | 部分，IG:269、IA:152 | 急停读取不被阻塞；异步启动完成时二次复核不重建已撤销授权 |
| E28 | 急停处理器拒执或 Adapter 反馈超时 | T10/T23 | 部分，IA:185；补 REST 四态 | 明确拒绝返 REJECTED；反馈超时不伪报明确拒绝，完成本地撤权置 DETACHED 并按 TIMEOUT_UNKNOWN 核对 |
| E29 | agent_online=true 但 device_connected=false 超 1.5 s | T09/T31 | 部分，IG:341；补源超期与恢复 | 立即停控置 DETACHED 并报 CRITICAL，重连禁止自动恢复旧任务 |
| E30 | 断联期间触发 rc_override 后恢复 | T09 | 部分，IG:341；补断联中介入 | 严禁恢复自主控制 |
| E31 | 同机多常驻服务运行中重启 Ground | T07/T17 | 回归，IG:306 | 按 (agent_id, run_id) 恢复表完整重新登记全部服务不丢失 |
| E32 | 原语被抢占后的残留异步输出 | T12 | 部分，IG:341；补长时原语异步残留 | 被失效的 motion_token 全部拦截 |
| S1 | 正常上线与未知态核对 | T31/T33 | 待 SITL | agent_online、device_connected、FRESH 正常；flight_health.failsafe 如实为 null |
| S2 | 解锁与起飞确认 | T32/T33 | 待 SITL | 显式 arm → takeoff，结合 flight_phase 与高度容差确认到位 |
| S3 | 非阻塞进出 Offboard | T32/T33 | 待 SITL | 首次速度流平稳进入 OFFBOARD，不重复发服务请求，不阻塞心跳 |
| S4 | 动作抢占不退 Offboard | T32/T33 | 待 SITL | 任务内调用 cancel_motion() 归零速度但保持 OFFBOARD |
| S5 | 全阶段 /drone/control/hold | T32/T33 | 待 SITL | 在 TAKEOFF 上升期和 OFFBOARD 飞行期调用均在 1 s 内切入 HOLD 并确认 in_safe_hold |
| S6 | 降落与二次解锁 | T32/T33 | 待 SITL | 降落后自动释放 Offboard，紧接第二次 arm → takeoff 正常成功 |
| S7 | 模拟人工接管 | T32/T33 | 待 SITL | 切换 POSCTL 后立刻置 rc_override=true、切 DETACHED 且绝不抢杆 |
| S8 | 模拟意外掉出 Offboard | T32/T33 | 待 SITL | 强制切至非人工模式，触发 CONTROL_LOST 告警、切 DETACHED 且不静默重进 |
| S9 | 强杀 ROS Bridge | T31/T33 | 待 SITL | Agent 立刻置 device_connected=false（BRIDGE_DISCONNECTED）停控；重启后换新 session_id 上线 |
| S10 | 强杀飞控驱动节点 | T31/T33 | 待 SITL | 超 1.5 s 触发 ROS_STATE_STALE / PX4_DISCONNECTED，绝不继续发旧控制流 |

## 6　实施时需保留的约束（已与最新冻结文档对齐）

1. **常驻服务恢复摘要来源（已在 M4 §3.2 明确）**：`running_instances` 保持精简字段不重复冗余哈希；Ground 按 `(package_id, version)` 关联同次 `agent.hello` 上报并缓存在当前会话内的 `installed_packages` 核验摘要，Agent 重启或替换连接时清理旧缓存，缺失或不一致拒绝恢复（运行期静态预部署，不做原地热替换）。
2. **`run.start` 上下文字段与兼容（已在 M4 A.2 明确）**：已补充可选字段 `participants`、`capabilities`、`device_profiles`，与不含自身且可能含 `"ground"` 的 `peers` 严格区分；面向未升级旧端时须省略新增键。
3. **基础动作能力归属（方案 B，已在 M0/M2/M3 明确）**：`control.basic` 由 `DeviceAdapter` 原生直供（不作为可停用普通原语插件）；`takeoff / land` 等受理后的异步遥测完成监测与 `control.status` 推送由 Agent 内部仲裁/动作状态跟踪逻辑承担，避免移除 `basic_motion` 后丢失完成反馈。
4. **状态所有权与幂等指纹（已在 M0/M2/M4 明确）**：`control_state` 唯一权威归 `MotionArbitrator`（通信层不得覆写 `DETACHED`）；离散指令三层幂等按 `run_id` 隔离，指纹仅覆盖 `(run_id, capability, action, params)`（排除 `timestamp_ms` 与宿主自增序号），端侧 IPC 与地空控制共享同一幂等与 TTL 语义。
5. **地空 ACK 与放行边界**：地空 `control.ack` 保留两态（`ACCEPTED / REJECTED`），四态交付结果仅用于宿主向 SDK 返回，实际动作终态另走 `control.status`；`run.running` 为单向通知，未收到的节点保持门控，不得仅凭本地 `ACTIVATED` 或 Ground 进入 `RUNNING` 推测设备已放行。
6. **单条非法控制载荷与实验残留隔离**：能识别信封与请求 ID 的非法控制载荷必须独立返 `1001` 不得断开控制连接；清理 `state_sync` 夹带的非法 `event.report` 实验残留前须核对通信实验对 `peer_pongs / peer_seq` 的统计依赖。
7. **注**：关于“HOLDING 期 `1 Hz` 上报 `6003`”与“离散 `cmd_seq` 从 `1` 起始”，属于合理工程建议而非冻结文档硬性条款，实现时可按需采纳但不与冻结红线混淆。

## 7　冻结文档索引

日期为 2026-12-28，时间采用 Notion 返回的 UTC。相同版本号下正文有过修订，复查时同时比对编辑时间。

| 文档 | 最后编辑 UTC |
|---|---|
| [00 · 全局架构总览与白话导读（v2.1 定稿）](https://app.notion.com/p/444f008194df8188b5b1c2206a59ee1e) | 06:09:16.173 |
| [M0 · 系统公共数据契约与状态机（v1.3 定稿）](https://app.notion.com/p/444f008194df818a8d22c67708dc2c63) | 06:34:34.214 |
| [M1 · Ground 地面站详细设计方案（v1.3 定稿）](https://app.notion.com/p/444f008194df81b593b9d9eb3fad91fe) | 06:34:35.802 |
| [M2 · Agent 设备代理详细设计方案（v1.3 定稿）](https://app.notion.com/p/444f008194df81688c74f336e7d5817c) | 06:34:36.484 |
| [M2.1 · 无人机真机接入与飞控适配方案（v1.0 定稿）](https://app.notion.com/p/444f008194df812c94ecc0127bd6618d) | 06:07:43.088 |
| [M3 · SDK 与算法体系详细设计方案（v1.1 定稿）](https://app.notion.com/p/444f008194df819eb81cc207c5b51e11) | 06:34:37.466 |
| [M4 · 通信与数据系统详细设计方案（v1.2 定稿）](https://app.notion.com/p/444f008194df811ba682cb7b898b8e0f) | 06:34:34.837 |
| [M5 · 仿真、真机联调与集成验收方案（v1.0 定稿）](https://app.notion.com/p/444f008194df81b3bf16c9cb7c68c519) | 03:44:13.123 |
