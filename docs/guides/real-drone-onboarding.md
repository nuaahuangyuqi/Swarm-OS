# 无人机小白真机接入与局域网 SSH 部署实操手册

第一次操作，先把真机断电，拔掉飞控 USB。用 PX4 软件在环仿真（SITL）走通链路，再由有经验的飞手带着做拆桨台架检查。**本仓库的假桥测试不能代替这两关。两版驱动均上报 `failsafe_known=false`，飞控保护状态未知。真机必须由飞手全程手持物理遥控器监护，能立即接管。**

## 1　先分清三台设备

```text
地面电脑  swarm_ground  ←── 局域网 WebSocket，TCP 8765 ──→  机载 Linux  swarm_agent
   │                                                            ↕ 本机 UDS 文件
   └── SSH 登录、rsync 部署 ──────────────────────────────→  ROS Bridge
                                                                ↕ /drone/* 话题与服务
                                                          drone_px4_node + MAVSDK
                                                                ↕ 串口或 SITL UDP
                                                          PX4 飞控或仿真器
```

SSH 用来登录和复制文件。任务运行时由 Agent 主动连接 Ground。能登录 SSH 只能证明网络的一部分正常。机载机开两个终端，同一普通用户，A 只加载系统 ROS，B 只激活 Conda。地面机开 C 运行 Ground、D 查询状态。下文均用 Bash。SITL 时可用一台 Linux 工作站代替机载机。

## 2　准备网络和机载系统

示例地面 IP 为 `192.168.1.10`，机载 IP 为 `192.168.1.21`，机载用户为 `pilot`。替换为现场值。两机连同一隔离局域网，地面优先有线接路由器。首次在机载机本地执行：

```bash
hostname -I
sudo apt update
sudo apt install openssh-server rsync python3-pip python3-rosdep
sudo systemctl enable --now ssh
sudo usermod -aG dialout "$USER"
ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub
```

退出后重新登录，用 `id -nG` 检查有 `dialout`。在地面机仓库根目录执行以下命令，首次登录先与上一步核对主机指纹。只向指定来源开放 SSH 和地面 TCP 8765，ROS 和 UDS 留在本机。

```bash
air=pilot@192.168.1.21
ssh "$air" 'mkdir -p ~/swarmos && id -nG'
rsync -av --exclude='__pycache__/' --exclude='*.key' --exclude='.env' \
  --exclude='build/' --exclude='install/' --exclude='devel/' --exclude='log/' \
  --exclude='ground.yaml' --exclude='agent.yaml' --exclude='*.pem' \
  --exclude='node_modules/' \
  environment.yml packages apps algo_packages configs ros_drivers "${air}:swarmos/"
ssh "$air" 'cd ~/swarmos && ls configs && ls algo_packages'
```

仅从已检查过、不含其他私密文件的源码树分发。更新单个算法包时，先停相关任务和服务，再在同一地面终端执行，例如：

```bash
rsync -av --exclude='__pycache__/' algo_packages/main_tasks/patrol_dual_area/ \
  "${air}:swarmos/algo_packages/main_tasks/patrol_dual_area/"
```

末尾的斜杠表示复制目录内容。以上命令保留目标旧文件。若版本删过文件，先比对清单，在干净目录重新部署，避免残留参与哈希。重启两端重新扫描，核对版本和摘要。不要把地面操作员口令或 TLS 私钥分发给机载机。

## 3　准备两套 Python 环境

### 地面机和机载机各做一次

使用匹配 CPU 架构的 Conda。机载机用 `ssh pilot@192.168.1.21` 登录，进入 `cd ~/swarmos`。地面机进入自己的仓库根目录。在**没有加载 ROS** 的终端执行：

```bash
conda env create -f environment.yml    # 已创建时跳过
conda activate swarmos
unset PYTHONPATH
python -m pip install --no-build-isolation --no-deps -e packages/swarm_common \
  -e packages/swarm_comm -e packages/swarm_sdk -e apps/swarm_agent -e apps/swarm_ground
python -c 'import swarm_agent, swarm_ground, swarm_sdk; print("OK")'
```

可编辑安装会直接读取源码，保留这些目录。不要在这个环境里安装 ROS 或 MAVSDK。

### 机载终端 A 只选一条 ROS 路线

先按系统版本安装对应的 ROS 基础环境并配置其软件源。Ubuntu 20.04 对应 ROS 1 Noetic，使用已有的受控镜像或可用归档源。Ubuntu 22.04 对应 [ROS 2 Humble](https://docs.ros.org/en/humble/Installation/Ubuntu-Install-Debs.html)。若上一步找不到 `python3-rosdep`，配置 ROS 源后补装。打开新终端，若自动进入 Conda，先 `conda deactivate` 直到 `which python3` 为 `/usr/bin/python3`。先检查驱动依赖：

```bash
cd ~/swarmos
python3 -m pip install --user mavsdk
python3 -c 'from mavsdk import System, telemetry; print(System)'
test -f /etc/ros/rosdep/sources.list.d/20-default.list || sudo rosdep init
rosdep update --include-eol-distros
```

仓库未锁定 MAVSDK 版本。若平台没有匹配的 Python 包或可执行的 mavsdk_server，先解决系统 Python、架构和版本兼容性，记录 `python3 -m pip show mavsdk`，不要用切换到 Conda 的方式绕过。ROS 2 另检查 `python3 -c 'import numpy; from mavsdk import mocap'`。

**路线 A1，Ubuntu 20.04，Noetic，Python 3.8**

```bash
source /opt/ros/noetic/setup.bash
cd ~/swarmos/ros_drivers/ros1_drone_ws
rosdep install --from-paths src --ignore-src -r -y
catkin_make
source devel/setup.bash
rospack find drone_bringup
rossrv show drone_interfaces/Takeoff
```

**路线 A2，Ubuntu 22.04，Humble，Python 3.10**

```bash
source /opt/ros/humble/setup.bash
sudo apt install python3-colcon-common-extensions python3-numpy
cd ~/swarmos/ros_drivers/ros2_drone_ws
rosdep install --from-paths src --ignore-src -r -y
colcon build
source install/setup.bash
ros2 pkg prefix drone_bringup
ros2 interface show drone_interfaces/srv/Takeoff
```

新开 ROS 终端时重做对应的两个 `source`，工作区路径要正确。检查 `echo "$ROS_VERSION"` 为 1 或 2。构建、依赖或接口检查有错误就先停在这里。

## 4　选对驱动配置

在 A 执行。每次重启机器后重新创建 `/run` 下的运行目录。Bridge 和 Agent 必须同用户，套接字权限为 0600。

```bash
cd ~/swarmos
sudo install -d -m 700 -o "$(id -un)" -g "$(id -gn)" /run/swarm
sock=/run/swarm/px4_bridge_dev-px4-01.sock
cfgdir="$PWD/ros_drivers/ros${ROS_VERSION}_drone_ws/src/drone_bringup/config"
cfg="$cfgdir/sitl.yaml"
grep -E 'connection_uri|simulation|mavsdk_server_port' "$cfg"
```

- **先仿真**。两套 `sitl.yaml` 都监听 `udpin://0.0.0.0:14540`。在另一终端启动已安装的 PX4 SITL，确保 MAVLink 数据送到驱动所在主机的 UDP 14540。支持新版 Gazebo 的 PX4 可在其独立的 PX4-Autopilot 仓库执行 `make px4_sitl gz_x500`，详见 [PX4 Gazebo 文档](https://docs.px4.io/main/en/sim_gazebo_gz/)。本仓库不包含 PX4 仿真器。不要同时连接真机或共用 MAVSDK 服务。
- **通过仿真后才换台架**。断电拆掉全部桨叶并固定机体，飞手确认安全后接 USB。用 `ls -l /dev/serial/by-id/` 和 `ls -l /dev/ttyACM*` 核对设备、权限。将 `cp -n "$cfgdir/hardware.yaml" "$HOME/px4-hardware.yaml"` 复制出的私有文件用编辑器打开，按实际端口和飞控串口设置核对 `connection_uri`。模板为 `serial:///dev/ttyACM0:921600`。关闭其他占用同一串口的程序。在 A 设置 `cfg="$HOME/px4-hardware.yaml"`。
- ROS 1 参数在 YAML 顶层，ROS 2 位于 `drone_px4_node.ros__parameters`。**ROS 2 硬件模板预设视觉定位**，含 `vision_enabled: true`、`arm_require_global_position: false` 和特定安装角。普通 GPS 台架应关闭未标定视觉输入，按定位方案核实全局定位要求，GPS 方案设为 `true`。不得为解锁而放宽定位检查。驱动接口见[同仓核验记录](../dev/drone-ws-audit.md)。

## 5　写两份私有配置

地面机在仓库根目录执行。两次生成的随机串分别用作操作员和设备凭据，勿截图或提交。第二架机另生成独立设备凭据。

```bash
umask 077
cp -n configs/ground.example.yaml configs/ground.yaml
python -c 'import secrets; print(secrets.token_urlsafe(32)); print(secrets.token_urlsafe(32))'
```

编辑 `configs/ground.yaml`，修改以下字段，保留模板其他项。替换整个 `devices` 映射，键是 Agent ID。引号内占位符都要换掉。

```yaml
listen_host: "192.168.1.10"
listen_port: 8765
operator_token: "第一串"
devices:
  agt-uav01: "第二串"
```

机载终端 B 执行 `cd ~/swarmos && umask 077 && cp -n configs/agent_px4.example.yaml configs/agent.yaml`。通过已核验的 SSH 会话用编辑器写入第二串。修改以下字段，保留包路径与其他参数。仅隔离 SITL 内网可用下面的明文地址。

```yaml
agent_id: "agt-uav01"
device_id: "dev-px4-01"
device_token: "第二串"
source_type: "sim"
device_type: "uav"
adapter_type: "px4_bridge"
ground_url: "ws://192.168.1.10:8765"
```

在已有的 `adapter_config` 内核对 `bridge_socket` 与 A 的 `$sock` 完全相同，`ros_distro` 按路线填 `noetic` 或 `humble`。开哪个 ROS 由 A 的环境决定。台架必须改为 `source_type: "real"` 并切换到对应硬件配置，修改标签不会自动改变驱动。逐机更换 ID、凭据和路径。

| Agent 参数 | 设置依据 |
|---|---|
| `max_speed_mps`、`max_vertical_speed_mps`、`max_yaw_rate_radps` | 水平合速度、垂速和偏航角速度。均不得高于驱动限制。ROS 1 硬件模板上限为 1 m/s 和 0.8 rad/s，应相应下调 Agent 模板值 |
| `stable_airborne_s`、`stable_max_vz_mps` | 默认连续 0.5 秒且垂速绝对值不超过 0.35 m/s 才可进入 Offboard |
| `position_jump_m` | 相邻有效局部位置的三维距离阈值，默认 5 m，按实测采样间隔和运动范围核定 |
| `common_height_calibrated` | 默认关闭。只有测定统一原点和起飞高差、填写顶层 `local_frame_offset` 后才设为 `true`。普通单点 GPS 保持关闭，`z_up_m` 应为 null |

**室外或共享网络必须用 WSS**。Ground 填 `ssl_certfile`、`ssl_keyfile` 的绝对路径，私钥只留在地面。Agent 的 `ground_url` 改用 `wss://证书覆盖的主机名:8765`，私有 CA 在 Agent 顶层填 `tls_ca_cert` 指向可信 CA 文件。证书需覆盖实际使用的域名或 IP。查询 API 同步改 HTTPS，私有 CA 用 `curl --cacert` 指定，禁止跳过校验。

## 6　按顺序启动并确认在线

1. A 核对 `echo "$cfg"` 后在仓库根目录运行 `bash ros_drivers/bridges/start.sh "$sock" "$cfg"`。脚本同时拉起驱动和 Bridge，其中一个退出时会结束另一个。新开同样加载 ROS 的观察终端，ROS 1 用 `rostopic echo -n 1 /drone/state`，ROS 2 用 `ros2 topic echo /drone/state --once`。确认 `connected`，核实模式和高度符合实际。
2. B 在机载根目录执行 `conda activate swarmos`、`unset PYTHONPATH`、`python -m swarm_agent --config configs/agent.yaml`。Ground 尚未启动时会重连。
3. C 在地面仓库根目录激活同名环境并清除 PYTHONPATH，执行 `python -m swarm_ground --config configs/ground.yaml`。
4. D 在隔离仿真网用 Bash 交互输入第一串，执行以下只读查询。检查两次结果。

```bash
printf 'Operator token: '; stty -echo; read -r token; stty echo; echo
base=http://192.168.1.10:8765/api
curl -fsS -H "Authorization: Bearer $token" "$base/state" | python3 -m json.tool
```

看 `agents.agt-uav01`。应同时满足 `agent_online=true`、`device_connected=true`、`telemetry_freshness="FRESH"`、`reconciling=false`。新状态到来时 `telemetry.sample_seq` 递增。检查 `telemetry.flight_health`、`control_state` 和 `recent_events`。未知健康项为 null，不能当作安全确认。部署后只读检查完成即可，未验证前不要运行自动解锁任务。

## 7　第一关：在独立 PX4 SITL 逐项留证

先按 [M5 §04](../specs/M5-acceptance.md) 走 ROS 1 基线。每项记录平台提交、驱动配置、PX4 版本、时间、命令 ID、受理结果、遥测、事件和恢复动作。使用已经授权的 SITL 测试任务，动作调用可参考 [SDK 使用实例](../../algo_packages/main_tasks/patrol_dual_area/agent/main.py)。双机示例需要两台参与者，不能直接当单机脚本。仓库没有一键跑完真实 S1–S10 的命令。未具备测试任务或故障注入条件的项目保留待验。

| 核销项 | 操作与通过条件 |
|---|---|
| S1 | 重复查询上节状态，核实三项在线指标、未知保护值及未标定高度 |
| S2 | 先 arm 等解锁确认，再 takeoff。核对 `in_air`、`flight_phase=airborne` 和相对高度误差 ≤0.1 m。ACCEPTED 只表示受理 |
| S3 | 稳定前送速度应拒绝。达标后连续送流，检查仅一次 offboard_start、心跳连续且最终为 OFFBOARD |
| S4 | 同一任务切换控制源，观察 `/drone/cmd_vel` 先为零，保持 OFFBOARD，未调用 offboard_stop |
| S5 | 分两轮在起飞上升期和 OFFBOARD 期请求急停悬停。1 秒内核对连接有效、HOLD、offboard=false。另测看门狗超时撤权，迟到回执不可恢复控制 |
| S6 | land 后核对 ground、已落地、高度归零、退出 Offboard。待上锁后再次 arm、takeoff |
| S7 | 仿真切 POSCTL，核实 rc_override、RC_OVERRIDE 严重事件、DETACHED，旧任务不能恢复 |
| S8 | 在 OFFBOARD 时从仿真侧意外切入 HOLD 等非人工模式。应报 CONTROL_LOST，rc_override=false，DETACHED 且不自动重进。与本端主动 hold 分开验证 |
| S9 | 仅在隔离仿真中强杀 Bridge，检查立即 BRIDGE_DISCONNECTED、停控。重启 A，确认 session_id 变化、旧任务未恢复 |
| S10 | 保持 Bridge 存活，停止驱动，超过 1.5 秒应报 ROS_STATE_STALE。另断开模拟飞控，核实 PX4_DISCONNECTED。两种情况均停止旧流 |

S5 的设备级急停仅在核对目标为独立仿真机后执行。该操作会撤销任务授权。用 D 的变量发送一次，再查状态。反馈超时先核对遥测，禁止盲重试。

```bash
curl -fsS -H "Authorization: Bearer $token" -H 'Content-Type: application/json' \
  -d '{"scope":"DEVICE","action":"hold"}' "$base/agents/agt-uav01/emergency"
```

S9/S10 要分开观察进程时，先正常停止 A 的组合脚本。在两个加载相同 ROS 环境和变量的终端从仓库根目录分别启动驱动、Bridge。按实际版本二选一启动驱动：

```bash
roslaunch drone_bringup drone_px4.launch config:="$cfg"      # ROS 1
ros2 launch drone_bringup drone_px4.launch.py config:="$cfg" # ROS 2
```

另一终端运行 `python3 -m "ros_drivers.bridges.ros${ROS_VERSION}_bridge" "$sock"`。用 `ps -ef | grep '[r]os_drivers.bridges'` 核对本用户、仿真路径及进程号，只对已核实的仿真 Bridge PID 使用 `kill -KILL 数字进程号`。S10 可在驱动终端按 Ctrl+C，保留独立 ROS 1 master（需要时在启动驱动前另开 `roscore`）。每轮先恢复环境、核对实际模式，再重新授权。不要在真机上做强杀试验。

## 8　第二关：真机拆桨台架

- [ ] 飞手确认断电、全部桨叶拆除、机体固定、周围人员退出危险范围，独立核对电机编号和转向。参照 [PX4 电机检查](https://docs.px4.io/v1.12/en/config/motors) 及所用固件对应手册。
- [ ] 核对物理遥控器、模式开关、失联保护和一键接管。飞手全程持遥控器，实测接管优先级高于程序，程序不能抢回。参照 [PX4 Offboard 保护说明](https://docs.px4.io/main/en/flight_modes/offboard.html)。
- [ ] 核对机体前、左、上与场地东、北、上，正东偏航为零、逆时针为正。检查相对高度、电池显示与独立仪表一致。
- [ ] 在飞手控制的台架流程中核对急停悬停、降落的服务响应和模式反馈。台架不能证明空中物理效果，禁止为制造离地条件而绕过保护。
- [ ] 逐机核对 real、设备 ID、串口、证书、包版本、清单哈希与组件哈希。保存两关证据，任一异常未解释则暂停后续实飞。

## 9　排障速查

| 现象 | 优先检查 |
|---|---|
| SSH 超时 | 核对 IP、路由器客户端隔离、`systemctl status ssh` 和防火墙来源限制 |
| 串口拒绝访问或连接不上 | 重新登录检查 dialout、设备重枚举、波特率和串口占用。SITL 检查 UDP 14540 以及有无第二个 MAVSDK 实例 |
| UDS 不存在、权限拒绝、地址占用 | 对照 `ls -la /run/swarm`、同用户、路径、ROS 日志和现有进程。重启会清理无监听的遗留 socket。不要手删活跃 socket 或锁文件 |
| Agent 不在线或 API 认证失败 | 检查监听 IP、端口、CA、证书名称。devices 按 agent_id 匹配设备串，Bearer 使用操作员串 |
| 4003 | 查询 `GET /api/packages`，比对两端版本、manifest_hash 和组件摘要。检查旧文件，重新同步后重启扫描 |
| 在线但 STALE | 查源序号、`/drone/state`、UDS 和飞控连接。重复快照不会续期。看 BRIDGE_DISCONNECTED、ROS_STATE_STALE 或 PX4_DISCONNECTED 区分故障段 |
| 无法解锁、不能进入 Offboard | 检查 health_known、armable、实际模式、里程计、垂速稳定窗口和各速度上限。未知保护不能据此推断正常 |
| CONTROL_LOST、RC_OVERRIDE、FAILSAFE、POSITION_FAULT | 由飞手接管，保存模式时间线、定位与飞控日志。旧任务不得恢复。接管、失控或定位异常锁存后，须落地排障并由飞手确认后重启 Agent，再做预检 |
| HOLD_TIMEOUT 或结果未知 | 直接核对飞控，服务可能已执行。UDS 断连无法撤回已交给 ROS 的动作。不要换 ID 重发 |
