# STATE.md · 开发热记忆（唯一进度真相）

- **代码基线**：Git `c23257111c4ff2a6d738848ef6860fc4143358ea`（`tests/unit + integration` 基线 75 passed，`run_m4.py smoke` 通过）
- **当前阶段**：阶段 1 · 启动与保护（首个退出目标：任一必需节点未完成放行前，全队零有效运动输出）
- **当前批次**：`Batch 02` 待派单（建议目标：`T02` + `T03`）
- **外部真机基线**：`the-ninth-moon/drone_ws` — ROS 1 `master · v2.1-ros1`（优先）/ ROS 2 `ros2-humble · v2.1-ros2`（预留）
- **排除范围**：`web_ui` 前端实现延期；不引入 `drone_server` UDP v2.1 与 `sim_uav`；不改 `docs/m4_experiments/` 历史报告

## Notion 定稿开发文档索引（遇契约疑问按需单篇查阅）

| 模块 | 文档 | URL |
| --- | --- | --- |
| 总览 | 00 · 全局架构总览与白话导读（v2.1） | https://app.notion.com/p/444f008194df8188b5b1c2206a59ee1e |
| M0 | M0 · 系统公共数据契约与状态机（v1.3） | https://app.notion.com/p/444f008194df818a8d22c67708dc2c63 |
| M1 | M1 · Ground 地面站详细设计方案（v1.3） | https://app.notion.com/p/444f008194df81b593b9d9eb3fad91fe |
| M2 | M2 · Agent 设备代理详细设计方案（v1.3） | https://app.notion.com/p/444f008194df81688c74f336e7d5817c |
| M2.1 | M2.1 · 无人机真机接入与飞控适配方案（v1.0） | https://app.notion.com/p/444f008194df812c94ecc0127bd6618d |
| M3 | M3 · SDK 与算法体系详细设计方案（v1.1） | https://app.notion.com/p/444f008194df819eb81cc207c5b51e11 |
| M4 | M4 · 通信与数据系统详细设计方案（v1.2） | https://app.notion.com/p/444f008194df811ba682cb7b898b8e0f |
| M5 | M5 · 仿真、真机联调与集成验收方案（v1.0） | https://app.notion.com/p/444f008194df81b3bf16c9cb7c68c519 |

## T01–T34 进度总表（明细见 `docs/phase-0-audit.md`）

**节点 1 · 启动与保护**
- [x] `T01` P0 基线用例（早放行复现与冻结样例）
- [ ] `T02` P0 身份与遥测（`device_type`、`FlightHealth`、`DeviceInfo`、`run_id`）
- [ ] `T03` P0 消息契约（握手拒绝、非法载荷隔离、清残留、`run.start` 三字段）
- [ ] `T04` P0 清单与按组件预部署（无端侧源码不崩、首节点参考核验）
- [ ] `T05` P0 子进程就绪与上下文（`instance.ready`、集中式 `peers` 为空）
- [ ] `T06` P0 全局启动屏障（`run.running` 放行门控）
- [ ] `T07` P0 停止与清理（`RECONCILING`、多服务 `installed_packages` 核验）
- [ ] `T08` P0 Adapter 契约（`ExecResult`、`in_safe_hold`、`release_control`）
- [ ] `T09` P0 保护与异常退出（`control_state` 唯一权威归仲裁器）
- [ ] `T10` P0 急停时序（P0 优先与结果记录）

**节点 2 · 单机动作闭环**
- [ ] `T11` P0 四态交付与统一幂等（IPC 接 `Ledger`、业务指纹、`cmd_seq`）
- [ ] `T12` P0 基础动作与原语（方案 B：Adapter 直供 `control.basic`）
- [ ] `T13` P0 动作状态回传（异步完成监测 + `control.status`）
- [ ] `T14` P0 事件与退出（`event.push` + `CAPABILITY_LOST` 断连保护）
- [ ] `T15` P0 SDK 动作等待（`WaitResult` + 256 条 LRU 淘汰）

**节点 3 · 双机协同与地面接口**
- [ ] `T16` P0 可靠协同（`topic`、`peer.ack`、广播四态）
- [ ] `T17` P1 服务权限与观测（清单校验、`updated_at_ms`、`latest/wait`）
- [ ] `T18` P0 空间与流语义（`z_mode`、`SWARM_ENU` 拒执 `1003`）
- [ ] `T19` P1 遥测、进度与结果（`get_telemetry_all`、`business_success=None`）
- [ ] `T20` P1 REST 统一错误与设备（M1 A.0–A.2 #1–8）
- [ ] `T21` P1 预检与能力引导（M1 A.3 #9–10、无 `agent` 源码 C2 引导）
- [ ] `T22` P1 启停返回时机（201 `STARTING`、`STOPPING`）
- [ ] `T23` P0 急停与恢复接口（M1 A.3 #12–13）
- [ ] `T24` P1 后端快照与推送（`type/ts_ms/data`、清 `recorded`、冲突事件）

**节点 4 · 仿真交付**
- [ ] `T25` P1 5 套标准模板
- [ ] `T26` P1 C1 第 6 套模板（`patrol_dual_area` + L2 原语）
- [ ] `T27` P1 可复现部署与双机配置
- [ ] `T28` P1 仿真回归与 M5 C/E 核销

**节点 5 · 真机接入（T29 可提前核实）**
- [ ] `T29` P2 上游 `drone_ws` 接口核验与 `/drone/control/hold` 增补
- [ ] `T30` P2 `Px4BridgeAdapter` 与 ROS 1 伴生桥接（UDS JSON Lines）
- [ ] `T31` P2 真机遥测与四段链路新鲜度（`S1/S9/S10`）
- [ ] `T32` P2 真机动作、非阻塞 Offboard 与保护（`S2–S8`）
- [ ] `T33` P2 SITL 与拆桨台架验收
- [ ] `T34` P2 双机联合实飞验收（`FLY`）

## 下一步
- 由 Gemini 派发 **Batch 02：`T02`（身份与遥测）与 `T03`（消息契约）**（可按体量决定合并或拆分）。
