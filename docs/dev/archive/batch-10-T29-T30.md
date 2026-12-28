# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 10`
- **目标任务**：`T29` + `T30`（节点 5 前半 · 同仓引入并核验 `drone_ws` ROS 1 / ROS 2 双飞控驱动 + 补齐 `/drone/control/hold` + `Px4BridgeAdapter` UDS 桥接骨架与 ROS 1/2 伴生桥接）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：`bfc0d7485481e48d6ce65a8618bcd8f946bd466c`（工作区干净；派单前无业务改动，仅本次派单更新 `docs/dev/HANDOFF.md` 与 `docs/dev/STATE.md`）。
- **验收等级**：**安全关键**（涉及真机底层飞控驱动 `/drone/control/hold` 安全增补及 `Px4BridgeAdapter` UDS 链路会话/超时/重连隔离，按最高等级验收）。按 `T29`、`T30` 分项给出结论，两项全部满足后整批通过。
- **设计依据**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T29 | [M2.1](../specs/M2.1-px4-bridge.md) §01（1.1–1.3），D01、D09，`docs/phase-0-audit.md` T29 | 引入 `the-ninth-moon/drone_ws` ROS 1（`v2.1-ros1` · `4e1b221de8ebc1d0ee2c62f2b30ac886ed5a9248`）与 ROS 2（`v2.1-ros2` · `85ff4008eed9aacaf8cfef4871f556b5f2ea3588`）至独立隔离目录（移除嵌套 `.git`），逐项核验 `/drone/*` 实际接口，补齐必加 `/drone/control/hold`（`Trigger`）及 §1.3 建议项，严禁引入 `drone_server` |
  | T30 | [M2.1](../specs/M2.1-px4-bridge.md) §02（2.1–2.3）、§07（7.1），D01、D09，`docs/phase-0-audit.md` T30 | `AgentConfig` 补 `adapter_config`、`AgentDaemon` 支持 `adapter_type="px4_bridge"`（允许 `source_type="real" | "sim"`，禁 `real+sim`）、纯 Python `Px4BridgeAdapter` UDS JSON Lines 客户端（连接/请求回执关联/超时/退避重连/会话代次 `session_gen`）、独立伴生 ROS 1 & ROS 2 Bridge 与示例配置、假桥闭环测试 |

- **目标与完成判据**：
  1. **`T29` 同仓引入与核验 `drone_ws`（ROS 1 + ROS 2，按 D09）**：
     - **引入源码至独立隔离目录**：从 `https://github.com/the-ninth-moon/drone_ws.git` 分别拉取精确基线并去 `.git` 存为仓库源码：
       - `ros_drivers/ros1_drone_ws/` ← `v2.1-ros1`（`4e1b221de8ebc1d0ee2c62f2b30ac886ed5a9248`）
       - `ros_drivers/ros2_drone_ws/` ← `v2.1-ros2`（`85ff4008eed9aacaf8cfef4871f556b5f2ea3588`）
       - **严禁引入 `drone_server`、UDP v2.1 地面站或 `sim_uav`**；保留原仓库版权/许可证文件并记录精确来源提交。
     - **接口核验与最小增补（M2.1 §1.3）**：
       - 在 ROS 1 与 ROS 2 两套驱动上，按 M2.1 §1.3 零破坏性补齐：
         1. **必加 `/drone/control/hold` 服务（`std_srvs/Trigger`）**：依次清空内部速度命令缓存 → 若 Offboard 推流活跃则停止 Offboard → 调用飞控原生 `HOLD` 悬停动作；
         2. **建议同步项**：核查并补齐“降落上锁后自动释放 Offboard 推流”与“飞控断连瞬间清空 `flight_phase` 为 `""`”（若上游已具备则核实并记录，不重复改动）；
       - 核查两套驱动所有 `/drone/state`、`/drone/telemetry/{odometry,gps/fix,battery}` 与 `/drone/control/{arm,takeoff,land,hold,offboard,cmd_vel}` 的真实消息/服务字段名与类型。
     - **核验记录文档**：新增 `docs/dev/drone-ws-audit.md`，记录：ROS 1/2 上游精确提交与差异、每个 `/drone/*` 话题与服务的真实字段与类型、`/drone/control/hold` 与建议项改动位置、以及已知限制（`failsafe_known=false`、无独立遥控器接管信号、遥测频率等）。
  2. **`T30` `Px4BridgeAdapter` 桥接骨架、配置与 ROS 1/2 伴生 Bridge**：
     - **配置与装配（零破坏既有配置）**：
       - `apps/swarm_agent/config.py`：`AgentConfig` 新增可选 `adapter_config: dict = field(default_factory=dict)`（兼容省略该字段的现有 `configs/agent*.example.yaml`）；
       - `apps/swarm_agent/daemon.py`：支持按 `adapter_type` 创建适配器——`("sim", "sim")` 创建 `SimAdapter`，`adapter_type == "px4_bridge"`（`source_type` 允许 `"real"` 或 `"sim"`）创建 `Px4BridgeAdapter(config.local_frame_offset, config.adapter_config, device_id=config.device_id, agent_id=config.agent_id, source_type=config.source_type)`；其他非法组合（如 `("real", "sim")` 或未知 `adapter_type`）继续明确抛 `ValueError`；
       - 新增 `configs/agent_px4.example.yaml`（对齐 M2.1 §7.1，使用占位凭据，含 `device_type: "uav"`、`adapter_type: "px4_bridge"` 与完整 `adapter_config` 示例）。
     - **纯 Python `Px4BridgeAdapter`（`apps/swarm_agent/adapters/px4_bridge.py`）**：
       - **严禁导入任何 ROS 库、严禁拉起 ROS 子进程**；遵循 `DeviceAdapter` 协议；
       - 落地 M2.1 §2.2–2.3 UDS JSON Lines 客户端通信核心：
         - 异步连接 `bridge_socket`（非阻塞后台连接/接收任务，UDS 断开立即清 `device_connected=False`、取消/失败全部在途 `req_id`、重置内部状态并以 `0.5 s → 1 s → 2 s` 退避重连，每次重连递增 `session_gen`）；
         - 落地 `cmd` / `cmd_ack` 请求-回执 `req_id` 关联、超时保护（`cmd_timeout_s`）、迟到/未知 `req_id` 与非法 JSON 行安全隔离（不炸断事件循环）；
         - 落地 `state` 帧接收缓存与 `cmd_vel` 单向帧发送骨架（完整的 4 段新鲜度事件细节、坐标变换与非阻塞 Offboard 三态状态机留待下批 `T31–T32` 深化，但本批 `sample()` / `execute()` / `emergency_hold()` / `emergency_land()` / `send_stream()` 须能经 UDS 假桥正常跑通基础收发与回执）。
     - **独立伴生 ROS 1 & ROS 2 Bridge（`ros_drivers/bridges/`）**：
       - 抽出纯 Python 无 ROS 依赖的公共 UDS JSON Lines 服务端与消息拼装模块（如 `ros_drivers/bridges/uds_server.py`，监听固定 UDS 路径、支持单客户端替换/断连清理、20 Hz 节流推 `state` 帧、将 `cmd` / `cmd_vel` 派发给回调并回传 `cmd_ack`），确保核心转发逻辑可在 macOS 纯 Python 下直接单测；
       - 提供极薄的 `ros_drivers/bridges/ros1_bridge.py`（对接 `ros1_drone_ws` 真实 `/drone/*` 消息与服务）和 `ros_drivers/bridges/ros2_bridge.py`（对接 `ros2_drone_ws` 真实 `/drone/*` 消息与服务），并配最小 launch / 启动示例脚本（启动归属严格遵守 M2.1 §2.1：伴生进程随 ROS 侧启停，不从 `swarm_agent` 拉起）；对两份脚本做语法（`py_compile`）及基于 mock ROS 桩的映射测试。
- **涉及范围**：
  - 新增 `ros_drivers/ros1_drone_ws/`、`ros_drivers/ros2_drone_ws/`（引入并按 §1.3 做最小补丁）
  - 新增 `ros_drivers/bridges/`（`uds_server.py`、`ros1_bridge.py`、`ros2_bridge.py` 及最小 launch/启动模板）
  - 新增 `docs/dev/drone-ws-audit.md`
  - 修改 `apps/swarm_agent/{config.py, daemon.py}`、新增 `apps/swarm_agent/adapters/px4_bridge.py`
  - 新增 `configs/agent_px4.example.yaml`
  - 新增单元测试与 UDS 假桥集成测试（如 `tests/unit/test_px4_bridge.py`）
- **明确不做 / 禁止项**：
  - 不做 `T31`（四段链路完整新鲜度事件、四元数/偏置数学细节、`FlightHealth` 全量 `S1/S9/S10` 边界）与 `T32`（非阻塞 Offboard 三态状态机、三类异常真值表 `S2–S8`）的全部收尾，也**不做 `T33`/`T34` 实飞**；本批先把驱动、配置、UDS 通信骨架与 ROS 1/2 伴生 Bridge 夯实；
  - 严禁引入 `drone_server` / UDP v2.1 / `sim_uav`；
  - 严禁在 `packages/*` 或 `apps/swarm_agent/*` 核心导入 ROS 库；
  - 严禁改动 `apps/web_ui`、`docs/m4_experiments`、`environment.yml`，不新增第三方依赖，不改 M4 核心传输机制（D08），不弱化 `extra="forbid", strict=True`。
- **测试场景**：
  - `T29`：检查 `ros1_drone_ws` 与 `ros2_drone_ws` 无嵌套 `.git`、含 `/drone/control/hold` 补丁且 Python/C++ 源码静态检查无明显语法错（Python `py_compile` 通过；若 C++ 节点，核对头文件/CMake/服务声明与回调完整性）；核对 `docs/dev/drone-ws-audit.md` 字段清单与源码一致。
  - `T30`：
    - `AgentConfig` 兼容旧 YAML 与新增 `configs/agent_px4.example.yaml`；`AgentDaemon` 校验 `sim+sim`、`real+px4_bridge`、`sim+px4_bridge` 放行，`real+sim` 与未知 `adapter_type` 抛 `ValueError`；
    - `Px4BridgeAdapter` 连接真实本机 UDS 假桥（`uds_server.py`）：验证状态帧接收、`cmd` / `cmd_ack` `req_id` 精确配对、并发/迟到 `req_id` 丢弃、命令超时保护、非法 JSON 行隔离、UDS 断开立即置 `device_connected=False` 并取消在途请求、按 `0.5 → 1 → 2` 退避自动重连并递增 `session_gen`；
    - `ros1_bridge.py` / `ros2_bridge.py` 语法通过（`py_compile`），并用 mock ROS 桩验证 `/drone/state`、`/drone/telemetry/*` 到 UDS `state` 帧及 UDS `cmd`/`cmd_vel` 到 `/drone/control/*`（含 `/drone/control/hold`）的转发契约；
    - 静态断言 `apps/swarm_agent` 与 `packages/` 不导入 `rospy`/`rclpy`。
- **必跑验收命令**：
  ```bash
  env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke)
  env -u PYTHONPATH conda run -n swarmos python -m py_compile ros_drivers/bridges/uds_server.py ros_drivers/bridges/ros1_bridge.py ros_drivers/bridges/ros2_bridge.py
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本** HEAD `bfc0d7485481e48d6ce65a8618bcd8f946bd466c`。以下改动均未提交。派单已有 HANDOFF 和 STATE 改动，保留 STATE，本文件只改状态及第 2 节。
- **文件与职责**
  - 新增 `ros_drivers/{ros1_drone_ws,ros2_drone_ws}/src/` — 两套上游驱动、消息和启动包，共 49 文件。
  - 新增 `ros_drivers/bridges/{uds_server.py,ros_mapping.py}` — 单客户端 UDS、状态组帧和 ROS 公共映射。
  - 新增 `ros_drivers/bridges/{ros1_bridge.py,ros2_bridge.py,start.sh}` — ROS 版本适配及伴生启动脚本。
  - 修改 `apps/swarm_agent/{config.py,daemon.py}` — 可选配置、设备组合校验与装配。
  - 新增 `apps/swarm_agent/adapters/px4_bridge.py`、`configs/agent_px4.example.yaml` — 纯 Python 客户端和占位配置。
  - 新增 `tests/unit/test_px4_bridge.py`、`docs/dev/drone-ws-audit.md` — 本机 UDS、ROS 桩、驱动回调测试与源码审计。
- **分项结论**
  - T29 已实现。两个标签解析提交与派单一致。仅提取完整 src，排除 UDP 客户端及管理工具，保留 MIT 声明，无嵌套 Git。
  - 两版 Trigger HOLD 按清缓存、停活跃流、原生 HOLD 顺序执行。上锁释放和断连清阶段仅补 ROS 1，ROS 2 原有。速度实际路径为 `/drone/cmd_vel`。
  - T30 已实现骨架。Agent 只连本机 UDS，ROS 进程推送约 20 Hz，按 req_id 匹配，断连失败在途请求，按 0.5/1/2 s 退避并更换遥测会话。
  - 支持 sim+sim 和 real/sim+px4_bridge，保留旧配置，核心无 ROS/MAVSDK 导入。未修改依赖、前端和 M4。
- **实跑验证**
  - `env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` — 206 passed / 98.93 s，含 8 个新增用例。
  - `(cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke)` — PASS，16 RPC 最大 3.646 ms，双机 missed/pending 均为 0。
  - `env -u PYTHONPATH conda run -n swarmos python -m py_compile ros_drivers/bridges/uds_server.py ros_drivers/bridges/ros1_bridge.py ros_drivers/bridges/ros2_bridge.py` — 通过。
  - `python -m compileall -q ros_drivers`（swarmos）、`bash -n ros_drivers/bridges/start.sh`、`git diff --check` 通过。按 git ls-files 清单逐文件比对，24+25 文件仅两版 node.py、ROS 1 offboard_stream.py 不同。
- **边界** 本机无 ROS 运行时，未验证 catkin/colcon、真实 ROS/MAVSDK、SITL 或实飞。UDS 超时不能撤回已派发的服务。驱动未提供独立接管信号，failsafe 未知。
- **下批注意** T31 补齐坐标、来源时效和故障事件，T32 实现 Offboard 状态机与安全保护；本批不自动进入 Offboard，不具备实飞放行条件。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（按**安全关键**等级独立验收，`T29` 与 `T30` 全部通过）
- **逐项证据**：
  - **基线、隔离与范围核对**：
    - `git rev-parse HEAD` = `bfc0d7485481e48d6ce65a8618bcd8f946bd466c`，与派单基线一致；`ros_drivers/` 无任何嵌套 `.git` 目录；未引入 `drone_server` / UDP v2.1 / `sim_uav`；`apps/web_ui`、`docs/m4_experiments`、`environment.yml` 零改动；`git diff --check` 无异常。
    - 零 ROS 依赖核查：`grep` 与 `test_config_and_isolation` AST 遍历全数确认 `apps/swarm_agent/` 与 `packages/` 无任何 `rospy`、`rclpy`、`mavsdk` 导入。
  - **`T29`（同仓引入与核验 `drone_ws` ROS 1/2 + `/drone/control/hold` 补丁）**：
    - 核查 `docs/dev/drone-ws-audit.md`、ROS 1 `node.py` & `offboard_stream.py`、ROS 2 `node.py`：
      - 两套驱动来源提交与标签精确吻合（`v2.1-ros1` = `4e1b221`、`v2.1-ros2` = `85ff400`），MIT 声明原样保留；
      - 两套驱动均新增 `/drone/control/hold`（`Trigger`），严格按“清 `CommandStore` → 校验连接 → 停活跃 Offboard → 调原生 `system.action.hold()`”顺序实现；
      - ROS 1 同步补齐 `OffboardStream.active` 只读属性、上锁异步释放 Offboard 与断连清空 `flight_phase`（ROS 2 原生已具备）；
      - 准确发现并记录上游真实接口差异（速度订阅实际路径 `/drone/cmd_vel`、`Takeoff` 响应字段为 `accepted`、`battery.percentage` 为 `0–1` 比例），避免后续联调踩坑；`test_driver_hold_release_and_disconnect[1/2]` 直接加载两份真实 `node.py` 验证回调顺序。
  - **`T30`（`Px4BridgeAdapter` UDS 骨架、配置与 ROS 1/2 伴生 Bridge）**：
    - 核查 `apps/swarm_agent/{config.py, daemon.py, adapters/px4_bridge.py}` 与 `configs/agent_px4.example.yaml`：兼容旧配置，`AgentDaemon` 正确放行 `sim+sim`、`sim+px4_bridge`、`real+px4_bridge` 并拒收 `real+sim` / 未知类型；`Px4BridgeAdapter` 实现真实 UDS JSON Lines 收发、`req_id` 配对与超时保护、并发/迟到 `req_id` 丢弃、非法 JSON 行隔离、断连清 `device_connected=False` 并取消在途请求、`0.5 → 1 → 2 s` 退避重连与 `session_gen` 递增、`ts_mono_ms` 防 20 Hz 重发续期，以及 `emergency_hold`/`emergency_land` 断连转 `TimeoutError`（由仲裁器走 `TIMEOUT_UNKNOWN`）。
    - 核查 `ros_drivers/bridges/{uds_server.py, ros_mapping.py, ros1_bridge.py, ros2_bridge.py, start.sh}`：单客户端替换、0600 权限、20 Hz 状态推流、ROS 1 线程池防阻塞与 ROS 2 `call_async` 清理逻辑清晰，伴生启动脚本由 ROS 侧独立启停。
  - **独立复跑结果**（全部在 `env -u PYTHONPATH`、Conda `swarmos` 实跑）：
    - `env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -v tests/unit/test_px4_bridge.py` → **`8 passed in 5.62s`**
    - `env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → **`206 passed in 98.57s`**
    - `(cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke)` → **`PASS smoke-1`**（双机 `missed=0, pending=0`）
    - `env -u PYTHONPATH conda run -n swarmos python -m py_compile ros_drivers/bridges/{uds_server,ros1_bridge,ros2_bridge}.py`、`compileall -q ros_drivers`、`bash -n ros_drivers/bridges/start.sh` → **全部通过**
  - **未验证边界与下批注意**：
    - 本机为 macOS 无 ROS 运行时，未验证 `catkin`/`colcon` 构建、真实 ROS 1/2 通信、MAVSDK、PX4 SITL 或实飞（归属 `T33`/`T34`）；
    - 本批骨架不自动进入 Offboard，不具备实飞放行条件；
    - **下批 `T31`（`S9`）必补项**：`BridgeServer.__aenter__` 需处理强杀（`SIGKILL`）遗留的旧 UDS 文件（安全检测并清理残留 socket 后再绑定），确保 `S9` 强杀重启不触发 `EADDRINUSE`。
- **退回项**：无。
