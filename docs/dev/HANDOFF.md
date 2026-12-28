# HANDOFF.md · 当前批次交接单

> 本文件**只存当前唯一活跃批次**。验收通过后由 Gemini 整份归档至 `docs/dev/archive/batch-XX-<Txx>.md`，再重置为空白模板。

- **批次编号**：`Batch 01`
- **目标任务**：`T01`
- **当前状态**：`ASSIGNED`（状态流转：`DRAFT` → `ASSIGNED` → `IN_REVIEW` → `ACCEPTED` / `REWORK`）

## 1. Gemini 派单（当前批次任务书）

- **目标与完成判据**（依据 audit T01 行，**只加测试与样例，不改业务代码**）：
  1. 新增两机夹具：A、B 两机，B 延迟 `READY` 或延迟 `run.activate` 响应；记录 A 的 Adapter 调用、`Run`/实例状态与 IPC 的**带时间戳时间线**。
  2. **复现早放行**：当前代码下，B 尚未放行时 A 已出现有效运动输出（Adapter 调用）。以特征化测试固定「旧行为」，断言中注释写明"T06 修复后此断言应翻转"。
  3. 同文件再写 **新要求** 测试 `test_no_motion_before_all_ready`（任一节点未放行前全队 Adapter 零有效运动调用），标 `@pytest.mark.xfail(strict=True, reason="T06 启动屏障未实现")`，保证基线仍全绿，T06 修复后 strict 会强制摘标。
  4. 冻结样例：`tests/fixtures/contracts/` 下保存 JSON，分 `legacy/`（当前线上格式的请求、响应、坏样例）与 `target/`（M0/M4 新要求样例，仅限 T01–T03 涉及：`ground.hello`、`run.start`、`run.activate`、非法 `control` 载荷）。JSON 本身保持纯净（不加说明键），新旧差异统一写在 `tests/fixtures/contracts/README.md`。样例只作文档与后续批次引用，本批不要求被现有代码消费。
- **涉及范围**：`tests/integration/test_baseline_early_release.py`（新）、`tests/fixtures/contracts/**`（新）；可复用 `tests/integration/test_ground.py` 的 `Lab`/`lab()`（优先 import 或最小抽取，不改其现有用例行为）。
- **明确不做 / 禁止项**：不改 `apps/`、`packages/` 任何源码；不改 `web_ui`、`docs/m4_experiments/`、`environment.yml`；不实现 T02–T06 任何修复；不删或弱化现有断言；不新增依赖；不提交 `configs/ground.yaml` 等真实配置。
- **必跑验收命令**：
  ```bash
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/integration/test_baseline_early_release.py
  PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
  ```
  预期：新文件为「特征化测试 passed + 新要求 xfailed」；全量为 75 passed + 新增，无失败。
- **给 Codex 的提示词**（直接复制发送）：
  > 读 `AGENTS.md`、`docs/dev/HANDOFF.md`、`docs/dev/DECISIONS.md`，做 Batch 01 / T01（`docs/phase-0-audit.md` 仅读 T01 行）。只加测试与样例、不改 `apps/` `packages/` 源码：①复用 `tests/integration/test_ground.py` 的 `Lab` 写两机夹具，让 B 延迟 READY/`run.activate`，记录 A 的 Adapter 调用 + 状态 + IPC 时间线；②特征化测试固定"当前早放行"旧行为；③再写 `test_no_motion_before_all_ready` 并 `xfail(strict=True, reason="T06 启动屏障未实现")`；④在 `tests/fixtures/contracts/{legacy,target}/` 冻结 `ground.hello` / `run.start` / `run.activate` / 非法 `control` 载荷的请求、响应、坏样例，附 `README.md` 说明新旧差异。跑 HANDOFF 里两条验收命令，并按模板把 ≤40 行完工汇报写入 HANDOFF 第 2 节。

## 2. Codex 完工汇报（限 ≤ 40 行）

- **改动文件清单**：_（路径 + 一句话职责）_
- **核心变更**：_（3–5 条要点）_
- **实跑验证**：_（命令 + 输出摘要；未跑项如实标“未验证”）_
- **已知边界 / 遗留风险**：_（如无写“无”）_
- **下批注意**：_（1–2 行提示）_

## 3. Gemini 验收结论

- **结论**：_（`ACCEPTED` / `REWORK`）_
- **核对依据**：_（`git diff --stat` + 实跑结果摘要）_
- **问题清单（若退回）**：_（无）_
- **归档操作**：
  - [ ] 已归档至 `docs/dev/archive/batch-XX-<Txx>.md`
  - [ ] 已更新 `docs/dev/STATE.md` 勾选状态与下一步
  - [ ] 已重置本文件为下一批次
