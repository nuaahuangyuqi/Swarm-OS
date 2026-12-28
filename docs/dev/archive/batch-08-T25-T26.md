# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 08`
- **目标任务**：`T25` + `T26`（节点 4 前半 · 5 套标准算法模板 + L2 巡检原语 + C1 第 6 套基准包 `patrol_dual_area`）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：`cf3543c06cb93a6441f58609b9594585557f41af`；派单前无业务代码改动，工作区仅有 D09 决策同步改动 `docs/dev/DECISIONS.md` 与 `docs/dev/STATE.md`（以及本次派单更新 `docs/dev/HANDOFF.md` 与 `docs/dev/STATE.md`）。
- **验收等级**：**一般功能**（涉及 `PrimitiveContext` 托管闭环、取消/抢占与 C1 单机失败业务判据，验收时同步核查原语控制路径与真进程闭环）。按 `T25`、`T26` 分项验收，两项全部满足后整批通过。
- **设计依据**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T25 | [M3](../specs/M3-sdk.md) §02–08（重点 §6.1、§8.1），[M0](../specs/M0-contracts.md) §03–05，D04/D07，`docs/phase-0-audit.md` T25 | 5 套可独立部署模板、保留原有 `mock_*` 回归夹具、禁止轮询 `arm` 探测放行、集中式无端侧业务包、分布式无地面算法进程、原语遵循 `spawn/cancel/finish` |
  | T26 | [M3](../specs/M3-sdk.md) §05–08（重点 §8.2），[M5](../specs/M5-acceptance.md) §02 C1，[M0](../specs/M0-contracts.md) §05，D03/D07，`docs/phase-0-audit.md` T26 | `control.l2_waypoint:follow_waypoints` 后台闭环、`patrol_dual_area`（1 Run/2 participants/3 instances）、纯算法与 SDK 入口分离、先判交付再 `wait_done`、带有效期感知、扁平指标与合法 `MapOverlay`、单机失败必报 `business_success=False` |

- **目标与完成判据**：
  1. **`T25` 5 套标准算法包模板（M3 §8.1）**：
     - 保留现有 `algo_packages/main_tasks/mock_*` 与 `algo_packages/services/mock_perception` 回归夹具，不得破坏既有单测与集成测试；新建 5 套标准模板均使用正式 `SwarmSDK` 与标准 `manifest.yaml`，**严禁依赖轮询控机/尝试 `arm` 来探测任务放行**：
       - `algo_packages/main_tasks/minimal_centralized`（`pkg.template.minimal_centralized`）：`kind: main_task, decision_mode: centralized`，**仅包含 `ground` 组件**（无 `agent` 目录/声明），`ground.required_capabilities: [control.basic, telemetry.pose]`；使用 `sdk.uav(agent_id)` + `wait_done` + `get_telemetry_all()`，确保两台 Agent 未安装该业务包时可直接运行（M-C）。
       - `algo_packages/main_tasks/minimal_distributed`（`pkg.template.minimal_distributed`）：`kind: main_task, decision_mode: distributed`，**仅包含 `agent` 组件**（无 `ground` 组件，Ground 不拉起地面算法进程）；端侧基于 `sdk.ctx.peers` 经 `sdk.comm.send(..., delivery="RELIABLE")` 与 `recv(topic=...)` 完成双机协同，并各自上报进度与 `RunResult`（M-D）。
       - `algo_packages/main_tasks/minimal_hybrid`（`pkg.template.minimal_hybrid`）：`kind: main_task, decision_mode: hybrid`，含 `ground` 与 `agent` 组件（按 D07 可按节点独立预部署，Ground 侧缺 `agent` 源码仍可核验运行）；展示全局启动屏障后 Ground 分发子任务、Agent 执行并 `RELIABLE` 回传、Ground 汇总结果。
       - `algo_packages/services/minimal_service`（`pkg.template.minimal_service`）：`kind: service`，仅含 `agent` 组件，`required_capabilities: [telemetry.pose]`，`provided_capabilities: [vision.target_detect]`（静态严禁声明或调用任何 `control.*`）；以约 `10 Hz` 发布结构化感知（含 `detections` 列表），响应 `sdk.is_stopping` 优雅退出。
       - `algo_packages/primitives/minimal_primitive`（`pkg.template.minimal_primitive`）：`kind: primitive`，仅含 `agent` 组件，提供独立演示能力（如 `control.l2_demo`，**不得与 `control.basic` 或 `control.l2_waypoint` 冲突**以免干扰既有原语/C2 用例）；严格遵循 M3 §6.1（`start()` 300 ms 内返回，`ctx.spawn(motion_token, ...)` 托管后台闭环，周期检查 `ctx.is_valid(motion_token)` 与 `ctx.get_telemetry()`，经 `ctx.send_stream()` 下发流，终态调 `ctx.finish()`，并实现 `cancel()`/`reset()`）。
  2. **`T26` L2 巡检原语与 C1 第 6 套基准模板（`patrol_dual_area`）**：
     - **L2 巡检原语（扩展 `algo_packages/builtin_primitives/waypoint` · `pkg.builtin.waypoint`）**：
       - 保持既有 `goto` 行为 100% 向后兼容（既有单测/集成测试零回归）；
       - 新增 `follow_waypoints` 动作：快速校验参数（非空航点列表、合法 `z_mode` 等，非法返回 `False`），300 ms 内通过 `ctx.spawn(motion_token, ...)` 托管逐点跟踪，按序下发 `ENU` 位置流（支持 `REL_HOME` 与 `SWARM_ENU`）并核对 `ctx.get_telemetry()` 到达与 `ctx.is_valid(motion_token)`（留出轻量步进节拍以便运行中感知采样、进度上报与取消/抢占验证）；全部完成后调用 `ctx.finish(motion_token, "SUCCEEDED")`，任一步流拒收或异常调用 `ctx.finish(motion_token, "FAILED")`，`cancel()`/`reset()` 及时清理状态。
     - **C1 第 6 套模板 `algo_packages/main_tasks/patrol_dual_area`（`package_id: pkg.patrol.dual_area`, `version: "0.1.0"`, `kind: main_task`, `decision_mode: hybrid`, `inputs.spatial_type: polygon`）**：
       - **纯算法与 SDK 入口分离**：将多边形分区切分、弓字形航路生成与 `MapOverlay` 构造独立为纯 Python 模块（如 `ground/planner.py`，零 SDK/进程依赖，可直接离线单测；支持 `LOCAL_ENU`，并提供 `WGS84` 输入时通过 `sdk.ctx.wgs84_to_enu` / `enu_to_wgs84` 适配）。
       - **清单与能力**：`components.ground` + `components.agent`，端侧声明 `required_capabilities: [control.basic, control.l2_waypoint, vision.target_detect, telemetry.pose]`，默认参数含 `lane_spacing_m`、`alt_rel_m` 等；未启用 `minimal_service` 或 `pkg.builtin.waypoint` 时预检可返回 C2 `3002` 引导。
       - **C1 完整闭环（1 Run、2 participants、3 instances）**：Ground 切分区域后经 `RELIABLE` 向各参与机发送 `patrol_task`（含 `frame`、`z_mode="REL_HOME"`、`alt_rel_m`、`waypoints`）；每台 Agent 订阅 `vision.target_detect`，严格按 `arm → wait_done → takeoff → wait_done → follow_waypoints（并行轮询 latest(max_age_s=0.5) 累计目标并上报进度）→ wait_done → land → wait_done` 串行推进，每段先判 `outcome == "ACCEPTED"` 再等 `wait_done().status == "SUCCEEDED"`；完成后 `RELIABLE` 回传 `agent_done` 并各自上报 `RunResult`。
       - **严格业务结果与图层**：Ground 仅在全部参与机均回报 `success=True` 时上报 `business_success=True`，**注入单机失败（如某机起飞/航点/降落失败或任务中止）时绝不得报 `business_success=True`**；`metrics` 为扁平键值（仅 `int | float | str | bool`），`overlays` 全数通过 `MapOverlay` 校验（含各机分区多边形与规划巡检航线）；前端展示延期，仅核对后端 `Run.result` 数据结构。
- **涉及范围**：
  - `algo_packages/builtin_primitives/waypoint/`（扩展 `follow_waypoints`，保持 `goto` 兼容）
  - 新增 `algo_packages/main_tasks/{minimal_centralized, minimal_distributed, minimal_hybrid, patrol_dual_area}/`
  - 新增 `algo_packages/services/minimal_service/`
  - 新增 `algo_packages/primitives/minimal_primitive/`
  - 新增或补充单元与集成测试（如 `tests/unit/test_templates.py`、`tests/integration/test_templates_c1.py`）
- **明确不做 / 禁止项**：
  - 不删改既有 `mock_central`、`mock_hybrid`、`mock_patrol`、`mock_perception` 夹具语义；
  - 不做 `T27`（安装脚本/双机配置/README）、不做 `T28`（M5 全量核销报告与 `tests/comm_lab/experiment/batch4.py` 夹具修复）；
  - 不做节点 5 真机桥接，严禁改动 `apps/web_ui`、`docs/m4_experiments/`、`environment.yml`，不新增第三方依赖，不改 M4 核心传输机制（D08），不弱化 `extra="forbid", strict=True`。
- **测试场景**：
  - `T25`：
    - 5 套模板清单加载与双哈希校验通过；
    - `minimal_centralized`：Agent 侧不含业务包目录（按节点预部署）仍可在双机真进程下跑通并报 `business_success=True`；
    - `minimal_distributed`：无 Ground 算法进程，双机端侧 `RELIABLE` 协同闭环通过；
    - `minimal_hybrid`：Ground 侧仅含 `ground` 组件、Agent 侧仅含 `agent` 组件（按节点预部署）双机闭环通过；
    - `minimal_service`：以 `service` 形态独立运行并按约 10 Hz 发布 `vision.target_detect`，主任务启停不误停该服务；
    - `minimal_primitive`：激活、`start()` 快速受理（< 300 ms）、后台闭环完成 `SUCCEEDED`、以及运行中被取消/抢占正确退出且失效 `motion_token` 拦截残留输出。
  - `T26`：
    - 离线单测 `patrol_dual_area` 纯算法模块（多边形切分、弓字形航点覆盖、扁平指标与 `MapOverlay` 校验）；
    - `pkg.builtin.waypoint` 的 `goto` 兼容 + `follow_waypoints` 正常完成、非法参数拒收、运行中取消/抢占测试；
    - C1 双机真进程全闭环（1 Run、2 participants、3 instances）：含未启用服务/原语时预检 `3002` C2 引导 → 按建议启用 `minimal_service` 与 `pkg.builtin.waypoint` → 复检通过 → 启动执行 `takeoff → patrol（带有效期观测）→ land` → 校验 `Run.status=="SUCCEEDED"`、`business_success==True`、扁平 `metrics` 与合法 `overlays`；
    - 单机失败注入（例如单机 `follow_waypoints` 或 `takeoff` 失败 / 单机中途失联）：验证 Ground 最终绝不报 `business_success=True`（必为 `False`）。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本** HEAD `cf3543c06cb93a6441f58609b9594585557f41af`。未提交，修改 1 个既有原语文件，新增 15 个算法包文件和 2 个测试文件。保留已有 DECISIONS.md、STATE.md 和派单内容，仅更新 HANDOFF.md 本节与状态。
- **改动文件清单** 以下包路径相对 `algo_packages/`，每个新包均含 `manifest.yaml`。
  - `main_tasks/minimal_centralized/ground/main.py` 核对全队遥测并逐机确认悬停。
  - `main_tasks/minimal_distributed/agent/main.py` 对等交换采样序号并独立上报。
  - `main_tasks/minimal_hybrid/{ground,agent}/main.py` 分发采样任务、回传与汇总。
  - `services/minimal_service/agent/main.py` 约 10 Hz 发布模拟检测，跳过重复遥测。
  - `primitives/minimal_primitive/agent/main.py` 演示托管定点保持和取消。
  - `builtin_primitives/waypoint/agent/main.py` 保留 goto，增加逐点下发、到达确认和失败处理。
  - `main_tasks/patrol_dual_area/ground/planner.py` 纯 Python 分区、弓字航线、图层和指标。
  - `main_tasks/patrol_dual_area/{ground,agent}/main.py` 坐标转换、可靠分发、动作终态、观测采样及业务汇总。
  - `tests/unit/test_templates.py` 验证清单与摘要、几何、坐标往返、原语受理和抢占。
  - `tests/integration/test_templates_c1.py` 验证组件独立部署、双机真进程、服务隔离和失败注入。
- **核心变更**
  - T25 三种主任务使用正式 SDK 全局放行。集中式端侧不装业务包，分布式无地面进程，混合式两端只部署各自源码。
  - T25 服务仅依赖遥测。演示原语提供 control.l2_demo:hold_position，使用宿主托管协程，失效令牌不能继续输出。
  - T26 follow_waypoints 支持 REL_HOME / SWARM_ENU，10 Hz 确认到达，容差 0.1 m，单点超时 30 s。
  - T26 C2 引导启用后复检，1 Run / 2 participants / 3 instances，先判交付再等终态，观测有效期 0.5 s，同帧只计一次。仅两机均明确成功才报 true。
- **实跑验证**
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` 192 通过（65.76 s），含新增 11 项单测、4 项集成。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` PASS，双机 missed=0、pending=0。
  - C1 正常双机成功且生成 4 个图层。B 机位置流拒收、起飞拒执两种注入均得到 business_success=False，服务独立存活并正常退出。
- **已知边界** 仿真基准按东西跨度中线切分，每区最多 800 条航线，扫描线出现多个不连续区间会拒绝规划。无避障或真机安全间距保证。WGS84 做离线往返验证，双机真进程用 LOCAL_ENU。未验证中途失联、真机或前端。
- **下批注意** 请 Gemini 分开核查进程终态与业务成功标志。T27 配置可从巡检清单的 lane_spacing_m、alt_rel_m 调整间距和高度。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（`T25` 与 `T26` 全部满足判据，整批通过）
- **逐项证据**：
  - **基线与范围核对**：
    - `git rev-parse HEAD` = `cf3543c06cb93a6441f58609b9594585557f41af`，与派单基线一致；工作区仅修改 `algo_packages/builtin_primitives/waypoint/agent/main.py`（及协同文档）并新增 6 套模板相关 15 个文件与 2 个测试文件；`git diff --check` 无异常。
    - 禁止项核对：`apps/web_ui`、`docs/m4_experiments`、`environment.yml` 以及既有 `mock_central`/`mock_hybrid`/`mock_patrol`/`mock_perception` 全部零改动；未新增第三方依赖；未弱化 `extra="forbid", strict=True` 与 M4 传输机制。
  - **`T25`（5 套标准可独立部署模板）**：
    - 逐文件核查 5 套模板的 `manifest.yaml` 与源码：
      - `minimal_centralized`（`pkg.template.minimal_centralized`）：仅含 `ground` 组件，使用 `SwarmSDK`（`get_telemetry_all`、`sdk.uav(agent).hold()`、`wait_done`），零轮询探测，经 `test_split_deployment` 在 Agent 端无业务包条件下跑通。
      - `minimal_distributed`（`pkg.template.minimal_distributed`）：仅含 `agent` 组件（无地面算法进程），通过 `sdk.ctx.peers` 与 `RELIABLE` `topic="sample"` 交换序号并各自上报 `RunResult`。
      - `minimal_hybrid`（`pkg.template.minimal_hybrid`）：按节点拆分部署（Ground 无 `agent`、Agent 无 `ground`）通过全局屏障、分发与汇总闭环。
      - `minimal_service`（`pkg.template.minimal_service`）：仅依赖 `telemetry.pose`、提供 `vision.target_detect`（无 `control.*`），实测约 10 Hz 发布（`8–12 Hz`），主任务启停期间持续存活、停止后进程以 `0` 优雅退出并清空缓存。
      - `minimal_primitive`（`pkg.template.minimal_primitive`）：提供不冲突的 `control.l2_demo:hold_position`，遵循 `start()` < 300 ms、`ctx.spawn`、`ctx.is_valid`、`ctx.send_stream`、`ctx.finish` 与 `cancel`/`reset`，单测验证抢占后 `CANCELLED` 且失效 `motion_token` 拦截残留输出。
  - **`T26`（L2 巡检原语与 C1 `patrol_dual_area`）**：
    - 核查 `algo_packages/builtin_primitives/waypoint/agent/main.py`：保留 `goto` 原语义，新增 `follow_waypoints` 严格校验参数（空航点、非法 `z_mode`、非数值/NaN、负相对高度均拒收），10 Hz 逐点下发流并核对 0.1 m 到达容差与 30 s 单点超时，支持 `REL_HOME`/`SWARM_ENU` 与取消/抢占。
    - 核查 `algo_packages/main_tasks/patrol_dual_area/{manifest.yaml, ground/planner.py, ground/main.py, agent/main.py}`：纯算法与 SDK 入口彻底分离（`planner.py` 零 SDK 依赖，离线单测覆盖多边形切分、弓字航线、异常几何及 `WGS84 ↔ LOCAL_ENU` 往返）；双机真进程 C1 闭环完整覆盖预检 `3002` C2 引导 → 启用 `minimal_service` + `pkg.builtin.waypoint` → 复检通过 → 1 Run / 2 participants / 3 instances 串行 `arm → takeoff → follow_waypoints（0.5 s 有效期观测去重累计 + 进度上报）→ land` → 扁平 `metrics` 与 4 个合法 `MapOverlay`。
    - 进程终态与业务结果分离核对：注入 B 机位置流拒收（`waypoint`）和起飞拒执（`takeoff`）两种故障，均正确落地/解除解锁并汇总 `Run.status == "SUCCEEDED"`、`run.result.business_success is False`、`succeeded_agents == 1`，绝不误报成功。
  - **独立复跑结果**（Conda `swarmos`）：
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -v tests/unit/test_templates.py tests/integration/test_templates_c1.py` → **`15 passed in 7.49s`**
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → **`192 passed in 65.29s`**
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → **`PASS smoke-1`**（双机 `missed=0`、`pending=0`）
  - **未验证边界（如实记录）**：
    - `planner.py` 按东西跨度中线切分，要求每条扫描线仅单连续区间（凹多边形多区间会明确报错拒规划），无避障或真机安全间距保证；
    - `WGS84` 输入为离线往返单测，双机真进程 C1 使用 `LOCAL_ENU`；
    - 巡检中途单机失联（C5）、干净环境安装与 C7 篡改核验、以及 M5 全量 E1–E32 核销归属下批 `T27–T28`，真机与前端未在本批验证。
- **退回项**：无。
