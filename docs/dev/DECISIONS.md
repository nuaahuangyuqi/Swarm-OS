# DECISIONS.md · 已冻结架构与契约红线（冷记忆，仅增不改）

> 本文件记录多轮评审已拍板的硬性定案。新对话直接遵守，不再重复争论。新增定案按 `D09+` 追加 1–3 行。

- **D01 · 核心零 ROS 与环境隔离**：`swarm_common`、`swarm_comm`、`swarm_ground`、`swarm_agent` 核心与 `swarm_sdk` 严禁依赖 ROS 或 MAVSDK；真机通过独立伴生 ROS Bridge 进程 + UDS JSON Lines 接入单一 `Px4BridgeAdapter`（ROS 1 Noetic 优先，ROS 2 Humble 同构预留）。不引入 `drone_server` UDP v2.1 或 `sim_uav`。
- **D02 · 严格字段校验与兼容**：所有线协议对象保持 `extra="forbid", strict=True`。同版本内默认 `null` 可选字段省略与 `null` 等价；跨版本新增可选字段面向未升级旧端时**必须省略该键**（不得发 `null`）。`FlightHealth` 未知值必须填 `null`，严禁填 `false` 冒充健康。
- **D03 · 双层控制状态与 `WaitResult`**：地空 `control.ack` 保持两态（`ACCEPTED / REJECTED`）；宿主向 SDK 返回 `ControlResult` 四态（`TIMEOUT_UNKNOWN` 禁换 ID 盲重试）；动作执行终态经 `control.status` 推送（允许重复、终态不可逆）。`wait_done()` 返回 `WaitResult(status, wait_reason)`，最近 `256` 条 LRU 缓存有效，淘汰后返回 `UNKNOWN_CMD_ID` 且迟到 `RUNNING` 不复活。
- **D04 · 基础动作归属（方案 B）**：`control.basic`（`arm/disarm/takeoff/land/hold`，不含 `goto_enu`）由 `DeviceAdapter` 原生直供，不作为可停用普通原语插件；受理后的异步遥测完成监测与 `control.status` 推送由 Agent 内部仲裁/动作状态跟踪逻辑负责。抢占仅调用 `cancel_motion()`（不退 Offboard），撤权/结束才调 `release_control()`。
- **D05 · `control_state` 唯一权威与异常隔离**：`ACTIVE / HOLDING / DETACHED / IDLE` 由 `MotionArbitrator` 唯一维护，通信层仅上报流过期事实，严禁越权覆写 `DETACHED`。能识别信封与请求 ID 的单条非法控制载荷必须独立返 `REJECTED (1001)`，不得炸断控制连接。
- **D06 · 统一幂等与作用域**：端侧本机 IPC 与地空离散控制共享同一按 `run_id` 隔离的 `Ledger` 幂等与 TTL 校验；载荷指纹仅覆盖 `(run_id, capability, action, params)`（排除 `timestamp_ms` 与宿主自增序号）。Ground 端 `run.activated` 省略或置 `null` `context_epoch`；端侧 Agent 必须携带。
- **D07 · 按组件预部署与集中式能力归属**：Ground 仅对本地存在源码的组件算哈希（缺 `agent` 源码不得阻断启动）；多执行节点以首节点为参考交叉核验 `component_hashes["agent"]`。集中式任务 `ground.required_capabilities` 仍用于核验参与设备；其地面 `SWARM_PEERS` 须为空（从 `Run.instances` 排除自身计算）。冷启动恢复常驻服务按 `(package_id, version)` 关联同次握手 `installed_packages` 核验摘要。
- **D08 · 范围冻结**：M4 传输核心（双通道、P0–P3、写缓冲、`echo_age_ms`、`W=256` 滑动窗口）保持冻结；`web_ui` 前端实现延期；本机 IPC 新增 `event.push` 用于通知 SDK `CAPABILITY_LOST` 与 `PARTICIPANT_STATE_CHANGED`。
- **D09 · 同仓内置双 ROS 飞控驱动与机载部署闭环**：节点 5 将 `the-ninth-moon/drone_ws` 的 ROS 1（`v2.1-ros1`）与 ROS 2（`v2.1-ros2`）底层驱动引入本仓库独立隔离目录（补齐 `/drone/control/hold` 并配套 ROS 1/2 伴生 Bridge），继续严格遵守 D01 核心 Python 零 ROS 运行隔离，不引入 `drone_server`；形成“本地开发仿真 → 局域网 SSH 部署机载 Linux”闭环，并在节点 5 补齐零基础真机接入教程。
- **D10 · 前端升级边界与地图风格统一**：解除 D08 对 `web_ui` 的冻结，以 [design/swarm_os_ui_design.html](../../design/swarm_os_ui_design.html) 为功能与交互参考升级 `apps/web_ui`，并小幅扩展 `GET /api/packages`（新增只读 `package_catalog`）与 `/ws/ui` `ui.telemetry_batch`（补齐 `enu_pose` 等遥测标量）以完整支持实时可视化。保留既有 `CesiumMapEngine` (3D 默认) + `FlatEnuCanvasEngine` (2D) 地图架构、可拖动组网拓扑及暗/亮整体色板，仅将地图配色统一到整体风格；AI 调度严格遵守“自然语言→结构化草案→真实预检+地图预览→人工确认”人在回路红线；机载部署页本批仅做前端界面与真实命令脚本生成，服务端真实 SSH/rsync 执行拆至后续安全关键批次。
