# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 09`
- **目标任务**：`T27` + `T28`（节点 4 收尾 · 可复现部署与双机配置 + M5 仿真全量回归与 C/E 核销）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：`dfb5bba970a1096ab4275651ea8698eb577e1344`（工作区干净；派单前无业务改动，仅本次派单更新 `docs/dev/HANDOFF.md` 与 `docs/dev/STATE.md`）。
- **验收等级**：**安全关键**（`T28` 覆盖 M5 `C1–C5`/`C7`/`M-C`/`M-D` 与 `E1–E32` 全量仿真与安全保护回归核销，按最高等级验收）。按 `T27`、`T28` 分项给出结论，两项全部满足后整批通过。
- **设计依据**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T27 | [M0](../specs/M0-contracts.md) §04，[M1](../specs/M1-ground.md) §07，[M2](../specs/M2-agent.md) §07，[M5](../specs/M5-acceptance.md) C7，`docs/phase-0-audit.md` T27 | `environment.yml` 与 5 个 `pyproject.toml` 独立安装与路径对齐、无 `PYTHONPATH` 可运行、双机最小示例配置（占位凭据）、无 UI 启停与操作方式、干净环境验证启停/重启/第三方算法替换/同版本篡改 `4003`/零残留进程 |
  | T28 | [M5](../specs/M5-acceptance.md) §02–03，`docs/phase-0-audit.md` T28 及第 5 节 M5 验收追踪表，D08 | 单元 + 双机真进程集成 + `comm_lab` 全套回归（含修复 `tests/comm_lab/experiment/batch4.py` 旧夹具）、核查 `tools/lan_bench` 兼容性、补齐 C/E 缺失断言并产出可追溯的 M5 仿真核销报告（性能项用专门实验，不以 `smoke` 替代） |

- **目标与完成判据**：
  1. **`T27` 可复现部署与双机最小配置**：
     - **包元数据与独立安装核对**：核对 `packages/{swarm_common, swarm_comm, swarm_sdk}/pyproject.toml` 与 `apps/{swarm_ground, swarm_agent}/pyproject.toml`（不修改 `environment.yml`、不新增第三方依赖），确保在 `swarmos` 环境中执行标准 `pip install --no-build-isolation --no-deps -e ...` 安装全部 5 个本地包后，**不设置 `PYTHONPATH`** 即可直接启动 `python -m swarm_ground`、`python -m swarm_agent` 以及它们拉起的算法子进程（含 `swarm_sdk`、`swarm_common` 导入与相对配置路径解析）。
     - **双机最小示例配置与无 UI 操作指引**：
       - 在 `configs/` 补齐双机示例配置（如 `agent01.example.yaml`、`agent02.example.yaml` 或对应模板，与 `ground.example.yaml` 中 `agt-sim01` / `agt-sim02` 对应，全部使用占位凭据，**严禁提交真实 `configs/ground.yaml` / `configs/agent*.yaml` / `*.key`**）；
       - 更新 `README.md`：补全 5 个包的完整安装命令、双机仿真无 UI 启停流程（启动 Ground + 两台 Agent，及通过 `curl` 或内置最小 REST 调用完成查状态、启用服务/原语、预检、启动/停止 `patrol_dual_area`、查询结果）。
     - **干净运行验证（无 `PYTHONPATH`，独立隔离目录）**：通过自动化测试或可复现验证脚本覆盖：① 无 `PYTHONPATH` 下真实启动 `swarm_ground` + 双 `swarm_agent` 子进程并上线 `FRESH`；② 重启对账恢复；③ 第三方算法包按节点独立部署运行（零改平台源码，C7）；④ 同版本号篡改源码触发 `4003`（C7）；⑤ 停止后回收所有子进程、无残留僵尸/孤儿进程。
  2. **`T28` M5 仿真全量回归与 C/E 核销**：
     - **修复旧 `batch4` 夹具并复查 `tools/lan_bench`**：
       - 修复 `tests/comm_lab/experiment/batch4.py` 中沿用旧协议的夹具（`component_role="service"` 及多余 `capability` 被严格 `RunStart` 拒收 `1001`），确保 `run_m4.py batch4 --trials 1` 通过（不动 M4 核心传输机制与 `docs/m4_experiments/` 历史报告）；
       - 核查 `tools/lan_bench/`（`agent_emitter.py`、`ground_emitter.py`、`verify.py`）与当前 `swarm_common` / `swarm_comm` 契约的兼容性（修复因 M0/M4 契约演进导致的字段不兼容，若有），并给出实跑（本机回环联调或对账）验证证据。
     - **补齐 M5 仿真核销缺口**：逐行核对 `docs/phase-0-audit.md` 第 5 节 M5 验收追踪表中的 **8 项业务/模式（`C1–C5`、`C7`、`M-C`、`M-D`）** 与 **33 项异常注入（`E1–E32`，含 `E21-A`/`E21-B`）**；若某行仍缺真实断言或覆盖不完整（重点复查 `C5` 单机断连满 5 s 标 `LOST` + `has_data_gap=true` + `wait_done` 唤醒 + `DEGRADED`、`E1` 3 s 短断联回 `HOLDING` 需显式 `resume`、`E2` 8 s 断联、`E3` 全失联 15 s 收敛 `FAILED`、`E4` 遥测冻结拦预检、`E17` 正式 SDK 丢包/乱序、`E23` 放行前零输出等），在 `tests/` 补齐针对性自动化用例。
     - **性能与通信专项回归**：用 `tests/comm_lab/run_m4.py` 专门子命令实跑验证（至少涵盖 `smoke`、`faults`、`e12`、`e14`、`e15`、`e16`、`e17`、`e20`、`e21`、`e22`、`batch4`，不以 `smoke` 替代性能/拥塞/背压项）。
     - **产出 M5 仿真核销记录**：新增 `docs/dev/m5-sim-verification.md`，按 M5 追踪表逐行记录：**核验版本/工作区状态、配置与测试条件、精确入口/命令、日志与关键指标摘要、预期与实测结论**（`C1` 图层展示、`C2` 弹窗、`FLY` 与 `S1–S10` 如实标注延期/留待节点 5，绝不伪造核销）。
- **涉及范围**：
  - `README.md`、`configs/*.example.yaml`、`packages/*/pyproject.toml`、`apps/*/pyproject.toml`（仅核对/修正安装元数据与入口路径）
  - `apps/swarm_ground/`、`apps/swarm_agent/`（仅在无 `PYTHONPATH` 独立运行/配置路径解析发现实际缺陷时做最小修复）
  - `tests/comm_lab/experiment/batch4.py`、`tools/lan_bench/`（兼容性修复与实跑验证）
  - `tests/unit/`、`tests/integration/`（新增 `T27` 独立部署/C7 验证用例与 `T28` 补齐的 M5 C/E 用例）
  - 新增 `docs/dev/m5-sim-verification.md`
- **明确不做 / 禁止项**：
  - 不做节点 5（`T29–T34`、`drone_ws` 引入与 `Px4BridgeAdapter`）；
  - 严禁改动 `apps/web_ui`、`docs/m4_experiments/`、`environment.yml`，不新增第三方依赖；
  - 不改 M4 核心传输机制（D08），不弱化 `extra="forbid", strict=True`，不提交真实配置文件或私钥。
- **测试场景**：
  - `T27`：干净环境变量（`env -u PYTHONPATH`）下启动真实 `swarm_ground` + 双 `swarm_agent` 进程、REST 查状态/预检/启停、重启对账、第三方新算法包零改平台运行、同版本篡改触发 `4003`、退出后进程全清零。
  - `T28`：
    - 全量 `pytest tests/unit tests/integration`（含补齐后的 `C1–C5`、`C7`、`M-C`、`M-D` 与 `E1–E32` 覆盖）；
    - `tests/comm_lab/run_m4.py` 全部专项子命令（`smoke`、`faults`、`e12`、`e14`、`e15`、`e16`、`e17`、`e20`、`e21`、`e22`、`batch4`）；
    - `tools/lan_bench` 本机回环短时压测 + `verify.py` 离线对账兼容验证。
- **必跑验收命令**：
  ```bash
  # 1. 安装全部本地包并验证无 PYTHONPATH 独立运行
  conda run -n swarmos pip install --no-build-isolation --no-deps -e packages/swarm_common -e packages/swarm_comm -e packages/swarm_sdk -e apps/swarm_ground -e apps/swarm_agent
  env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  # 2. M4 通信专项全量回归（含已修复的 batch4 与性能/背压专项）
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py faults --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py batch4 --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py e12 --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py e20 --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py e17 --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py e21 --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py e14 --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py e15 --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py e16 --trials 1)
  (cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py e22 --trials 1)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本** HEAD `dfb5bba970a1096ab4275651ea8698eb577e1344`，以下均未提交。派单已有 HANDOFF、STATE 改动，保留 STATE 不变。
- **文件与职责**
  - `README.md`、`configs/ground.example.yaml`、新增 `configs/agent02.example.yaml` — 五包安装、本机回环双机配置与无 UI 巡检。
  - `tests/integration/test_ground.py` — 隔离部署、重启、C7、服务故障与新旧任务隔离、遥测冻结、启动屏障和急停。
  - `tests/integration/test_action_loop.py` — 正式 SDK 短断、长断、唤醒和 P4/P5 终态。
  - `tests/unit/{test_sdk_domains,test_swarm_comm_extensions,test_swarm_ground,test_templates}.py` — 可靠消息、重放容量、双机全失联时间及巡检串行等待。
  - `tests/comm_lab/experiment/{batch4,components,interfaces}.py` — 对齐服务启停、事件及跨任务消息收发夹具。
  - `tests/comm_lab/experiment/{agent,recovery}.py` — 按握手清单核验服务，补实例快照和结果必填字段。
  - 新增 `docs/dev/m5-sim-verification.md` — 逐项证据和复跑命令。本文件仅更新状态和第 2 节。
- **核心变更与分项结论**
  - T27 已完成。五包元数据和配置加载逻辑无需改动。双 FRESH、冷启动服务恢复、分节点新包三实例成功、同版本改 B 触发 4003，退出后进程组消失。
  - T28 已完成仿真核验。8 个业务/模式和 33 个异常子项逐行列证。3 s/8 s 断联需显式恢复，缺口锁存，保持至结束为 DEGRADED。
  - 通信专项首轮发现 batch4 和重启组共用旧夹具，修复测试侧收发双方后通过。未改 M4 核心、严格校验或生产应用。
  - LAN 三份工具兼容，无需改动。README 实跑双机巡检成功，检测 12 次，两次 stop 均返回 HTTP 200。
- **实跑验证**
  - `conda run -n swarmos pip install --no-build-isolation --no-deps -e packages/swarm_common -e packages/swarm_comm -e packages/swarm_sdk -e apps/swarm_ground -e apps/swarm_agent` 成功。
  - `env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` 最终 198 passed / 93.46 s。初轮恢复时序失败，等待看门狗确认链路和 HOLD 后两分支复测通过。
  - 在 tests/comm_lab 执行 `env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke` 及同入口 `<suite> --trials 1`（faults、batch4、e12、e20、e17、e21、e14、e15、e16、e22），11 项通过。
  - `tools/lan_bench` 回环 3 s 后 `python verify.py /tmp/b09/lan.z8psGc`，31 RPC，超时、重复、错配均 0。报告 52 行编号与测试入口核对、`git diff --check` 通过。
- **已知边界** 使用现有 swarmos 和隔离目录，未从零重建 Conda。性能为本机单轮。C1 展示、C2 弹窗延期，FLY、S1–S10 未验证。
- **下批注意** 本地 M2 无 §07，按 §02 核对。请独立复核 5000 ms 边界（现有调度器在首次超过时置 LOST）及 P4/P5。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（按**安全关键**等级独立验收，`T27` 与 `T28` 全部通过；**节点 4 · 仿真交付全面收口**）
- **逐项证据**：
  - **基线与范围核对**：
    - `git rev-parse HEAD` = `dfb5bba970a1096ab4275651ea8698eb577e1344`，与派单基线一致；工作区仅改动 `README.md`、`configs/ground.example.yaml`、测试与 `comm_lab` 夹具，新增 `configs/agent02.example.yaml` 与 `docs/dev/m5-sim-verification.md`，未改动生产应用与核心通信包；`git diff --check` 无异常。
    - 禁止项核对：`apps/web_ui`、`docs/m4_experiments`、`environment.yml` 零改动，无真实配置文件或私钥入库，未新增第三方依赖，未弱化 `extra="forbid", strict=True` 与 D08 冻结传输核心。
  - **`T27`（可复现部署与双机最小配置）**：
    - 核查 `README.md`、`configs/ground.example.yaml`（改为安全默认本机回环 `127.0.0.1`）、`configs/agent02.example.yaml`：补齐 5 包完整可编辑安装命令、三终端双机仿真启停与无 UI `curl` 运行 `patrol_dual_area`（含首次 3002 预检、原语与服务启用、二次预检、启停与退出确认）全步骤，全部使用占位凭据。
    - 核查 `tests/integration/test_ground.py::test_separate_cli_processes`：`monkeypatch.delenv("PYTHONPATH")` 下基于 `configs/*.example.yaml` 在隔离目录真实启动 `swarm_ground` + 2× `swarm_agent` 子进程（独立进程组），验证双机 `FRESH`、重启 Ground 恢复常驻服务、按节点独立部署第三方新包 `pkg.external.survey`（零改平台源码）跑通三实例并汇总 `business_success=True`、同版本篡改 B 端源码触发 `4003`、以及退出后 `os.killpg(pid, 0)` 确认进程组完全回收无残留。
  - **`T28`（M5 仿真全量回归与 C/E 核销）**：
    - 核查 `tests/comm_lab/experiment/{agent,batch4,components,interfaces,recovery}.py`：仅修复测试夹具以对齐现行严格协议（`component_role="agent"`、`SystemEvent` 完整字段、`RunResult.reported_by`、按握手 `installed_packages` 核验服务摘要），不弱化任何线上校验。
    - 核查新增安全与状态机测试：`test_link_loss_resume_and_degraded`（3 s 短断与 8 s 长断、`> 5000 ms` 首次触发 `LOST` + `DEVICE_LOST` 唤醒 + `has_data_gap` 锁存 + 显式 `resume` 对比 P4 `DEGRADED` / P5 `SUCCEEDED`）、`test_monitor_loss_thresholds_and_latched_gap`（双机全失联从最后一台起算 15 s 收敛 `FAILED`）、`test_frozen_sample_blocks_preflight`（E4 遥测冻结拦预检 `2002`）、`test_service_loss_and_run_isolation`（C3/C4/E8）、`test_emergency_preempts_blocked_primitive`（E9/E32）、`test_e23_activation_timeout`（补充放行前 `execute`/`send_stream` 零调用断言）、`test_patrol_waits_for_each_action`（C1 串行等待）。同时独立复核 `apps/swarm_ground/scheduler.py` 与 `packages/swarm_common/states.py`，确认 `> 5000 ms` 与 P4/P5 语义与 M0 §6.2 / M5 一致。
    - 核查 `docs/dev/m5-sim-verification.md`：脚本交叉核对 52 行 M5 编号与 `docs/phase-0-audit.md` §5 100% 一致（0 缺失、0 多余），59 条测试入口引用全部真实存在，延期项（C1 展示、C2 弹窗、FLY、S1–S10）如实标明未验证。
  - **独立复跑结果**（全部在 `env -u PYTHONPATH`、Conda `swarmos` 实跑）：
    - `env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → **`198 passed in 92.40s`**
    - `tests/comm_lab/run_m4.py` 全部 11 项专项（空闲环境顺序复跑）：
      - `smoke` → **`PASS smoke-1`**（双机 `missed=0, pending=0`）
      - `faults --trials 1` → **`PASS faults-1`**（`E19 mismatch=0, pending=0`, `E18 conflict_blocked=True`）
      - `batch4 --trials 1` → **`PASS 1`**（`scheduling/peers/observation/ui/cleanup`, `active_workers=0`, `7.966 Hz`, `540 events`, slow client `dropped=[('queue', 19123)]`）
      - `e12 --trials 1` → **`e12 1 DONE`**（8 场景全过，`stale_used=0`，长压 `abort` 后 `rebound=True`）
      - `e20 --trials 1` → **`e20 1 DONE`**（各水位与预算达标，`reconnects=0`, `heartbeat max <= 1.6 ms`）
      - `e17 --trials 1` → **`PASS 1 e17`**（`W=256`, `full_advanced=False`, `pending=0`, 广播四态）
      - `e21 --trials 1` → **`e21 1 DONE`**（`CONTEXT_EPOCH_MISMATCH`, `queued_rechecked=2`）
      - `e14 --trials 1` → **`PASS 1 e14`**（`blocked=True`, `agents_preserved=True`）
      - `e15 --trials 1` → **`PASS 1 e15`**（`b_gaps=0`, `old_command=6001`）
      - `e16 --trials 1` → **`PASS 1 e16`**（`cache_cleared=True`, `services={}`, `main_preserved=True`）
      - `e22 --trials 1` → **`PASS 1 e22`**（`STORED`/`EXPIRED`, `writes=1/0`, `retries_after_ack=0`）
    - `tools/lan_bench` 本机回环 2 s + `verify.py`（无 `PYTHONPATH`）：**`rpc=21`, `timeouts=0`, `duplicates=0`, `mismatches=0`, `rpc P95=2.533 ms`, `telemetry_interval P99=50.891 ms`**。
  - **未验证边界（如实记录）**：
    - 使用现有 `swarmos` 与隔离目录验证可编辑安装，未从零新建空白 Conda 环境；
    - 通信性能专项为本机回环单轮验证，跨主机无线局域网与 TLS 实测留待真机现场；
    - `apps/web_ui` 前端（C1 图层展示、C2 弹窗）按 D08 延期；`FLY` 与 `S1–S10` 留待节点 5 真机接入阶段（`T29–T34`）验收。
- **退回项**：无。
