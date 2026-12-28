# STATE.md · 开发热记忆（唯一进度真相）

- **初始审计基线**：Git `c23257111c4ff2a6d738848ef6860fc4143358ea`
- **最近已验收批次**：Batch 05 / T11–T15（节点 2 单机动作闭环全量收官，安全关键独立验收通过；基于 `6d4354d` 的未提交工作区，含新增 `packages/swarm_sdk/control.py`、`algo_packages/builtin_primitives/waypoint/`、`tests/integration/test_action_loop.py`，归档见 [batch-05-T11-T15.md](archive/batch-05-T11-T15.md)，尚未提交 Git）
- **最近有记录的完整回归**：基于 `6d4354d` 的未提交工作区，unit + integration 167 passed（0 xfailed），M4 smoke 与 faults --trials 1 通过（Batch 05 独立验收实跑）
- **当前阶段**：阶段 3 · 双机协同与地面接口（节点 1 `T01–T10` 与节点 2 `T11–T15` 已全部完成）
- **当前批次**：待派单（`DRAFT`，下一拟派：`Batch 06` · 节点 3 前半 `T16–T19` 或全量评估）
- **外部真机基线**：`the-ninth-moon/drone_ws` — ROS 1 `master · v2.1-ros1`（优先）/ ROS 2 `ros2-humble · v2.1-ros2`（预留）
- **排除范围**：`web_ui` 前端实现延期；不引入 `drone_server` UDP v2.1 与 `sim_uav`；不改 `docs/m4_experiments/` 历史报告

## 设计与交接

[本地规格索引](../specs/README.md) · [冻结决策](DECISIONS.md) · [当前任务及状态](HANDOFF.md)。日常按派单定位本地章节，不调用 Notion MCP。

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
- 建议先将 Batch 05 已验收改动提交 Git，再由 Gemini 派单 **Batch 06（节点 3 · 双机协同与 SDK 观测/空间：`T16`–`T19`；随后 Batch 07 覆盖地面 REST & `/ws/ui` `T20`–`T24`）**。
