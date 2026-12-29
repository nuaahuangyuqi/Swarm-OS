# 无人集群操作系统

**[新手部署操作手册](docs/guides/deployment-guide.md)** · 从本机仿真到局域网多机，逐步演练。

**[无人机小白真机接入与局域网 SSH 部署实操手册](docs/guides/real-drone-onboarding.md)** · 先做 PX4 SITL，再做拆桨台架检查。

## 目录结构

- `packages/`：共享基础包（`swarm_common` M0、`swarm_comm` M4、`swarm_sdk` M3）
- `apps/`：可独立部署的主程序（`swarm_ground` M1、`swarm_agent` M2、`web_ui`）
- `algo_packages/`：可插拔算法包（`builtin_primitives/`、`services/`、`main_tasks/`）
- `configs/`：静态配置模板（真实配置与凭据不入 Git）
- `tools/lan_bench/`：跨主机局域网通信测网与离线对账工具
- `tests/`：测试与回归套件（`comm_lab/` 原 M4 通信回归、`unit/`、`integration/`）
- `docs/m4_experiments/`：M4 实验方案与历史报告归档

## 安装与本地双机仿真

从仓库根目录执行。首次创建环境后安装五个本地包，算法进程使用宿主的 Python 和已安装的 SDK。可编辑安装要求保留源码目录。

```bash
conda env create -f environment.yml  # 已有 swarmos 时跳过
conda activate swarmos
unset PYTHONPATH
pip install --no-build-isolation --no-deps -e packages/swarm_common -e packages/swarm_comm -e packages/swarm_sdk -e apps/swarm_ground -e apps/swarm_agent
```

在三个终端分别激活环境并运行下面三条命令，每个终端一条。Ground 单进程监听本机 8765，两个 Agent 分别模拟一架飞机。示例凭据公开，仅用于本机回环。跨主机部署时使用私有配置、逐机匹配的随机凭据、实际监听地址和受信任的 WSS 证书。不要提交真实配置和密钥。配置位于 `configs/` 时，相对包路径从该目录的上一级解析，其他位置从配置文件所在目录解析。

```bash
python -m swarm_ground --config configs/ground.example.yaml
python -m swarm_agent --config configs/agent.example.yaml
python -m swarm_agent --config configs/agent02.example.yaml
```

### 无 UI 运行 patrol_dual_area

在第四个终端使用 Bash 和 Python 3。先看两个 Agent 是否均为 `FRESH` 且 `reconciling=false`。下列函数只访问本机示例服务。

```bash
api() {
  curl -sS -H 'Authorization: Bearer replace-with-operator-token' -H 'Content-Type: application/json' "http://127.0.0.1:8765/api/$1" "${@:2}"
}
run_id() { python -c 'import json,sys; print(json.load(sys.stdin)["run_id"])'; }
api state | python -m json.tool
patrol='{"package_id":"pkg.patrol.dual_area","version":"0.1.0","participants":["agt-sim01","agt-sim02"],"inputs":{"spatial":{"type":"polygon","frame":"LOCAL_ENU","points":[{"x_e_m":0,"y_n_m":0},{"x_e_m":24,"y_n_m":0},{"x_e_m":24,"y_n_m":12},{"x_e_m":0,"y_n_m":12}]}}}'
api runs/preflight -d "$patrol"
```

首次预检应返回 `3002` 和启用建议。两机空闲时启用航点原语，启动双机感知服务。

```bash
for agent in agt-sim01 agt-sim02; do
  api "agents/$agent/primitives" -d '{"package_id":"pkg.builtin.waypoint","version":"1.0.0","capability":"control.l2_waypoint","enabled":true}'
done
service_id=$(api runs -d '{"package_id":"pkg.template.minimal_service","version":"0.1.0","participants":["agt-sim01","agt-sim02"]}' | run_id)
echo "$service_id"
```

等待服务进入 `RUNNING`，两机均出现 `vision.target_detect`。再次预检，确认 `ok=true` 后启动。

```bash
api runs/preflight -d "$patrol"
```

```bash
patrol_id=$(api runs -d "$patrol" | run_id)
echo "$patrol_id"
api state | python -c 'import json,sys; print(json.dumps(json.load(sys.stdin)["current_main_run"], ensure_ascii=False, indent=2))'
```

重复最后一条查询直到终态。检查 `status`、`result.business_success`、`result.metrics`、`result.overlays` 和逐机 `node_results`。需要中途停止时执行下面第一条，已自然结束则跳过。确认主任务已结束后单独停止服务。

```bash
api "runs/$patrol_id/stop" -d '{}'
api state
api "runs/$service_id/stop" -d '{}'
api state
```

确认 `active_services` 为空且设备已清理，再依次在两个 Agent 和 Ground 终端按 Ctrl+C。

## 常用验证命令

```bash
env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
(cd tests/comm_lab && env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke)
```

通信专项入口与逐项结果见 [M5 仿真核验记录](docs/dev/m5-sim-verification.md)。
