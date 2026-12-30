# STATE.md · 开发热记忆（唯一进度真相）

- **初始审计基线**：Git `c23257111c4ff2a6d738848ef6860fc4143358ea`
- **最近已验收批次**：Batch 17 / 全系统审计第五批（最终收尾）`A35`–`A36`、`A40`–`A47`（工作区未提交，基线 `5988f0f`，归档见 [batch-17-A35-A36-A40-A47.md](archive/batch-17-A35-A36-A40-A47.md)）
- **最近有记录的完整回归**：`Batch 17` 验收（基线 `5988f0f` 未提交）：unit + integration **295 passed**（138.70s，较审计起点新增 61 个安全与边界用例）；Gemini 独立复跑目标后端/SDK 测试 **134 passed**（50.74s）；`apps/web_ui` `tsc --noEmit` + `vite build` 55 模块 0 错误；M4 `smoke` **PASS**（双机 `missed=0`）；M4 `faults` **PASS 3/3**（Batch 15 复跑，核心传输未再改）；`git diff --check` 零告警
- **当前阶段**：阶段 5 · 真机接入（全系统审计 47/47 项缺陷经 Batch 13–17 已全部验收清零，清单见 [system-audit-2026-12.md](../system-audit-2026-12.md)；仅剩现场 `T33`/`T34` 及可选服务端 SSH 部署通道）
- **当前批次**：待派单（建议先统一提交当前工作区 `manual_control` + Batch 13–17 全部已验收改动，随后依 [real-drone-onboarding.md](../guides/real-drone-onboarding.md) 推进现场 `T33`/`T34`）
- **真机驱动基线（D09）**：`the-ninth-moon/drone_ws` — ROS 1 `master · v2.1-ros1` + ROS 2 `ros2-humble · v2.1-ros2`（按路线 A，节点 4 仿真收口后于节点 5 一并引入本仓库独立隔离目录，配套 ROS 1/2 Bridge 与小白接入教程）
- **排除范围**：不引入 `drone_server` UDP v2.1 与 `sim_uav`；不改 `docs/m4_experiments/` 历史报告；本批不在 Ground 端开放服务端 SSH/shell 执行接口

## 设计与交接

[本地规格索引](../specs/README.md) · [冻结决策](DECISIONS.md) · [全系统审计清单](../system-audit-2026-12.md) · [当前任务及状态](HANDOFF.md)。日常按派单定位本地章节，不调用 Notion MCP。

## T01–T34 进度总表（明细见 `docs/phase-0-audit.md`）

**节点 1 · 启动与保护**
- [x] `T01` P0 基线用例（早放行复现与冻结样例）
- [x] `T02` P0 身份与遥测（`device_type`、`FlightHealth`、`DeviceInfo`、`run_id`）
- [x] `T03` P0 消息契约（握手拒绝、非法载荷隔离、清残留、`run.start` 三字段）
- [x] `T04` P0 清单与按组件预部署（无端侧源码不崩、首节点参考核验）
- [x] `T05` P0 子进程就绪与上下文（`instance.ready`、集中式 `peers` 为空）
- [x] `T06` P0 全局启动屏障（`run.running` 放行门控）
- [x] `T07` P0 停止与清理（`RECONCILING`、多服务 `installed_packages` 核验）
- [x] `T08` P0 Adapter 契约（`ExecResult`、`in_safe_hold`、`release_control`）
- [x] `T09` P0 保护与异常退出（`control_state` 唯一权威归仲裁器）
- [x] `T10` P0 急停时序（P0 优先与结果记录）

**节点 2 · 单机动作闭环**
- [x] `T11` P0 四态交付与统一幂等（IPC 接 `Ledger`、业务指纹、`cmd_seq`）
- [x] `T12` P0 基础动作与原语（方案 B：Adapter 直供 `control.basic`）
- [x] `T13` P0 动作状态回传（异步完成监测 + `control.status`）
- [x] `T14` P0 事件与退出（`event.push` + `CAPABILITY_LOST` 断连保护）
- [x] `T15` P0 SDK 动作等待（`WaitResult` + 256 条 LRU 淘汰）

**节点 3 · 双机协同与地面接口**
- [x] `T16` P0 可靠协同（`topic`、`peer.ack`、广播四态）
- [x] `T17` P1 服务权限与观测（清单校验、`updated_at_ms`、`latest/wait`）
- [x] `T18` P0 空间与流语义（`z_mode`、`SWARM_ENU` 拒执 `1003`）
- [x] `T19` P1 遥测、进度与结果（`get_telemetry_all`、`business_success=None`）
- [x] `T20` P1 REST 统一错误与设备（M1 A.0–A.2 #1–8）
- [x] `T21` P1 预检与能力引导（M1 A.3 #9–10、无 `agent` 源码 C2 引导）
- [x] `T22` P1 启停返回时机（201 `STARTING`、`STOPPING`）
- [x] `T23` P0 急停与恢复接口（M1 A.3 #12–13）
- [x] `T24` P1 后端快照与推送（`type/ts_ms/data`、清 `recorded`、冲突事件）

**节点 4 · 仿真交付**
- [x] `T25` P1 5 套标准模板
- [x] `T26` P1 C1 第 6 套模板（`patrol_dual_area` + L2 原语）
- [x] `T27` P1 可复现部署与双机配置
- [x] `T28` P1 仿真回归与 M5 C/E 核销

**节点 5 · 真机接入（T29 可提前核实）**
- [x] `T29` P2 上游 `drone_ws` 接口核验与 `/drone/control/hold` 增补
- [x] `T30` P2 `Px4BridgeAdapter` 与 ROS 1 伴生桥接（UDS JSON Lines）
- [x] `T31` P2 真机遥测与四段链路新鲜度（`S1/S9/S10`）
- [x] `T32` P2 真机动作、非阻塞 Offboard 与保护（`S2–S8`）
- [ ] `T33` P2 SITL 与拆桨台架验收
- [ ] `T34` P2 双机联合实飞验收（`FLY`）

## 下一步
- 全系统深度审计全部 **47/47** 项缺陷（14 P0 + 22 P1 + 11 P2）经 **Batch 13–17** 五个批次均已独立验收通过并归档（`HANDOFF.md` 已重置为 `DRAFT`）。建议先对当前工作区做一次规整提交（含单机手动控制 `manual_control` 与 Batch 13–17 审计修复，注意核对 `configs/*.yaml` 已被 `.gitignore` 排除、不提交真实凭据），随后按 [real-drone-onboarding.md](../guides/real-drone-onboarding.md) 推进现场 `T33`（Linux PX4 SITL 与拆桨台架验收）及 `T34`（双机联合实飞验收）。
