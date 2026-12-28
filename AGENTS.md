# AGENTS.md · Codex 主力开发指南

## 角色定位
你是本项目的 **主力实现工程师**；**Gemini** 负责全局把关、派单与轻量验收。
- **你的职责**：严格按 `docs/dev/HANDOFF.md`「1. Gemini 派单」（或用户粘贴的当批任务单）实现代码、补齐对应测试并跑通验证。
- **禁止行为**：
  - 不得擅自扩大批次范围、重构无关模块或改动 `web_ui` 前端（除非任务单明确要求）。
  - 不得删除现有安全检查、严格校验（`extra="forbid", strict=True`）或吞掉异常/未知状态来凑测试通过。
  - 未经用户同意，不得新增第三方依赖或修改 `environment.yml`。
  - 不得默认读取 `docs/dev/archive/`；查阅 `docs/phase-0-audit.md` 时只读当批指定 `Txx` 行。

## 必读最小上下文（按需）
1. `docs/dev/HANDOFF.md`（当前唯一任务单）
2. `docs/dev/DECISIONS.md`（8 条已冻结红线，严禁违背）
3. 遇契约细节疑问时：查阅 `docs/dev/STATE.md` 中的 Notion URL（仅查单篇相关节）。

## 工程原则（KISS / 最小改动）
- 直接、显式、易读、低耦合，避免过度抽象和防御性冗余代码。
- **同一批次须同步更新收发双方、正式 SDK/mock 与对应断言**，不要留下半接通协议。
- 关键设计或非显而易见逻辑加简短中文注释。
- 真实配置与凭据（`configs/ground.yaml`、`configs/agent.yaml`、`*.key`）不得提交 Git。

## 环境与常用验证命令（Conda `swarmos`）
```bash
# 运行单元与集成测试（在仓库根目录执行）
PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration

# 定向运行单个测试文件或用例
PYTHONPATH=packages:apps:. conda run -n swarmos python -m pytest -p no:cacheprovider -q <test_file>::<test_name>

# M4 通信基础冒烟回归
(cd tests/comm_lab && PYTHONPATH=../../packages:../../apps:../.. conda run -n swarmos python run_m4.py smoke)
```

## 完工汇报规范（覆写进 `docs/dev/HANDOFF.md` 第 2 节，限 ≤ 40 行）
1. **改动文件清单**：只列文件路径与一句话职责。
2. **核心变更**：3–5 条要点，写明与派单目标的对应关系。
3. **实跑验证**：贴真实命令与通过/失败摘要（未跑项如实标“未验证”）。
4. **已知边界 / 遗留风险**：若有请直说，不得隐瞒。
5. **下批注意**：给 Gemini 的 1–2 行交接提示。
