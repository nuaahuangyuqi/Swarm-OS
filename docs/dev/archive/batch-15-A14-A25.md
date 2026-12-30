# HANDOFF.md · 当前批次交接单

- **批次编号**：Batch 15
- **目标任务**：全系统审计第三批修复 · `A14`–`A25`（`swarm_comm` / `swarm_common` / `swarm_sdk` 异常隔离、IPC 防队头阻塞、`/ws/stream` 5s 重连风暴、冲突踢线、NaN/子目录哈希与四态边界）
- **当前状态**：`ACCEPTED`

## 1. Gemini 派单

- **基线提交与既有改动**：`HEAD` `5988f0f1d5526208d553e31348144a0ea0b37779`（工作区含已验收 Batch 13–14 未提交改动及既有未跟踪文件，全部保留）。
- **验收等级**：公共协议或状态机（遵守 D08 M4 核心设计不变）。
- **设计依据**：[docs/system-audit-2026-12.md](../../system-audit-2026-12.md) `A14`–`A25`；[DECISIONS.md](../DECISIONS.md) `D02`/`D03`/`D05`/`D06`/`D07`/`D08`；`M0` §4–6、`M3` §4–6、`M4` §1–6/附录 A。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit/test_swarm_common.py tests/unit/test_wire_contracts.py tests/unit/test_swarm_comm_extensions.py tests/unit/test_swarm_sdk.py tests/unit/test_sdk_domains.py
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本** HEAD `5988f0f1d5526208d553e31348144a0ea0b37779`，本批未提交，无新增文件。保留第 1 节既有改动和未跟踪文件，仅对其中的 manual.py 同步一行占位序号。
- **改动文件清单**
  - `packages/swarm_comm/{client,channel,server}.py` 负责控制异常隔离、流连接保活、顶替与冲突隔离。
  - `packages/swarm_comm/{local,rpc}.py` 负责 IPC 分派、令牌回收与幂等结果共享。
  - `packages/swarm_comm/{delivery,route,recovery,schedule}.py` 负责协同写入判定、路由记录、结果补交与服务启动。
  - `packages/swarm_common/{__init__,manifest}.py` 负责线协议和清单校验、源码摘要。
  - `packages/swarm_sdk/{__init__,comm,control}.py` 负责事件读取、可靠发送和迟到终态跟踪。
  - `apps/swarm_ground/manual.py` 同步 Stream 占位 seq=1，实际发送序号仍由链路分配。
  - `tests/unit/{test_swarm_common,test_swarm_comm_extensions,test_swarm_sdk,test_sdk_domains}.py` 覆盖本批异常路径、契约、缓存与真实连接。
  - `tests/integration/test_action_loop.py` 区分未发送和交付未知时的等待结果。
  - `docs/dev/HANDOFF.md` 更新本节及送审状态。
- **核心变更**
  - A14–A17 隔离回调失败并取消断线任务。Ground 按连接和目标串行派发离散控制，流帧直通。控制通道保留 5 秒超时，冲突关闭双通道。
  - A18–A19 交付未知单独保留 256 条，允许迟到终态完成等待。可靠发送在分配序号前检查状态，写入抛错返回交付未知。
  - A20–A22 合并请求共享 5003 回执，水位与路由记录分别限 256、1024 条。隔离坏事件和 reader 退出异常。
  - A23–A24 拒绝非法数值、坐标、流帧和清单，组件子目录辅助源码参与哈希。coords.py 已有经纬度约束，沿用 Wire 配置。
  - A25 补交保留历次请求 ID，服务启动独立于主任务代次，旧端拒绝帧省略 reason，IPC 回收令牌并对坏帧关闭 1008。
- **实跑验证**
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit/test_swarm_common.py tests/unit/test_wire_contracts.py tests/unit/test_swarm_comm_extensions.py tests/unit/test_swarm_sdk.py tests/unit/test_sdk_domains.py` 101 passed，含 6.3 秒真实空闲流。
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` 266 passed（138.23 秒）。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` PASS 1/1。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py faults)` PASS 3/3。
- **已知边界** 未实飞。未进入 wait_ready 的令牌 60 秒到期。结果一直未获确认时，请求 ID 集合随重传次数增长。
- **下批注意** 请 Gemini 重点复核同机离散保序、断连回收和迟到终态。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`
- **逐项证据**：
  - **基线与送审范围**：`HEAD` 为 `5988f0f1d5526208d553e31348144a0ea0b37779`（工作区未提交）；Batch 13–14 及既有未提交改动全部完整保留；本批改动 14 个 `packages/` 文件、1 行 `manual.py` 占位同步及 5 个测试文件，零越界，D08 M4 核心架构保持不变。
  - **逐项协议与状态机复核**：
    - `A14`（`client.py`, `local.py`）：`command()`/`emergency()` 捕获异常返 `REJECTED(5003)`（已前置经 `channel.py` schema 校验确保 `cmd_id` 存在），断连 `finally` 取消在途 `inflight` 任务，外层捕获非证书 `ValueError`/`ExceptionGroup` 退避重连；`LocalHost` Ground 端按 `msg.target` 独立 FIFO 队列异步派发离散控制并放行 `control.stream` 直通，断开 `finally` 回收 workers。
    - `A15`–`A17`（`channel.py`, `server.py`）：`serve()` 仅对非流控制通道施加 5s 超时（已通过 6.3s 真实空闲流单测）；`close_previous` 抑制旧 socket 关闭异常防反杀新连接；冲突触发立即关闭旧双通道、`online` 判非冲突且 `control`/`stream` `receive()` 均加 `if node.conflict: return` 守卫。
    - `A18`–`A22`（`control.py`, `delivery.py`, `comm.py`, `rpc.py`, `route.py`, `swarm_sdk/__init__.py`）：`uncertain` 独立 256 条有界跟踪不挤占已受理动作；`PeerSender.reliable` 写前递增 `sends`、`Comm.send` 先校验后分配序号并严格区分 `NOT_SENT`/`TIMEOUT_UNKNOWN`；`Ledger` 异常转 `5003` 共享给合并等待者并限 `watermark` 256 条 + `clear_run`；`Uplink.send` 断线发 `peer.ack` 判空返回 `"offline"`，`Router._forwarded` 改 `deque(maxlen=1024)` 并保留只读切片属性；`SwarmSDK._read` 校验 `event.push` 结构，`__aexit__` 先关 `ws` 并安全回收 `reader`。
    - `A23`–`A25`（`swarm_common/{__init__,manifest}.py`, `recovery.py`, `schedule.py`, `server.py`, `local.py`）：`Wire` 禁 `NaN`/`Inf`、`Sample` 限经纬度、`Stream` 校验 `seq>=1` 与 `position→ENU`（同步 `manual.py` 占位 `seq=1`）；`manifest.py` 仅 `entry.parent == root` 单文件哈希、严格校验 `shared_files`/`module:attr`/`primitive`/`service`；`PendingResults` 改 `requests: set[str]`、`Schedule` 独立 `service` 不受主任务 `generation` 误杀、`reject_hello` 遵循 D02 `wire(legacy=...)`、`LocalHost` 回收 token 并对坏帧关闭 `1008`。
  - **Gemini 独立复跑结果**：
    - `tests/unit/{test_swarm_common,test_wire_contracts,test_swarm_comm_extensions,test_swarm_sdk,test_sdk_domains}.py` + `tests/integration/test_action_loop.py` → **104 passed in 32.69s**
    - M4 `smoke`（`results/20261230-154252-smoke`）→ **PASS**（双机 `missed=0`, `pending=0`）
    - M4 `faults`（`results/20261230-154259-faults`）→ **PASS 3/3**（`freeze`, `E13`, `disconnect`, `dedup`, `E11`, `E19`, `E18` 全过，`mismatch=0, pending=0`）
    - `git diff --check` → **零告警**（Codex 全量 `tests/unit tests/integration` **266 passed**）
  - **未验证边界**：未在真实局域网多机或真机飞行验证。
- **退回项**：无。
