# HANDOFF.md · 当前批次交接单

- **批次编号**：Batch 12
- **目标任务**：Web UI 正式前端升级（参考 `design/swarm_os_ui_design.html`）与后端只读观测/包目录补齐
- **当前状态**：`ACCEPTED`

## 1. Gemini 派单

- **基线提交与既有改动**：`HEAD = 21b71bc8119cbba4b8023890e225818e7b572c06`；派单前既有未提交文件：`?? design/swarm_os_ui_design.html`（只读设计参考稿，禁止改动或删除）
- **验收等级**：公共协议或状态机
- **设计依据**：
  - 交互与功能参考稿：`design/swarm_os_ui_design.html`
  - 本地规格：`docs/specs/M1-core-contract.md`（A.0–A.3 13 个 REST 接口、`/ws/ui` 帧格式、`FlightHealth`、`DeviceInfo`、`Run`）、`docs/specs/M2-runtime-platform.md`（4 步预检、`3002` 能力引导、`4003` 双哈希）、`docs/specs/M5-acceptance.md`（C1/C2 能力）、`docs/guides/real-drone-onboarding.md`（局域网 `ssh`/`rsync`/`agent.yaml` 部署命令与真机安全边界）
  - 冻结决策：`D01–D10`
- **目标与完成判据**：
  1. **地面后端只读兼容补齐**：
     - `packages/swarm_comm/realtime.py`：`RealtimeStateStore.telemetry()` 保留全部既有键，额外从 `node.latest` 补齐 `enu_pose`、`battery_percent`、`armed`、`in_air`、`rc_override`、`sample_seq`、`session_id`。
     - `apps/swarm_ground/api.py`（及 `apps/swarm_ground/registry.py`）：`GET /api/packages` 保留 `ground_packages`（继续通过 `InstalledPackageSummary` 严格校验）和 `agent_packages` 不变，新增只读顶层键 `package_catalog`（每项含 `package_id`、`version`、`kind`、`name`、`decision_mode`、`spatial_type`、`default_params`、`required_capabilities`、`provided_capabilities`、`manifest_hash`、`component_hashes`、`components`）。
     - `tests/integration/test_ground.py`：新增针对 `package_catalog`（含 `pkg.patrol.dual_area`）和 `ui.telemetry_batch` 扩展字段的断言。
  2. **前端协议层完整对齐 M1 后端**：
     - `apps/web_ui/src/api/client.ts`：对齐全部 13 个 REST 接口（`POST/PUT /api/devices` 严格仅发 `agent_id/device_id/device_type/source_type/device_token`；`POST /api/runs/preflight` 与 `POST /api/runs` 发 `{ package_id, version, participants, inputs, enu_origin? }`；`POST /api/agents/{id}/emergency` 发 `{ scope, action, ...(scope==='TASK'?{target_run_id}:{}) }`；`GET /api/packages` 解析 `ground_packages/agent_packages/package_catalog`；预检解析 `suggested_actions` 的 `action_type`/`version`）；所有 `localStorage` 访问统一加 `try/catch` 安全封装。
     - `apps/web_ui/src/api/useGround.ts`：`/ws/ui` 严格解析 `{ type, ts_ms, data }` 帧，8 Hz `ui.telemetry_batch` 原地合并更新机队遥测与轨迹 `tracks`（不得导致 UI 按钮失焦/无法点击），`ui.event` 正确处理 `SystemEvent` 及 `EMERGENCY_TIMEOUT`/`TIMEOUT_UNKNOWN` 顶栏强告警。
  3. **保留既有地图引擎与整体配色风格，并将地图配色统一为整体风格**：
     - 保留 `MapSurface.tsx` + `CesiumMapEngine.ts`（3D 默认）+ `FlatEnuCanvasEngine.ts`（2D 切换及降级）+ `Drawing.tsx` + `adaptScene.ts` + `scene.ts`，**不得**替换掉 Cesium/Flat 地图引擎；保留 `style.css` 暗/亮双主题整体配色风格。
     - 统一调整 `CesiumMapEngine.ts`、`FlatEnuCanvasEngine.ts`、`scene.ts`、`droneHeadingMarker.ts`、`adaptScene.ts` 中的地图颜色：暗色底图背景 `#0e1015`、网格 `#1e2433` / 轴线 `#334155`、坐标文字 `#94a3b8`、深色标签牌 `#181c25` + `#3b82f6`/`rgba(148,163,184,0.35)` 描边 + `#f1f5f9` 文字；亮色底图背景 `#f1f5f9`、网格 `#cbd5e1` / 轴线 `#64748b`、坐标文字 `#475569`、白色标签牌 `#ffffff` + `#2563eb`/`#cbd5e1` 描边 + `#0f172a` 文字；无人机/覆盖层/连线色与整体 `--accent/--cyan/--green/--amber/--red/--muted` 保持协调一致。
  4. **参考 `design/swarm_os_ui_design.html` 实现全部工作区与功能**：
     - TopBar（连接设置弹窗、在线/REAL/SIM 摘要、任务胶囊、明暗主题、恢复悬停、HOLD、二次确认 LAND、`TIMEOUT_UNKNOWN` 告警横幅）。
     - 左侧导航栏：`任务 (1)` / `包库 (2)` / `日志 (3)` / `组网 (4)` / `部署 (5)` / `AI (6)` / `＋`（接入新设备）；全宽工作区（组网/部署）打开时自动隐藏底部 AI 胶囊与机队栏，无遮挡。
     - 任务中心（`package_catalog` 驱动 6 套模板 + C1、`default_params` 动态表单、参与设备选择、`LOCAL_ENU`/`WGS84` + 地图标绘 + 24×12 示例区、实时预检与 `3002` C2 一键补齐、启动与执行看板含 `business_success`/扁平指标/`node_results`/停止）。
     - 包库与服务（常驻服务启停 + 双哈希核对与 `4003` 漂移高亮）、事件日志（500 环 + 级别筛选 + 点击选机）。
     - 单机检视器（`REAL`/`SIM`/`device_type` 徽章、10 项三态 `FlightHealth` 矩阵且 `null` 明确标示“未知”绝不伪装为健康、真机 `failsafe==null` 遥控监护警示、`DEVICE`/`TASK` 急停/二次确认降落/恢复、控制原语开关）。
     - 组网工作区（完整保留 `NetworkWorkspace.tsx` + `TopologyCanvas.tsx` 的可拖动节点拓扑、空白平移、滚轮缩放、悬停与选中卡片、自动排布、居中、P2P 预演、全屏网图、分屏拖拽；表格对齐真实字段并增加「推送」跳转按钮）。
     - 设备配置弹窗（严格按 M1 字段、随机 Token、`sim`/`px4_bridge` `agent.yaml` 预览与复制）。
     - AI 调度基础（底部悬浮 AI 指令胶囊 + `⌘K` 唤醒 + 上拉对话窗 + 左侧独立 AI 历史侧栏与 `＋ 新对话` + `local` 规则引擎与可插拔 `llm` 配置位；自然语言生成结构化草案后**必须**经真实 `POST /api/runs/preflight` 与地图叠加层预览，且仅在操作员显式点击确认后才下发启动，禁止自动起飞/执行）。
     - 机载部署工作区（参考 `design/swarm_os_ui_design.html` 的两栏布局与交互，可从已登记设备带入参数，实时生成与 `docs/guides/real-drone-onboarding.md` 一致的 `ping`/`ssh`/`rsync`/`agent.yaml`/ROS Bridge/Agent 完整脚本并支持一键复制与命令预览；本批明确标示为“命令生成与预览模式，真实服务端 SSH 通道待后续批次接入”，**严禁伪造成功连接/推送假象**，严禁持久化明文 SSH 密码）。
- **涉及范围**：`packages/swarm_comm/realtime.py`、`apps/swarm_ground/api.py`、`apps/swarm_ground/registry.py`、`tests/integration/test_ground.py`、`apps/web_ui/src/**`
- **明确不做 / 禁止项**：
  - 不得修改或删除 `design/swarm_os_ui_design.html`。
  - 不得新增第三方 Python 或 npm 依赖（不改 `environment.yml` 和 `apps/web_ui/package.json` 依赖）。
  - 不得替换 `CesiumMapEngine` / `FlatEnuCanvasEngine`，不得改坏整体暗/亮主题配色。
  - 不得修改 `apps/swarm_agent`、`packages/swarm_common` 线协议模型、`ros_drivers/`、`algo_packages/`、`configs/ground.yaml`、`configs/agent.yaml`。
  - 不得在 Ground 后端开放真实 SSH/shell 子进程执行接口（留待后续安全关键批次）。
- **测试场景**：
  1. 后端：`GET /api/packages` 兼容 `InstalledPackageSummary` 并返回 `package_catalog`；`/ws/ui` `ui.telemetry_batch` 包含 `enu_pose` 等新增字段且频率维持 5–10 Hz；原有全量 unit+integration 与 M4 smoke 全部通过。
  2. 前端：`npm run build`（`tsc --noEmit && vite build`）0 错误。
  3. 联调验证：实跑 `swarm_ground` + 2 台仿真 `swarm_agent` + `web_ui`（或 headless 浏览器验收），核对 `/ws/ui` 实时在线、明暗主题下地图配色与整体风格一致、10 项 `FlightHealth` 三态、C1 预检 `3002` 一键补齐并启动、AI 胶囊生成草案并走真实预检+地图预览、组网拓扑拖拽与自动排布、部署页脚本生成且无底栏遮挡。
- **必跑验收命令**：
  - `(cd apps/web_ui && npm run build)`
  - `conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration`
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)`
  - `git status --short -uall && git diff --check`

## 2. Codex 完工汇报（限 ≤ 40 行）

- **送审版本**　HEAD `21b71bc8119cbba4b8023890e225818e7b572c06`，本批均未提交。开工前已有 `docs/dev/{DECISIONS,HANDOFF,STATE}.md` 修改和未跟踪的 `design/swarm_os_ui_design.html`，仅续写 HANDOFF 第 2 节与状态。
- **退回项 1 返工与复测**（本轮仅改下列两处前端和交接单）
  - `apps/web_ui/src/style.css` 将提示条移至顶部 60px，告警出现时下移至 102px，窄屏下移至 146px，长提示限高滚动。`apps/web_ui/src/components/Assistant.tsx` 补齐输入框保留焦点时点击重展开。
  - 真实 `test_ground.lab` 双仿真 + `vite preview --host 127.0.0.1 --port 5173 --strictPort` + 临时 Playwright 脚本 `node verify.cjs`。Headless Chrome 禁用 WebGL 触发真实降级提示，通过 Ground 注入 EMERGENCY_TIMEOUT 测试事件叠加告警。
  - 1440×900、390×844、360×640 均通过。elementFromPoint 命中输入框、发送、提示条及机队按钮，提示条与告警、AI 窗、底栏无重叠。Esc 保留焦点后再次点击可展开，发送草案与点击关闭提示均成功。
  - 三次真实 `POST /api/runs/preflight` 均为 HTTP 200、业务码 3002，未请求启动。返工复跑 `(cd apps/web_ui && npm run build)` 53 模块通过，`conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` 230 passed (110.20s)，下列 M4 smoke 再次 PASS，双端 missed=0，Git 检查通过。
- **改动文件清单**（前端路径相对 `apps/web_ui/src/`，＋为新增）
  - `packages/swarm_comm/realtime.py` 补齐遥测。 `apps/swarm_ground/{api,registry}.py` 暴露只读目录。 `tests/integration/test_ground.py` 核对目录、旧摘要和实时字段。
  - `api/{client,useGround}.ts` 负责请求、帧解析与状态合并。 `main.tsx`、＋`utils/storage.ts` 处理连接与受限存储。
  - `App.tsx`、`style.css`、`components/TopBar.tsx` 组织工作区、主题和安全控制。
  - `components/{MissionDrawer,Drawing,ServicesDrawer}.tsx`、＋`components/mission.ts` 处理标绘、预检、启停和结果。
  - `components/{AgentInspector,EventsDrawer}.tsx` 展示三态健康和事件。
  - `components/{NetworkWorkspace,TopologyCanvas,DeviceModal}.tsx` 负责组网、设备登记和部署入口。
  - ＋`components/{Assistant,Deploy}.tsx`、＋`utils/agentYaml.ts` 负责对话草案、部署预览与配置生成。
  - `map/{scene,adaptScene,droneHeadingMarker}.ts`、`map/engines/{CesiumMapEngine,FlatEnuCanvasEngine}.ts` 统一地图配色、图层与标签缓存。
- **核心变更**
  1. 保留原摘要校验与推送节奏，新增 package_catalog 和 7 个遥测字段。前端对齐 13 个 REST 接口和 3 类 UI 帧。
  2. 目录驱动 7 个主任务，支持 ENU/WGS84、3002 补齐复检、双哈希核对、业务指标和节点结果。
  3. 保留双地图与拓扑，新增十项状态、未知值警示、500 条日志筛选、分作用域控制与超时告警。
  4. local 引擎只生成仿真草案，复用地图与真实预检，补齐和启动分别人工确认。部署只生成分终端命令，无 SSH 执行接口。
- **实跑验证**
  - `(cd apps/web_ui && npm run build)` 通过，tsc 0 错误，Vite 构建 53 个模块。
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/integration/test_ground.py::test_rest_and_ws` 1 passed。
  - `PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` 230 passed。
  - `(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)` PASS，双端 missed=0。
  - `npm run dev -- --host 127.0.0.1 --strictPort` + test_ground.lab 双仿真 + 临时 Playwright/Chrome 脚本，实测在线、Cesium 明暗主题、2D 标绘、WGS84 预检、AI 草案地图、3002 补齐及显式启动，C1 SUCCEEDED，business_success=true，2/2 成功，3 个节点结果，检测 10 次。
  - 浏览器实测拓扑拖动与自动排布、P2P 预演、设备增改删、推送跳转及全宽无遮挡。Humble 预览 YAML 经 swarm_agent.config.load_config 解析通过。
  - 浏览器模拟响应验证三态、真机监护、双击确认 LAND、TASK/DEVICE 请求体、TIMEOUT_UNKNOWN 横幅和 4003 高亮。未发送真机指令。
  - `git status --short -uall && git diff --check` 已核对，空白检查通过。
- **已知边界**　未实测真机、ROS 驱动和远程部署。AI 历史限当前页面会话，llm 仅保留配置位。单包同步需填仓库相对目录。
- **下批注意**　派单列出的 M1/M2 文件名与仓库不同，接口与四步预检按 `docs/specs/M1-ground.md` 第 03 节及附录 A 核对。请独立复核安全控制与人工确认路径。

## 3. Gemini 验收结论

- **结论**：`ACCEPTED`（首轮因 `.toast` 与 `.assistant` 重叠退回，返工复验通过）
- **逐项证据**：
  - **基线与范围**：`HEAD = 21b71bc8119cbba4b8023890e225818e7b572c06`（工作区未提交）；26 个跟踪文件 + 5 个 `apps/web_ui/src/` 新增文件，未触及 `design/swarm_os_ui_design.html` 与任何禁止路径（`apps/swarm_agent`、`packages/swarm_common`、`ros_drivers/`、`algo_packages/`、`configs/`、`environment.yml`、`apps/web_ui/package.json`），`git diff --check` 零告警。
  - **后端只读补齐与回归**：`packages/swarm_comm/realtime.py`、`apps/swarm_ground/{api,registry}.py`、`tests/integration/test_ground.py` 均向后兼容；无 `PYTHONPATH` 独立复跑 `conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration` → **230 passed (107.67s)**（Codex 返工后亦无 `PYTHONPATH` 复跑 230 passed）；M4 `smoke` → **PASS**（双机 `missed=0`）。
  - **前端协议、地图与安全控制**：13 REST 与 `/ws/ui` `{ type, ts_ms, data }` 严格对齐 M1 契约，全源码零裸 `localStorage`；保留 `CesiumMapEngine` + `FlatEnuCanvasEngine` 与可拖动 `TopologyCanvas`，`mapColors` 统一暗/亮地图配色；10 项三态 `FlightHealth`、真机 `failsafe==null` 警示、双击确认 `LAND`、`DEVICE`/`TASK` 作用域、`Assistant` 人在回路草案、诚实 `Deploy` 命令预览模式均核对通过。
  - **返工复测证据**：核对 `apps/web_ui/src/style.css`（`.toast` 移至 `top: 60px; max-height: 20vh; overflow: auto;`、`.alarm~.toast { top: 102px }`、窄屏 `146px`）与 `Assistant.tsx`（`<input onClick={() => toggle(true)}>`）；独立复跑 `(cd apps/web_ui && npm run build)` → **tsc 0 错误，53 模块 647ms 构建成功**；独立起真实 `GroundDaemon` + 2 台仿真 `AgentDaemon` + `vite preview` + Headless Chrome CDP 复测：`.toast` 位于顶部（`top: 60, bottom: 96.1`）与 `.assistant`（`top: 757.9`）零重叠，AI 输入框展开→收起→重开→提交草案→触发真实 `POST /api/runs/preflight` 返 `3002`→确认按钮禁点→点击「确认一键补齐能力并复检」→复检 `✓ 全部通过`→点击关闭 `.toast` 全部通过（`realErrors: []`），截图目检无遮挡。
  - **未验证边界**：未做真机、`ros_drivers` 与真实远程 SSH 实测；AI 对话历史限当前页面会话，`llm` 仅保留配置位。
- **退回项**：无（首轮退回项 1 已修复并复验通过）。
