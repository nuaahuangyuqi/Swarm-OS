# 无人集群操作系统

## 目录结构

- `packages/`：共享基础包（`swarm_common` M0、`swarm_comm` M4、`swarm_sdk` M3）
- `apps/`：可独立部署的主程序（`swarm_ground` M1、`swarm_agent` M2、`web_ui`）
- `algo_packages/`：可插拔算法包（`builtin_primitives/`、`services/`、`main_tasks/`）
- `configs/`：静态配置模板（真实配置与凭据不入 Git）
- `tools/lan_bench/`：跨主机局域网通信测网与离线对账工具
- `tests/`：测试与回归套件（`comm_lab/` 原 M4 通信回归、`unit/`、`integration/`）
- `docs/m4_experiments/`：M4 实验方案与历史报告归档

## 开发环境（Conda `swarmos`）

```bash
conda activate swarmos
```

如需在新机器重建环境：

```bash
conda env create -f environment.yml
conda run -n swarmos pip install --no-build-isolation --no-deps -e packages/swarm_common -e packages/swarm_comm
```

## 常用验证命令

```bash
# 运行 M4 通信基础冒烟回归
cd tests/comm_lab
conda run -n swarmos python run_m4.py smoke
```
