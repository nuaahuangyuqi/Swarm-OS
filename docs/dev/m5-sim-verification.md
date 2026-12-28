# Batch 09 · M5 仿真核验记录

2026-12-28，HEAD `dfb5bba970a1096ab4275651ea8698eb577e1344`，含未提交的 README、示例配置、通信夹具、单元与集成测试及本记录。派单时已有 HANDOFF、STATE 改动，STATE 未动。未改平台、环境、前端和历史报告。依据 M5 §02–03、审计 §5 和 D08。M2 本地止于 §06，部署项按 §02 和加载器核对。

## 复跑与日志

本机 macOS，已有 Conda swarmos、Python 3.12、SimAdapter、回环 WebSocket，未设置 PYTHONPATH。五个包使用可编辑安装，未从空环境重建 Conda。CLI 测试使用独立临时根目录、随机端口、相对包路径、三个宿主进程与真实算法进程。其他集成用例按场景使用同进程宿主、真实 IPC 或受控替身。性能数据仅代表本机一轮。

```bash
conda run -n swarmos pip install --no-build-isolation --no-deps -e packages/swarm_common -e packages/swarm_comm -e packages/swarm_sdk -e apps/swarm_ground -e apps/swarm_agent
env -u PYTHONPATH conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration
(
  cd tests/comm_lab
  env -u PYTHONPATH conda run -n swarmos python run_m4.py smoke
  for suite in faults batch4 e12 e20 e17 e21 e14 e15 e16 e22; do
    env -u PYTHONPATH conda run -n swarmos python run_m4.py "$suite" --trials 1 || exit 1
  done
)
```

pytest 全量 198 例通过，耗时 93.46 s。本机临时输出为 `/tmp/b09/all`，README 演练输出为 `/tmp/b09/rest`。下表 `G/xxx` 表示将 pytest 命令末尾两个目录替换为 `tests/integration/test_ground.py::test_xxx`，其余同理。多入口以逗号分列，同组沿用前缀。加 `-s` 可看到 E23 分段计时。

- 集成组 G、A、L、X、T、B 分别对应 `test_ground.py`、`test_agent.py`、`test_action_loop.py`、`test_sdk_exchange.py`、`test_templates_c1.py`、`test_baseline_early_release.py`。
- 单元组 UG、UA、UD、UC、UT 分别对应 `tests/unit/` 下的 `test_swarm_ground.py`、`test_swarm_agent.py`、`test_sdk_domains.py`、`test_swarm_comm_extensions.py`、`test_templates.py`。
- 通信专项均通过。原始日志在本机忽略目录 `tests/comm_lab/results/20261228-HHMMSS-子命令/`。对应时间为 smoke 183906、faults 183913、batch4 184351、e12 183949、e20 184018、e17 184130、e21 184151、e14 184333、e15 184339、e16 184341、e22 184406。smoke 4 s 内 16 次 RPC，最大 5.21 ms。batch4 覆盖 10 条转发、5 条 ACK、540 个事件、慢客户端隔离、7.968 Hz 推送，结束时 active_workers=0。
- 首轮 batch4 暴露旧服务角色、跨任务消息和事件字段失配，重启组暴露实例字段缺失及结果缺 reported_by。修复收发夹具后复跑通过。batch4 故意给服务授权的负例仍触发 1001。SDK 越窗对外回执为 window_exceeded。断联测试初版在首帧后立即恢复有时被拒，现等待端侧看门狗确认链路恢复和 HOLD 完成，再发一次 resume。

### LAN 工具

已在 swarmos 中从 `tools/lan_bench/` 分终端执行等价命令。使用全新输出目录，两端共用同一目录。Ground 自动结束后停止 Agent 再对账。三份工具无需改动。

```bash
python ground_emitter.py --host 127.0.0.1 --port 18765 --devices configs/devices.example.json --duration 3 --trial-id lan01 --out-dir lan01
python agent_emitter.py --url ws://127.0.0.1:18765 --agent agt-sim01 --token replace-with-a-random-token --trial-id lan01 --out-dir lan01
python verify.py lan01
```

本次临时目录 `/tmp/b09/lan.z8psGc`。预热 1 s，控制 10 Hz、流与遥测 20 Hz，31 次 RPC 含急停，超时、重复、错配、重连均为 0，RPC P95 1.178 ms、最大 1.716 ms，遥测间隔 P99 50.905 ms。未测跨主机无线网络、TLS 或实飞。

## 业务与模式

| 项目 | 入口 | 预期 | 实测与结论 |
|---|---|---|---|
| C1 | T/patrol，UT/patrol_waits_for_each_action，UD/capability_permissions_replay_and_loss | 两机三实例串行等待动作、感知时效、失败不误报 | 仿真通过。解锁、起飞、航点、降落逐条等终态，感知上限 0.5 s，拒起飞或航点失败均返回业务失败。README 实跑成功 2 机、检测 12 次，集成校验 4 个图层结构。图层展示延期 |
| C2 | G/manifest_only_ground，three_modes_and_c2，rest_primitive_recheck_and_failed_service，T/patrol | 未安装、未启用、失败分支与取消、复查 | 后端通过。3001、3002、3003，预检不启动服务，启用两机原语与服务后复查通过并起飞。弹窗延期 |
| C3 | T/patrol，UD/capability_permissions_replay_and_loss，G/service_loss_and_run_isolation | 独立服务约 10 Hz，不挤占协同队列 | 通过。频率断言 8–12 Hz，服务控制拒绝 6002，协同队列空，主任务结束后服务继续，崩溃清缓存 |
| C4 | G/service_loss_and_run_isolation，rest_preflight_and_double_start | 主任务互斥且新旧隔离 | 通过。运行中 5001，停止后新 ID，旧路由关闭、回执和定时器清空，跨任务包拒转发 |
| C5 | L/link_loss_resume_and_degraded，UG/monitor_loss_thresholds_and_latched_gap | 失联唤醒、缺口锁存、保持时按 P4 降级 | 通过。调度器在 5.00 s 尚未标 LOST，5.01 s 判 LOST，实链路首次超过 5000 ms 后 0.5 s 内取得 DEVICE_LOST。恢复仍 HOLDING，模拟地面算法成功退出得 DEGRADED，显式恢复后按 P5 为 SUCCEEDED，两者均保留缺口 |
| C7 | G/separate_cli_processes | 按节点替换、重启对账和同版本漂移拦截 | 通过。模板派生 pkg.external.survey，地面和端侧只复制本地组件。双 FRESH，重启恢复服务，三份结果含两份外部采样。仅改 B 源码并重启，预检 4003。宿主 wait 后进程组消失 |
| M-C | T/split_deployment | 两端不装集中式业务包 | 通过。仅 ground 实例，收齐双机指标 |
| M-D | T/split_deployment | 无地面算法进程的双端中转 | 通过。仅 A/B 实例，各自结果含对端指标 |
| FLY | 节点 5 | 双机同场实飞 | 未验证，留待 T34 |

## 异常注入

| 项目 | 入口 | 预期 | 实测与结论 |
|---|---|---|---|
| E1 | L/link_loss_resume_and_degraded | 短断不标 LOST，恢复后保持 | 通过。阻断 3 s 不标 LOST，无缺口，恢复为 HOLDING，普通降落拒绝，显式 resume 后 ACTIVE |
| E2 | 同 E1 | 长断锁存，禁止自动恢复 | 通过。阻断 8 s 后仍 HOLDING，显式 resume 可恢复，缺口不消失 |
| E3 | UG/monitor_loss_thresholds_and_latched_gap | 从最后一机 LOST 算 15 s | 通过。调度器注入单调时间，10 s 一机失联，12 s 全失联，26.99 s RUNNING，27 s FAILED |
| E4 | G/frozen_sample_blocks_preflight，faults | 心跳正常但冻结应拒启动 | 通过。心跳递增、源序号不变、STALE、2002，未建任务。专项冻结 40 帧，另机推进 40 帧 |
| E5 | e15，UC/activation_revoke_replay | 重启换身份，旧任务隔离 | 通过。A 的 boot、session 均变，首样本 [1,1]，旧授权清空，旧指令 6001 |
| E6 | G/rest_preflight_and_double_start | 并发只允许一次启动 | 通过。HTTP 双发一项 STARTING，另一项 409/5001 |
| E7 | faults，L/action_paths，UA/ledger_scope_and_fingerprint | 幂等、旧序号与 TTL | 通过。原指令执行一次，冲突 1001、重放 6005 各两次，本地排队 30 ms 超 5 ms TTL 拒执 |
| E8 | G/service_loss_and_run_isolation，UD/capability_permissions_replay_and_loss | 服务故障单独收敛 | 通过。杀服务后 FAILED、CAPABILITY_LOST、能力及缓存移除，主任务 RUNNING |
| E9 | UA/blocking_plugin_timeout，managed_primitive_and_stream，G/emergency_preempts_blocked_primitive | 阻塞和后台异常不得阻断急停 | 通过。450 ms 阻塞触发 5003/HOLDING，后台异常撤权，独立抢占场景急停早于插件回执，迟到输出失败 |
| E10 | UA/protection_failure_releases，hold_transitions_and_resume_conditions | 区分保护阶段及拒执、无确认 | 通过。未确认不可恢复，拒绝、超时或未确认均停控、DETACHED、CRITICAL |
| E11 | faults，L/action_paths | 1.7 s 延迟不得换 ID 重试 | 通过。约 1501 ms 返回 TIMEOUT_UNKNOWN，最终执行一次，SDK 注入未知结果仅调用一次 |
| E12 | e12 | 高低水位、abort 重建、陈旧帧拦截 | 通过。下行短压 282.19 ms 排空，长压 1006.14 ms abort，171.09 ms 恢复，32 个旧帧未使用，慢链路另拦 6 帧 |
| E13 | faults | 换控制连接隔离旧流 | 通过。拒绝旧回调 2 次，控制重连 514.67 ms |
| E14 | e14，UG/only_clean_sync_unlocks | Ground 强杀后撤权且快照前锁定 | 通过。两次换 boot，启动均被拦截，正常及丢 ACK 路径分别 1509.08、1508.45 ms 清理 |
| E15 | e15 | 只重置 A 水位 | 通过。A 同进程重连保留 3，重启归零，B 连续 16 次请求，重启期间 6 次，缺口 0 |
| E16 | e16 | 断网期间退出的服务不可恢复 | 通过。缓存清空，握手仅剩 telemetry.pose，服务表空，主任务保留 |
| E17 | e17，UD/topics_queue_window_and_retry | 最多重发一次，乱序、队满、广播四态 | 通过。正式 SDK 先 4 后 3 均交付，越窗拒绝、满队列水位不变，丢 ACK 同包共发两次，广播逐目标覆盖四态。专项 W=256、晚 ACK、重复入队去重，pending=0 |
| E18 | faults，G/conflict_ack_before_close，rest_and_ws | 错凭据、交替顶号、告警及解除 | 通过。无效凭据拒绝 3 次，冲突锁定，CRITICAL 可见，单机解除接口成功 |
| E19 | faults | 并发配对，迟到丢弃 | 通过。400 请求，360 匹配、40 迟到，错配和挂起均 0 |
| E20 | e20 | 可靠预算独立，背压限制 P3 | 通过。可靠 120 条转发 40、限速 80，优先 RPC P99 2.887 ms，心跳最大 1.464 ms。8 KiB 高水位触发，峰值 23766 B，急停 263.882 ms，无重连 |
| E21-A | e21 | 拒绝旧链路和旧启动身份 | 通过。link、boot 分别拦截，重连 epoch 保留 2 |
| E21-B | e21，UC/emergency_rechecks_before_dispatch | 同连接跨任务校验授权与范围 | 通过。旧任务、设备及空闲旧请求均拒绝，排队复核 2 次，6005 CONTEXT_EPOCH_MISMATCH |
| E22 | e22，X/hybrid_exchange | 结果重传去重与新任务隔离 | 通过。断网及丢 ACK 均 2 次投递写入 1 次，替换后 EXPIRED 写入 0 次，仅保留 B-R2。正式 SDK 验证 QUEUED、STORED 和旧结果隔离 |
| E23 | G/e23_activation_timeout，startup_gate_and_context，B/no_motion_before_all_ready | 部分激活超时统一停止，放行前零输出 | 通过。三机 Adapter 的 execute 和 send_stream 均未调用，定向计时判定 3000.81 ms，判定后撤权 1.09–1.18 ms，端侧回收 46.11–47.52 ms，地面 46.08 ms。清理隔离见 E24–25 |
| E24 | G/e24_to_e26_cancel_reconcile_replay，e24_late_success_and_e25_slow_process | STARTING 取消优先，迟到成功不得复活 | 通过。延迟 READY/ACTIVATED 后旧任务仍 STOPPED，补停并清理 |
| E25 | 同 E24，A/real_packages_and_three_branches | 逐机隔离，旧 stop 不撤新授权 | 通过。A 清理中 2003，B 可完成新任务。停服务及旧任务 NOT_FOUND 后当前授权保留 |
| E26 | G/e24_to_e26_cancel_reconcile_replay，UC/activation_revoke_replay，e15 | 128 条内防重放，明确容量和重启边界 | 通过。表内 5002，淘汰后和新调度器可重新接受同 ID。本地表不跨进程，旧连接和授权由会话层隔离 |
| E27 | A/start_cancel_and_emergency，stop_latency_and_emergency_receipts，G/e27_e28_emergency_during_stop | 慢启停不阻塞急停 | 通过。模拟 800 ms 慢停，急停小于 50 ms，心跳继续。排队及迟到启动均 5002，无授权复活 |
| E28 | A/stop_latency_and_emergency_receipts，G/emergency_measurements_and_unknown_not_retried，rest_emergency_isolation_and_resume | 拒执与反馈超时分离 | 通过。明确拒绝 2003，超时 TIMEOUT_UNKNOWN、DETACHED、无盲重试，记录判定、撤权与退出耗时 |
| E29 | G/e29_e30_detached_and_e32_plugin_event，UA/protection_failure_releases | 设备失联超过 1.5 s 停控 | 通过。1.50 s 仍 ACTIVE，1.51 s DETACHED，实链路 Agent 在线、遥测过期、CRITICAL，恢复请求 2004 |
| E30 | 同 E29，A/disconnect_and_takeover | 断联中接管不可自动恢复 | 通过。断联期间置位再清除 rc_override，重连保持 DETACHED，拒绝 resume |
| E31 | G/e31_restart_service_recovery | 同机多服务恢复 | 通过。重启后原两个服务 ID、两条实例及两个进程保留，旧主任务清理 |
| E32 | UA/managed_primitive_and_stream，UT/managed_motion，G/emergency_preempts_blocked_primitive | 旧 token 不得继续输出 | 通过。抢占后流、基础动作、子原语均拒绝，异步任务退出，阻塞线程晚返回也不能写入 |

## 节点 5 待验证

以下均未执行，不计入 41 项仿真记录。C1 图层展示和 C2 弹窗另随前端延期。

| 项目 | 待验证内容 | 结论 |
|---|---|---|
| S1 | 上线、未知健康值 | 未验证 |
| S2 | 解锁和起飞确认 | 未验证 |
| S3 | 非阻塞进出 Offboard | 未验证 |
| S4 | 抢占不退 Offboard | 未验证 |
| S5 | 各阶段 HOLD | 未验证 |
| S6 | 降落与二次解锁 | 未验证 |
| S7 | 人工接管 | 未验证 |
| S8 | 意外掉出 Offboard | 未验证 |
| S9 | 强杀 ROS Bridge | 未验证 |
| S10 | 强杀飞控驱动节点 | 未验证 |
