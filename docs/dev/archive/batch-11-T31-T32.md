# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 11`
- **目标任务**：`T31` + `T32` + D09 真机接入教程（节点 5 软件收尾 · 真机遥测与四段链路新鲜度 `S1/S9/S10` + 非阻塞 Offboard 状态机与安全保护 `S2–S8` + 《无人机小白真机接入与局域网 SSH 部署实操手册》）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：`724b68b38f2ff6e1d484d10d0a2779135f582b58`（工作区干净；派单前无业务改动，仅本次派单更新 `docs/dev/HANDOFF.md` 与 `docs/dev/STATE.md`）。
- **验收等级**：**安全关键**（覆盖真机 4 段链路断连保护、非阻塞 Offboard 状态机、`HOLD` 超时衔接、人工接管/失控/飞控保护三类安全异常与假桥 `S1–S10` 全链路闭环，按最高等级验收）。按 `T31`、`T32`、教程交付分项核验，全部满足后整批通过。
- **设计依据**：`M2.1` §2.3/§03/§04/§05/§7.2、`M0` §02–03、`M2` §03–04、`M5` §04、D02/D04/D05/D09、`docs/dev/drone-ws-audit.md`、`docs/phase-0-audit.md` T31–T32。
- **必跑验收命令**：
  ```bash
  env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py faults --trials 1)
  env -u PYTHONPATH conda run -n swarmos python -m py_compile ros_drivers/bridges/uds_server.py ros_drivers/bridges/ros1_bridge.py ros_drivers/bridges/ros2_bridge.py
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本**　HEAD `724b68b38f2ff6e1d484d10d0a2779135f582b58`，以下均未提交。派单已有 `docs/dev/STATE.md` 改动原样保留，`docs/dev/HANDOFF.md` 仅更新状态与本节。
- **改动文件清单**
  - `apps/swarm_agent/adapters/px4_bridge.py` 负责源采样、坐标与健康映射、链路及飞控保护、Offboard 状态和动作边界。
  - `apps/swarm_agent/arbitrator.py` 负责保护状态核验与落地释放。
  - `apps/swarm_agent/daemon.py` 连接故障回调、撤权事件与启动门控。
  - `ros_drivers/bridges/uds_server.py` 使用进程锁、监听探测及文件身份检查处理残留套接字。
  - `tests/unit/test_px4_bridge.py` 补齐旧回执测试的健康和里程计前提，共新增 24 例假桥验证（含本次返工 6 例）。
  - 新增 `docs/guides/real-drone-onboarding.md`，`README.md` 增加入口。
- **核心变更**
  - T31 仅源时间推进才更新序号和采样时间，换 UDS 会话重置序号。三类链路故障按边沿撤权，位置跳变或定位跌落停流。
  - T31 完成 ENU 正逆旋转、偏航与未知健康映射。公共高度须显式标定，非法速度整帧拒绝。
  - T32 稳定后异步单次进入，按会话和 Offboard 代次丢弃迟到结果。抢占只清速，撤权退模式，悬停和降落调用各自服务。
  - T32 复用仲裁器 1 秒 HOLD 确认与撤权机制，分开处理 RC_OVERRIDE、CONTROL_LOST、FAILSAFE。
  - D09 按同仓双 ROS 驱动、配置模板与启动脚本编写 SSH 部署、SITL、台架及排障步骤。
- **返工复测**　本次仅改适配器、Daemon、PX4 测试及本交接单状态与第 2 节。以下 3 条指定复现用例修复前均失败，修复后均通过。
  - 退回 1　`test_offboard_ack_before_telemetry` 连续 3 帧 HOLD 不撤权，确认 OFFBOARD 后再退回 HOLD 立即 CONTROL_LOST。`test_offboard_unconfirmed_timeout` 验证 0.25 秒超时撤权。配置 `adapter_config.offboard_confirm_timeout_s` 默认及上限为 1 秒，退出清除计时与确认标志。
  - 退回 1　`test_offboard_grace_does_not_delay_safety` 另验 3 例，人工接管、飞控保护、离地状态丢失均在宽限期内立即撤权。
  - 退回 2　`test_idle_bridge_reconnect` 验证空闲启动断桥 WARN、重连后设备在线且 IDLE、人工接管锁存 CRITICAL。无任务时仅发事件，保留既有 DETACHED。
- **实跑验证**
  - `env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → 返工后 230 passed，110.86 s。
  - `(cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke)` → 返工后 PASS smoke-1。
  - `(cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py faults --trials 1)` → 初次送审 PASS faults-1，返工未重跑。
  - `env -u PYTHONPATH conda run -n swarmos python -m py_compile ros_drivers/bridges/uds_server.py ros_drivers/bridges/ros1_bridge.py ros_drivers/bridges/ros2_bridge.py` → 初次送审通过，返工未重跑。
  - 初次送审手册 12 段 `bash -n`、2 份 YAML 覆盖示例配置加载及本地链接检查通过。
- **已知边界**　S1–S10 为本机 UDS 假桥，S9 实际 SIGKILL 假桥子进程。未验证 Linux 部署、ROS 构建、PX4 SITL、拆桨台架或实飞。丢弃回执无法撤销已送达 ROS 的动作。
- **下批注意**　请独立复核回执与遥测先后顺序、接管锁存及断桥恢复。T33/T34 待现场留证，当前驱动 failsafe 未知，须飞手全程物理监护。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（返工二次送审独立复核通过；基线 `724b68b38f2ff6e1d484d10d0a2779135f582b58`，工作区改动未提交）
- **逐项证据**：
  - **退回项 1（`offboard_start` 回执早于遥测帧）**：已查 `apps/swarm_agent/adapters/px4_bridge.py`：引入 `_offboard_confirmed` 与 `confirm_timeout`（默认及上限 `1.0 s`），`_leave_offboard()` 完整清理 `_cancel_confirmation()` 与 `_offboard_confirmed`；确认前允许模式滞后，确认后掉出 `OFFBOARD` 或超宽限触发 `CONTROL_LOST`；`rc_override`、`failsafe`、`not armed`、`not in_air` 均零宽限立即触发。
  - **退回项 2（空闲启动阶段断桥污染 `control_state`）**：已查 `apps/swarm_agent/daemon.py`：`_adapter_fault()` 仅在 `self.active` 时调用 `self.motion.detach(reason)`；无活跃主任务时仅上报事件（链路断连 `WARN`，安全锁存 `CRITICAL`），保留既有 `IDLE` 或此前撤权留下的 `DETACHED`。
  - **独立复跑验证**：
    - `env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit/test_px4_bridge.py` → `32 passed in 16.63s`（含全部 6 条返工复测用例）
    - `(cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke)` → `PASS smoke-1`（双机各 80 帧，missed=0，pending=0）
    - `(cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py faults --trials 1)` → `PASS faults-1`
    - `env -u PYTHONPATH conda run -n swarmos python -m py_compile ros_drivers/bridges/uds_server.py ros_drivers/bridges/ros1_bridge.py ros_drivers/bridges/ros2_bridge.py` → 通过
    - `git diff --check` → 通过
  - **全量回归说明**：初次验收独立实跑 `224 passed`；Codex 返工后实跑全量 `tests/unit tests/integration` → `230 passed in 110.86s`（本次返工独立验收未重复跑全量以节省耗时）。
  - **未验证边界**：本机无 Linux ROS/MAVSDK/PX4 SITL 与真机硬件；`S1–S10` 基于本机 UDS 假桥验证，Linux 部署、ROS 编译、PX4 SITL、拆桨台架与双机联合实飞（`T33`/`T34`）待现场完成。
- **退回项**：无。
