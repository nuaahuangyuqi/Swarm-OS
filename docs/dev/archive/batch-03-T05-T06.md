# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 03`
- **目标任务**：`T05` + `T06`（子进程就绪与上下文 + 全局启动屏障）
- **当前状态**：`ACCEPTED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **基线提交与既有改动**：`a30447c30bd421a976bc3d7bf16fb04a451f2f99`（工作区干净；派单前无业务改动，仅本次派单更新 `docs/dev/HANDOFF.md` 与 `docs/dev/STATE.md`）。
- **验收等级**：**安全关键**（启动保护红线：任一必需节点未完成放行前，全队零有效运动输出）。按 `T05`、`T06` 分别给出结论，两项全部满足后整批通过。
- **设计依据**（按需定位，不整篇读取）：

  | 任务 | 本地依据 | 重点核对 |
  | --- | --- | --- |
  | T05 | [M3](../specs/M3-sdk.md) §02、§03，[M4](../specs/M4-communication.md) A.2、A.5，[M1](../specs/M1-ground.md) §4.1，[M2](../specs/M2-agent.md) §5.1–5.2，D06、D07，`docs/phase-0-audit.md` T05 | IPC 鉴权与 `instance.ready` 分离、超期回收、完整上下文注入、集中式 `SWARM_PEERS=[]`、Token 用后即删、旧 mock 迁移 |
  | T06 | [M1](../specs/M1-ground.md) §4.1，[M2](../specs/M2-agent.md) §5.1，[M3](../specs/M3-sdk.md) §03，[M4](../specs/M4-communication.md) A.2、A.5，D06，`docs/phase-0-audit.md` T06，`tests/integration/test_baseline_early_release.py` | 激活与放行双态分离、`run.running` 门控、离散+流双路零早放行、端侧带 `context_epoch` 与地面省略/置空、重复/迟到/断线/取消不误放行 |

- **目标与完成判据**：
  1. **`T05` 子进程就绪与上下文（`instance.ready` + `sdk.ctx` + 环境变量注入）**：
     - **分离 IPC 鉴权与业务就绪**：`LocalHost`（`packages/swarm_comm/local.py`）区分连接绑定（`clients`）与算法就绪（收到合法 `instance.ready(run_id, host, message="")`）；`GroundProcessSupervisor.launch()` 与 `ProcessSupervisor.launch()` 须等待 `instance.ready` 才算就绪。已连上 IPC 但超时未发 `instance.ready` 或中途退出/被取消时，必须回收子进程且不留孤儿进程（补齐 `GroundProcessSupervisor.launch()` 异常/取消清理并验证竞态无残留）。
     - **完整上下文注入（M3 §2.1、M4 A.2、D07）**：
       - `RunScheduler.startup()` 下发 `run.start` 时补齐 `participants`、`capabilities`（启动时刻参与设备 `effective_capabilities` 快照）与 `device_profiles`（各参与设备 `DeviceInfo` 快照）；面向旧端由既有 `Channel.legacy` 自动省略新增键（D02）。
       - Ground 与 Agent 宿主向子进程注入一次性环境变量：`SWARM_LOCAL_ENDPOINT`、`SWARM_LOCAL_TOKEN`（SDK 读取后立即从 `os.environ` 移除）、`SWARM_RUN_ID`、`SWARM_HOST`、`SWARM_COMPONENT_ROLE`、`SWARM_PACKAGE_KIND`（`"main_task" | "service"`）、`SWARM_PARTICIPANTS`、`SWARM_PEERS`（**仅从 `Run.instances` 排除自身得出，集中式地面 `SWARM_PEERS` 必须为 `[]`**）、`SWARM_RUN_INPUTS`、`SWARM_ENU_ORIGIN`（无原点时省略或 `"null"`）、`SWARM_CAPABILITIES`、`SWARM_DEVICE_PROFILES`。
     - **SDK 上下文与就绪原语（`packages/swarm_sdk/__init__.py`）**：
       - 提供不可变 `sdk.ctx`（只读属性 `run_id`, `host`, `role`, `kind`, `participants`, `peers`, `inputs: RunInputs`, `enu_origin: ENUOrigin | None` 及方法 `capabilities_of(agent_id) -> frozenset[str]`、`has_capability(tag, target=None) -> bool`、`device_info(agent_id=None) -> DeviceInfo`、`wgs84_to_enu`、`enu_to_wgs84`；保留 `sdk.host`/`sdk.run_id`/`sdk.role`/`sdk.peers`/`sdk.inputs` 兼容属性）。
       - 支持 `SwarmSDK(auto_wait: bool = True)`、`await sdk.signal_ready(message="")` 与 `await sdk.wait_activated()`；`auto_wait=True` 时 `__aenter__` 自动完成 IPC 握手 → `signal_ready()` →（仅 `main_task`）`wait_activated()`；`auto_wait=False` 允许先做初始化再手动调用两方法；`service` 无需等待主任务放行；IPC 断开时阻塞等待须立即唤醒退出。
     - **同步迁移旧 mock**：更新 `algo_packages/main_tasks/{mock_central,mock_hybrid,mock_patrol}` 与 `algo_packages/services/mock_perception`（集中式 `mock_central` 改用 `sdk.ctx.participants` 遍历参与设备并保持 `sdk.ctx.peers` 为空；移除旧 mock 中手工消费 `run.activated` 与轮询 `arm` 探测门控的旧写法）。
  2. **`T06` 全局启动屏障（`READY → ACTIVATED → RUNNING` + `run.running` 放行门控）**：
     - **双阶段状态分离（`schedule.py`、`client.py`、`daemon.py`、`arbitrator.py`、`scheduler.py`）**：
       - Agent 端严格区分 **已激活准备** 与 **已全局放行**：`run.activate` 仅确认本地准备并回 `run.activate_ack(ACTIVATED)`，此时控制门控仍关闭（离散与流两路控制均被拒，离散返回 `5002`，流直接丢弃不驱动 Adapter），且**不得**向端侧子进程发送 `run.activated`。
       - Ground 在收齐全员 `READY`、完成 `run.activate`（混合/分布式）、建立协同 `Router` 并将 `Run` 切为 `RUNNING` 后，统一向所有参与 Agent 发送单向 `run.running(run_id, context_epoch, started_at_ms)`；若含地面子进程，向地面子进程推送 `run.activated(run_id=..., started_at_ms=...)`（按 D06 省略或置 `null` `context_epoch`）。
       - 集中式主任务在 Agent 端同样须在收到合法 `run.running` 后才开启控制门控（`run.start` 时不提前放行），确保在地面子进程完成 `instance.ready` 与 Ground 切 `RUNNING` 前全队零有效运动输出；常驻 `service` 保持独立，绝不修改 `active_run_id` / `context_epoch` 且无需 `run.running` 放行。
       - Agent 收到 `run.running` 时严格校验 `run_id == active`、`context_epoch == current_epoch`、已激活准备且未在 `ended_runs` 中；全部通过后才放行控制门控并向端侧子进程推送 `run.activated(run_id=..., context_epoch=epoch, started_at_ms=...)`（按 D06 端侧必须携带 `context_epoch`）。
     - **异常路径零误放行**：重复 `run.running` 幂等忽略（不重复推 `run.activated`）；错 `run_id`、错 `context_epoch`、未激活、已撤权/停止（`ended_runs`）或断线后的迟到 `run.running` 一律丢弃不误放行；启动期任一节点失败、断线或取消/急停，已就绪/已激活节点统一撤权且绝不发 `run.running`。
     - **转绿 T01 冻结基线**：摘除 `tests/integration/test_baseline_early_release.py` 中 `test_no_motion_before_all_ready` 的 `@pytest.mark.xfail` 使其严格通过，并更新 `test_legacy_early_release` 断言确认早放行已消除（B 机未完成放行前 A 机零有效运动输出，全员放行后双机正常完成）。
- **涉及范围**：
  - `packages/swarm_comm/{local.py, schedule.py, client.py}`
  - `packages/swarm_sdk/__init__.py`（如需拆分 `ctx.py` 保持简洁低耦合）
  - `apps/swarm_ground/{supervisor.py, scheduler.py, link.py}`
  - `apps/swarm_agent/{supervisor.py, daemon.py, arbitrator.py}`
  - `algo_packages/main_tasks/{mock_central,mock_hybrid,mock_patrol}/**/main.py`、`algo_packages/services/mock_perception/agent/main.py`
  - `tests/unit/*`、`tests/integration/{test_baseline_early_release.py, test_agent.py, test_ground.py}`
- **明确不做 / 禁止项**：
  - 不做 `T07`（停止清理与多服务恢复重构）、不做 `T08–T10`（Adapter 契约 / 仲裁器重构 / 急停记录）、不做 `T11–T19`（四态交付 / `control.status` / `event.push` / `WaitResult` / `sdk.uav` / `sdk.comm` 扩展）；
  - 不改 `web_ui`、`docs/m4_experiments/`、`environment.yml`，不新增第三方依赖；
  - 不弱化 `extra="forbid", strict=True`，不改 M4 核心传输机制（D08）。
- **测试场景**：
  - `T05`：`auto_wait=True/False` 正常路径；已连 IPC 未发 `instance.ready` 超时回收无孤儿进程；Ground `launch()` 取消/超时竞态无残留进程；`SWARM_LOCAL_TOKEN` 读后即删；集中式 `SWARM_PEERS == []`、混合/分布式 `SWARM_PEERS` 排除自身；`ctx.participants/inputs/enu_origin/capabilities_of/has_capability/device_info/wgs84_to_enu/enu_to_wgs84`；`service` 无需等待放行且不改主任务授权。
  - `T06`：`test_baseline_early_release.py` 去 `xfail` 全绿；集中式/混合式/分布式三模式全员就绪前离散（`5002`）与流（丢弃）两路零有效输出；`run.activated` 端侧带 `context_epoch`、地面省略或 `null`；重复/错 `run_id`/错 `epoch`/未激活/已结束迟到 `run.running` 均不误放行；启动期单机失败、断线与取消均不放行且回收已就绪节点。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/integration/test_baseline_early_release.py
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  (cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
  ```

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本** HEAD `a30447c30bd421a976bc3d7bf16fb04a451f2f99`，下列改动未提交。新增 `packages/swarm_sdk/ctx.py`、`tests/unit/test_process_ready.py`。
- 派单前已有 HANDOFF.md 和 STATE.md 修改。本次仅更新 HANDOFF.md 的状态和第 2 节，保留 STATE.md。

**改动文件清单**
- `packages/swarm_comm/local.py` 注入环境、分离 IPC 鉴权和业务就绪，处理创建子进程时的取消。
- `packages/swarm_comm/{schedule,client}.py` 分离准备和全局放行，按连接、任务、epoch 及收帧时间门控。
- `packages/swarm_sdk/{__init__,ctx}.py` 提供只读上下文、自动或手动就绪与放行等待、断开唤醒。
- `apps/swarm_ground/{scheduler,link,supervisor}.py` 锁定启动快照、等待地面就绪、全队放行及启动中断清理。
- `apps/swarm_agent/{daemon,arbitrator,supervisor}.py` 注入端侧上下文、等待就绪并统一离散和流控制门控。
- `algo_packages/main_tasks/{mock_central,mock_hybrid,mock_patrol}/*/main.py` 使用 SDK 生命周期，集中式按参与设备寻址。
- `algo_packages/services/mock_perception/agent/main.py` 手动报就绪，独立运行。
- `tests/unit/{test_process_ready,test_swarm_agent,test_swarm_comm_extensions,test_swarm_sdk}.py` 覆盖回收竞态、上下文、等待和非法放行。
- `tests/integration/{test_agent,test_ground,test_baseline_early_release}.py` 覆盖三模式门控、启动中断和双机延迟基线。

**核心变更**
- T05 只有合法 instance.ready 才完成就绪。两侧真实子进程覆盖已连接未就绪超时、提前退出、等待中取消、创建后交付句柄前取消。
- T05 启动快照传递参与设备、能力、设备信息、输入和原点，peers 从实例排除自身得出。SDK 读取即删 Token，服务不等待主任务。
- T06 收齐 READY 和必要的 ACTIVATED 后复核原连接、授权和实例，建 Router、切 RUNNING，再逐机发 run.running。地面放行省略 epoch，端侧携带。
- T06 启动期断线、急停、取消和超时均不放行。迟到、重复、错任务、错 epoch 通知无效，放行前已收但延后消费的地空控制帧仍被拦截。

**实跑验证**
- `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/integration/test_baseline_early_release.py` → 2 passed，已移除 xfail。
- `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → 137 passed，无 xfail。
- `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → PASS smoke-1，双机各 80 帧，missed、pending 均为 0。
- `git diff --check` 通过。

**已知边界 / 遗留风险**
- 坐标转换采用 WGS84 原点处局部二维近似，适合小范围场地，不换算高度。验证限本机仿真，未联真机或历史版本。
- 单向放行保证全员完成准备后才发出，网络传输时延仍可能使各机开始执行的时刻不同。

**下批注意**
- 请 Gemini 分项复核 T05、T06，重点检查放行顺序和取消竞态。T07 及后续任务未展开。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（安全关键验收；分项结论：`T05` 通过、`T06` 通过）
- **逐项证据**：
  - **版本与范围核对**：基线提交 `a30447c30bd421a976bc3d7bf16fb04a451f2f99`，送审内容为未提交工作区（22 个跟踪文件修改 + 新增 `packages/swarm_sdk/ctx.py`、`tests/unit/test_process_ready.py`；已区分派单前仅有的 `HANDOFF.md`/`STATE.md` 改动）。`web_ui`、`docs/m4_experiments/`、`environment.yml` 均未改动，`git diff --check` 通过。
  - **T05 子进程就绪与上下文（通过）**：核对 `packages/swarm_comm/local.py`、`packages/swarm_sdk/{__init__,ctx}.py`、`apps/swarm_ground/{supervisor,scheduler}.py`、`apps/swarm_agent/{supervisor,daemon}.py`、4 个 mock 包与 `tests/unit/{test_process_ready,test_swarm_sdk}.py`。`LocalHost` 以 `ready` 集合与严格 `InstanceReady` 模型分离 IPC 鉴权和算法就绪；`spawn_component` 屏蔽创建期取消并强杀回收，两侧 supervisor 均在 `wait_ready` 超时/退出/取消路径彻底清理无孤儿进程（8 组真实子进程竞态用例全绿）；`RunScheduler.startup` 与 `LocalHost.issue` 完整注入 `SWARM_PACKAGE_KIND/PARTICIPANTS/PEERS/RUN_INPUTS/ENU_ORIGIN/CAPABILITIES/DEVICE_PROFILES`，集中式地面 `SWARM_PEERS == []`，`SWARM_LOCAL_TOKEN` 读取即删；`RunContext` 冻结防篡改并深拷贝可变属性，提供 `capabilities_of/has_capability/device_info/wgs84_to_enu/enu_to_wgs84`；`SwarmSDK(auto_wait=True/False)`、`signal_ready`、`wait_activated` 与 IPC 断开唤醒行为正确，旧 mock 已同步迁移。
  - **T06 全局启动屏障（通过）**：独立追踪全部安全关键失败路径：
    1. **三层门控拦截离散与流**：未收到合法 `run.running` 前，Ground 侧 `GroundLink.authorized()` 拒 `5002`，Agent 侧 `AgentClient.can_control(run, received)`（含按 `running_since` 拦截放行前已收但延后消费的控制/流帧）与 `MotionArbitrator.check()`（拦截 `starting` 和 `not running`）在离散与流两路均零有效输出；集中式/混合式/分布式三模式均受保护，常驻 `service` 保持独立不改授权。
    2. **无窗口全队放行与 D06 字段约束**：`RunScheduler.startup()` 复核原控制连接对象、在线、非冲突、非清理中、epoch 匹配与实例健康后，不经 `await` 建 `Router`、切 `RUNNING` 并同步将全部 `run.running` 入队，再推地面 `run.activated`（省略 `context_epoch`）；Agent 端 `handle_other()` 同步于控制通道读序中校验并放行，向端侧子进程推送带 `context_epoch` 的 `run.activated`，`SwarmSDK._read()` 严格按角色校验 `context_epoch` 存在性。
    3. **异常路径零误放行**：重复/错 `run_id`/错 `epoch`/未激活/已结束/非当前连接 `run.running` 全部丢弃；启动期 `GroundLink.emergency` 先设 `STOPPING` 封住提交窗口再发 P0 急停并停任务；启动期控制断线由 `AgentClient` `finally` 撤销未放行授权并回收子进程、`RunScheduler.monitor` 监测 `STARTING` 离线终止；外部取消 `start()` 由 `finish(run, "STOPPED")` 取消启动并回收全队。`test_baseline_early_release.py` 已摘除 `xfail` 且全绿。
  - **独立复跑结果**：
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -v tests/integration/test_baseline_early_release.py tests/unit/test_process_ready.py tests/unit/test_swarm_sdk.py tests/unit/test_swarm_comm_extensions.py` → `33 passed in 4.42s`。
    - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → `137 passed in 34.35s`（0 xfailed）。
    - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` → `PASS smoke-1`（双机各 80 帧，`missed=0, pending=0`）。
  - **未验证边界与后续建议**：
    - 仅在本机仿真验证，未联真机或历史版本旧端二进制；坐标换算为小范围平面近似且不换算高度。
    - 次要稳健性提示（不涉及误放行，不阻塞本批）：`packages/swarm_comm/client.py` 收到 `run.running` 后调用 `await self.local.send(body.run_id, "run.activated", ...)` 时若端侧子进程恰在该微秒窗口崩溃断连，`ConnectionClosed` 会冒泡触发一次控制链路重连，建议在 T07 停止/清理批次顺手捕获该 `ConnectionClosed` 以提升链路隔离度。
- **退回项**：无。
