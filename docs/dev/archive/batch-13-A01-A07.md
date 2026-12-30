# HANDOFF.md · 当前批次交接单

- **批次编号**：Batch 13
- **目标任务**：全系统审计首批修复 · `A01`–`A07`（真机 ROS 1/2 驱动、UDS 桥接、`Px4BridgeAdapter` 与 `MotionArbitrator` 飞行安全红线）
- **当前状态**：`ACCEPTED`

## 1. Gemini 派单

- **基线提交与既有改动**：
  - `HEAD`：`5988f0f1d5526208d553e31348144a0ea0b37779`（`main`）
  - **派单前既有工作区未提交改动（必须完整保留，不得回滚或覆盖无关改动）**：
    - 修改：`apps/swarm_agent/arbitrator.py`、`apps/swarm_ground/{api,daemon,link}.py`、`apps/web_ui/src/{App.tsx,style.css,components/{AgentInspector,MissionDrawer,NetworkWorkspace}.tsx}`、`docs/guides/{deployment-guide,real-drone-onboarding}.md`、`ros_drivers/ros1_drone_ws/src/drone_bringup/config/sitl.yaml`、`tests/{integration/test_ground,unit/test_px4_bridge,unit/test_swarm_ground}.py`
    - 新增未跟踪：`algo_packages/main_tasks/manual_control/{manifest.yaml,ground/main.py}`、`apps/swarm_ground/manual.py`、`apps/web_ui/src/components/{FlightSticks,ManualControl}.tsx`、`docs/reports/swarmos-architecture-and-interfaces.md`
    - 本次 Gemini 新增/更新协同文档：`docs/system-audit-2026-12.md`、`docs/dev/HANDOFF.md`、`docs/dev/STATE.md`
- **验收等级**：安全关键
- **设计依据**：
  - 全面审计清单：[docs/system-audit-2026-12.md](../../system-audit-2026-12.md) 中 **`A01`–`A07`**
  - 冻结决策：[DECISIONS.md](../DECISIONS.md) 中 `D01`、`D02`、`D04`、`D05`、`D09`
  - 本地规格：`docs/specs/M2-agent.md` §3.3、§5–6；`docs/specs/M2.1-px4-bridge.md` §2–5
- **目标与完成判据**：
  1. **`A01` ROS 2 坐标反号修复**：`ros_drivers/ros2_drone_ws/src/drone_px4_node/drone_px4_node/frame_transform.py:32` 的 `ros_odom_to_mavsdk_body` 改为 `right = east * math.cos(yaw) - north * math.sin(yaw)`，与 ROS 1 完全一致；新增覆盖 `yaw = 0°/90°/180°/-90°` 的 ROS 1 与 ROS 2 对照单测。
  2. **`A02` Offboard 启停竞态与异常修复**：ROS 1 与 ROS 2 `offboard_stream.py` 引入 `asyncio.Lock` 与代次取消令牌串行化 `start()`/`stop()`，消除 `start()` 在途时 `stop()`/`_hold_async()`/`_land_async()` 跳过停 Offboard 的竞态；`_hold_async()`/`_land_async()` 无条件安全停 Offboard；`_run()` 失败退出时尝试清理 Offboard；`stop()` 不再静默吞掉非预期停 Offboard 失败并假报成功。
  3. **`A03` UDS 断连安全停机与双向写锁**：
     - `ros_drivers/bridges/uds_server.py` 与 `apps/swarm_agent/adapters/px4_bridge.py` 两侧对 UDS `writer.write + drain` 均加 `asyncio.Lock` 串行化，杜绝并发 `drain()` 引发 `AssertionError`；
     - `uds_server.py` `_accept()` `finally` 在有效客户端断连退出时（非已被新客户端无缝顶替，或无论何种断连只要处于 Offboard 且未人工接管/降落）立即发 `base_link` 零速并异步安全触发 `offboard_stop`，避免 20 Hz 空心零速锁死 PX4。
  4. **`A04` `Px4BridgeAdapter.safety_fault` 解除永久锁存**：
     - 区分实时硬件阻塞（`rc_override`、`failsafe`）与单轮任务锁存故障（`takeover_seen`、`control_lost`、`position_fault`）；
     - 空闲态（无活跃授权控制或未在途动作/流控时）不对 `takeover_seen`/`position_fault` 做跨任务永久锁存；
     - 提供显式 `reset_run_faults()`，在 `AgentDaemon.start()` 校验实时硬件安全通过后调用清零上一轮任务锁存位，确保历史接管/定位跳变/掉 Offboard 恢复正常并落地后可再次启动新任务（且 `_emergency()` 仅在当前实时接管/保护或本轮活跃任务已接管时避让）。
  5. **`A05` `Px4BridgeAdapter` 超时链、Offboard 迟到复活、急停断连与背压**：
     - 命令超时对齐 `Driver(8s) < Bridge(9s) < Adapter`（`takeoff`/`land` 至少 `9.5s`，同步 `configs/agent_px4.example.yaml`）；
     - 持有 `_enter_task` 强引用并在 `disconnect()` 取消；`_enter()` 收到过期 `ack.accepted=True` 时若已连通且未被人工/飞控接管则补发 `offboard_stop`；
     - `arbitrator.emergency()` 路径避免先经 `release_control()` 发冗余 `offboard_stop` 与紧随的 `hold`/`land` 并发打架；
     - `_emergency()` 在 `not self.device_connected` 时明确返回 `False`（`REJECTED`，不伪造 `TimeoutError`/`TIMEOUT_UNKNOWN`）；
     - `send_stream()` 检查写缓冲高水位，超限时拒帧告警而非无限堆积。
  6. **`A06` `MotionArbitrator` 流抢占与动作监控修复**：
     - `stream()` 将载荷校验、限幅与底层/适配器可用性门控前置到 `_interrupt()` 之前，确保无效或未满足 Offboard 条件的流帧绝不打断正在执行的 `takeoff`/原语，也不污染 `self.source`；
     - `_monitor()` 优先检测 `failsafe` 并报 `FAILED("飞控保护已触发")`（不再被 `is_valid()` 拦截成 `CANCELLED`）；短时 `!device_connected`（<1.5s 看门狗阈值）不提前 `_interrupt()` 中断在空动作监控；
     - 既有未提交改动中的 SITL 起飞稳定悬停 2s 判据改用 `monotonic()` 并仅在新 `sample_seq` 到达时推进计时，避免墙钟 NTP 跳变误杀；
     - `land` 在 `flight_phase == "ground"` 且 `landed is True` 且 `not sample.in_air` 时豁免 `0.1m` 气压漂移（保留无 `flight_phase` 仿真场景的 `abs(rel_alt_m) <= 0.1` 判定）；`takeoff` 真机容差按适配配置可调（默认保留严格容差不破坏既有 SITL 用例）。
  7. **`A07` ROS 2 SITL 容差、`ros1_bridge` 急停隔离与 `start.sh` 信号清理**：
     - `ros_drivers/ros2_drone_ws/src/drone_bringup/config/sitl.yaml` 同步 `sitl_takeoff_altitude_acceptance_m: 0.05`；
     - `ros_drivers/bridges/ros1_bridge.py` 为 `hold`/`land` 使用独立专用 `ThreadPoolExecutor`，避免普通阻塞服务饿死急停；
     - `ros_drivers/bridges/start.sh` 增加 `TERM`/`INT` trap 并在 `cleanup()` 中防重入，确保收到 `SIGTERM` 时完整回收 `bridge` 与 `driver` 无孤儿进程。
- **涉及范围**：
  - `ros_drivers/ros1_drone_ws/src/drone_px4_node/drone_px4_node/{offboard_stream.py,node.py}`
  - `ros_drivers/ros2_drone_ws/src/drone_px4_node/drone_px4_node/{frame_transform.py,offboard_stream.py,node.py}`
  - `ros_drivers/ros2_drone_ws/src/drone_bringup/config/sitl.yaml`
  - `ros_drivers/bridges/{uds_server.py,ros1_bridge.py,start.sh}`
  - `apps/swarm_agent/{arbitrator.py,daemon.py,adapters/base.py,adapters/px4_bridge.py}`
  - `configs/agent_px4.example.yaml`
  - 对应单元测试：`tests/unit/test_px4_bridge.py`、`tests/unit/test_swarm_agent.py`
- **明确不做 / 禁止项**：
  - 禁止改动 `apps/swarm_ground/`、`apps/web_ui/`、`packages/swarm_comm/`、`packages/swarm_common/`、`packages/swarm_sdk/`、`algo_packages/`；
  - 不得破坏 `D01`/`D02`；不得回滚或修改工作区中已有的无关未提交改动；不新增第三方依赖。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit/test_px4_bridge.py tests/unit/test_swarm_agent.py
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  bash -n ros_drivers/bridges/start.sh
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本**：HEAD `5988f0f1d5526208d553e31348144a0ea0b37779`，未提交。第 1 节列出的既有修改与 7 个未跟踪文件均保留。本批在既有 arbitrator.py、test_px4_bridge.py 上增量修改，共 15 个实现、配置和测试文件，另更新本交接单，无新增文件。
- **改动文件清单**
  - `ros_drivers/ros{1,2}_drone_ws/src/drone_px4_node/drone_px4_node/{node,offboard_stream}.py`：串行启停与失败清理，悬停/降落等候停流。
  - `ros_drivers/ros2_drone_ws/src/drone_px4_node/drone_px4_node/frame_transform.py`：修正 FRD 横向符号。
  - `ros_drivers/ros2_drone_ws/src/drone_bringup/config/sitl.yaml`：仿真到达容差 0.05 m。
  - `ros_drivers/bridges/{uds_server.py,ros1_bridge.py,start.sh}`：写锁、断连停流、急停线程池、信号清理。
  - `apps/swarm_agent/adapters/px4_bridge.py`、`configs/agent_px4.example.yaml`：会话、故障、流预检、超时及真机容差。
  - `apps/swarm_agent/{daemon,arbitrator}.py`：任务复位、抢占、急停、动作终态。
  - `tests/unit/{test_px4_bridge,test_swarm_agent}.py`：驱动桩、真实 UDS、故障恢复、动作监控与子进程信号回归。
- **核心变更**
  - A01/A02：两端四向偏航一致。停流先作废启动代次，停机 RPC 失败向上返回，推流异常尝试清理。
  - A03/A07：双端串行 write/drain，当前客户端异常退出时按控制模式归零退控，避让人工接管、保护及降落。ROS 1 急停独立执行，脚本回收两个子进程。
  - A04：实时保护始终阻止授权。历史任务锁存只在新主任务通过检查且落地上锁后清除，原任务不恢复。
  - A05：起降等待至少 9.5 s，迟到受理同会话补停，背压拒帧。PX4 急停避免重复退控，写前断连拒绝，发出后超时保持未知。
  - A06：流预检前置，保护优先报失败，普通短时闪断保留动作监控。SITL 以新样本和单调时钟判稳，明确落地允许气压漂移，真机 takeoff_tolerance_m 默认 0.1 m。
- **A02 返工（第 3 节唯一退回项）**：仅修改两套驱动的 `offboard_stream.py`、`node.py` 和 `tests/unit/test_px4_bridge.py`，无新增文件。
  - 归零异常记 warning，仍等待实际停流结果。显式 offboard(False) 如实返回退控失败。
  - hold/land 等待停流同步后隔离退控异常，继续调用飞控保护动作，动作本身的失败仍向上传递。
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit/test_px4_bridge.py -k 'driver_hold_release_and_disconnect or driver_axes_and_offboard_races'`：双端 4 例修复前全部失败，修复后全部通过。
- **实跑验证**
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit/test_px4_bridge.py tests/unit/test_swarm_agent.py`：返工串行复跑 56 passed（29.81 s）。
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration`：返工全量 243 passed（128.36 s），含 SIGTERM。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)`：PASS smoke-1，16 RPC，双机 missed=0、pending=0。
  - `bash -n ros_drivers/bridges/start.sh` 通过，批内文件 `git diff --check` 通过。
- **已知边界**：本地 ROS/MAVSDK 使用桩，未部署远端，未运行真实 ROS、PX4 SITL 或真机飞行。信号测试在 macOS Bash 3.2 执行。
- **下批注意**：请 Gemini 复核 A02 双端异常路径。明确 UDS/ROS/PX4 断链仍按 M2.1 §5.3 立即撤权，不套用一般闪断宽限。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`
- **逐项证据**：
  - **基线与送审版本**：`HEAD` 为 `5988f0f1d5526208d553e31348144a0ea0b37779`（工作区未提交）；派单前既有未提交改动完整保留；本批 15 个改动文件均在范围内，零越界。
  - **初审通过项（`A01`, `A03`–`A07`）**：ROS 2 横向速度公式修正、UDS 双向 `asyncio.Lock` 与断连 `_stop_abandoned`、`Px4BridgeAdapter` 实时/任务锁存故障分离与复飞复位、起降 `>=9.5s` 超时与 `_enter_task` 过期补停/写缓冲背压/写前断连 `REJECTED`、`MotionArbitrator` 流预检前置/`failsafe` 优先报 `FAILED`/单调时钟 SITL 稳态判定/真机落地漂移豁免、ROS 2 `sitl.yaml` `0.05`、`ros1_bridge` 独立急停线程池、`start.sh` `TERM`/`INT` 信号回收均已逐行核验通过。
  - **返工复核项（`A02` 退回项）**：
    - ROS 1/2 `offboard_stream.py` `_stop_locked()` 已对 `await self._zero()` 独立捕获 `Exception` 记 warning，不再因归零报错掩盖 `offboard.stop()` 结果；
    - ROS 1/2 `node.py` 已提取 `_stop_before_protection()`，`_hold_async()`/`_land_async()` 等待 `self._offboard.stop()` 同步并隔离其异常后继续执行 `system.action.hold()`/`land()`；`_offboard_control(False)` 仍如实向上返回失败；
    - `tests/unit/test_px4_bridge.py` 已在 `test_driver_axes_and_offboard_races` 与 `test_driver_hold_release_and_disconnect` 中补齐双端 4 例正反断言（归零失败仍成功停流、停流失败仍执行 `hold`/`land`、显式 `offboard(False)` 返回失败）。
  - **Gemini 独立复跑结果（返工后）**：
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit/test_px4_bridge.py tests/unit/test_swarm_agent.py` → **56 passed in 29.43s**
    - `bash -n ros_drivers/bridges/start.sh` → 通过
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → **PASS**（双机 `missed=0`, `pending=0`）
    - `git diff --check 5988f0f -- apps/swarm_agent ros_drivers configs/agent_px4.example.yaml tests/unit/test_px4_bridge.py tests/unit/test_swarm_agent.py` → 零告警
    - Codex 返工全量 `tests/unit tests/integration` → **243 passed (128.36s)**
  - **未验证边界**：未在真实 Linux ROS 1/2、PX4 SITL 或真机硬件执行（留待现场 `T33`/`T34`）。
- **退回项**：无。
