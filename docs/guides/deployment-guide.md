# SwarmOS 部署操作手册（新手版）

这份手册教你把整套系统从零跑起来。每一步都写了「做什么、为什么、应该看到什么、出错怎么办」。**按顺序做，不要跳步。**

> 验证状态：场景 A（本机仿真）的命令、端口和界面流程已在本仓库实际跑通。场景 B（局域网多机）的配置字段来自代码与示例配置，原理已核对，但尚未在你的真实网络里逐条演练，首次做请带着第 9 节排障表。场景 C（真机）只给总览，细节以 [real-drone-onboarding.md](real-drone-onboarding.md) 为准。

---

## 0　先搞懂：这套系统由什么组成

```text
┌─────────────── 地面电脑（你的 Mac / Linux）──────────────┐
│  ① Ground 地面站   监听 TCP 8765（API + 实时推送 + 设备接入）│
│  ② Web UI 前端     监听 TCP 5173（你在浏览器里看到的界面）  │
│  ③ 浏览器          打开 http://127.0.0.1:5173              │
└───────────────▲─────────────────────────────────────────┘
                │ 局域网 WebSocket（Agent 主动连过来）
┌───────────────┴──── 机载电脑 / 另一台仿真机（Linux）──────┐
│  ④ Agent 设备代理   一台飞机一个，连接 Ground              │
│  ⑤ ROS Bridge + 飞控驱动（仅真机/SITL 才需要）             │
└──────────────────────────────────────────────────────────┘
```

| 名词 | 一句话解释 |
|---|---|
| **Ground（地面站）** | 大脑。负责预检、调度任务、接收各飞机遥测，并给前端提供数据。 |
| **Agent（设备代理）** | 每架飞机（或每个仿真机）一个进程，**主动连接** Ground。 |
| **Web UI（前端）** | 浏览器里的操作界面，只和 Ground 说话，不直接连飞机。 |
| **Token（凭据）** | 两类：**操作员 Token**（浏览器登录 Ground 用）和**设备 Token**（每个 Agent 一个，Ground 用它认人）。 |
| **仿真（sim）** | 不接真飞机，用软件模拟飞行，**零风险**，学习和调试用。 |
| **真机（real）** | 接真实飞控。**必须按安全流程，飞手持遥控器全程监护。** |

### 你要选哪个场景？

| 场景 | 适合谁 | 需要什么 | 耗时 |
|---|---|---|---|
| **A　单机仿真体验** | 第一次用，想先看到界面和任务跑起来 | 一台电脑 | 约 20 分钟 |
| **B　局域网多机部署** | 想让 Agent 跑在另一台电脑/机载电脑上 | 一台地面机 + 一台 Linux（可先用仿真） | 约 1 小时 |
| **C　真机接入** | 已完成 A、B，准备接飞控 | 飞控、拆桨台架、飞手 | 另见真机手册 |

**强烈建议：A → B → C 依次做。** A 没通就不要做 B。

---

## 1　准备工作（所有场景都要做）

### 1.1　你需要安装的软件

| 软件 | 用在哪 | 版本要求 | 怎么检查 |
|---|---|---|---|
| **Conda**（推荐 Miniforge） | 管理 Python 环境 | 任意较新版本 | `conda --version` |
| **Node.js + npm** | 构建/运行前端 | Node 20 LTS 或更新 | `node -v` 和 `npm -v` |
| **Git** | 获取代码 | 任意 | `git --version` |
| **浏览器** | 看界面 | Chrome / Edge / Safari 较新版本 | — |

> Python 不用单独装：Conda 环境里会自带 Python 3.12。

**没装 Conda？**（macOS 用 Homebrew）
```bash
brew install --cask miniforge
conda init zsh        # 如果你用 bash 就改成 conda init bash
```
装完**关闭并重新打开终端**，再执行 `conda --version` 确认。

**没装 Node？**
```bash
brew install node     # macOS
# Ubuntu: 参考 https://nodejs.org 或使用 nvm 安装 20 LTS
```

### 1.2　获取代码

```bash
cd ~/Documents            # 换成你想放代码的目录
git clone <你的仓库地址> 无人集群操作系统
cd 无人集群操作系统
```
如果代码已经在本机，直接 `cd` 到仓库根目录即可。**以后所有命令默认都在仓库根目录执行**（下文用「仓库根目录」指代）。

> 小提示：目录名含中文也能用。如果终端里补全不方便，可以把整个文件夹拖进终端窗口自动填路径。

### 1.3　创建 Python 环境并安装本地包

```bash
conda env create -f environment.yml     # 首次创建，约 2–5 分钟
conda activate swarmos
unset PYTHONPATH                        # 清掉可能干扰的环境变量
pip install --no-build-isolation --no-deps \
  -e packages/swarm_common -e packages/swarm_comm -e packages/swarm_sdk \
  -e apps/swarm_ground -e apps/swarm_agent
```

**验证：**
```bash
python -c "import swarm_ground, swarm_agent, swarm_sdk; print('OK')"
```
应该输出 `OK`。

⚠️ 说明：
- `-e`（可编辑安装）会直接引用源码目录，**安装后不能删除或移动仓库文件夹**。
- 若提示 `environment 'swarmos' already exists`，说明环境已经有了，跳过 `conda env create` 即可。
- **以后每次开新终端，都要先 `conda activate swarmos`**（终端提示符左边出现 `(swarmos)` 才对）。

### 1.4　安装前端依赖

```bash
npm --prefix apps/web_ui install        # 首次约 1–3 分钟
```
看到 `added xx packages` 即成功。仅第一次需要。

---

## 2　场景 A：单机仿真体验（最快上手）

目标：一台电脑上跑起 Ground + 2 架仿真飞机 + 前端，并亲手跑完一次「双机区域巡检」。

### 2.1　启动（两个终端）

**终端 ①：后端（Ground + 两个仿真 Agent，合在一个进程里）**
```bash
cd 仓库根目录
conda activate swarmos
python apps/web_ui/run_sim_backend.py
```
这个脚本使用示例配置，监听 `127.0.0.1:8765`，并自动拉起 `agt-sim01`、`agt-sim02`。它不打印很多日志，**终端卡住不动是正常的**（表示在运行）。

**终端 ②：前端**
```bash
cd 仓库根目录/apps/web_ui
npm run dev
```
看到类似下面的内容即成功：
```text
VITE v6.x  ready in xxx ms
➜  Local:   http://127.0.0.1:5173/
```

### 2.2　打开界面

浏览器访问：**http://127.0.0.1:5173**

你应该看到：
- 左上角状态为「**实时在线**」（绿色），顶栏显示 `2 / 2 在线`。
- 底部机队栏有 `agt-sim01`、`agt-sim02` 两个按钮。
- 地图上有两架飞机图标。

> 默认 3D 地图。如果你的电脑/浏览器不支持 WebGL，会弹出「3D 不可用，已切换至离线 2D ENU」，这是正常的自动降级，功能照常可用。

### 2.3　跑通第一个任务：双机区域巡检（C1）

1. 点左侧栏 **任务**（或按键盘 `1`），打开「任务中心」。
2. 算法包默认是 **C1 双机区域巡检**（`pkg.patrol.dual_area`）。
3. 在「参与设备」里**勾选** `agt-sim01` 和 `agt-sim02`（C1 必须正好选两台）。
4. 在「空间输入」点 **24×12 m 示例区**（地图上会出现一块蓝色矩形）。
5. 看下方「实时预检」：第一次会显示 **`3002 需先启动服务或激活原语`** —— 这是**正常引导**，不是错误。意思是：巡检需要「航点原语」和「目标检测服务」，它们已预装但还没启用。
6. 点 **确认一键补齐能力并复检**，系统会自动启用原语、启动检测服务，并重新预检。
7. 预检变成 **✓ 全部通过** 后，点 **启动任务**。
8. 任务看板会显示进度；飞机在地图上沿航线巡检，结束后显示 `business_success true` 和检测次数。

想停止：任务看板里点 **停止任务**。

### 2.4　顺手体验其他功能

| 想看什么 | 怎么操作 |
|---|---|
| 单机详情、飞控健康 10 项 | 点机队栏里的飞机，右侧出现检视器 |
| 事件日志 | 左侧栏 **日志**（键 `3`） |
| 算法包与哈希核对 | 左侧栏 **包库**（键 `2`） |
| 组网拓扑（可拖动节点） | 左侧栏 **组网**（键 `4`） |
| 部署页（命令生成） | 左侧栏 **部署**（键 `5`），见第 6 节 |
| AI 对话调度 | 底部输入框，或 `⌘K` / `Ctrl+K`，输入「双机巡检 24×12 高度 3 间距 5」 |
| 明暗主题 | 顶栏 ☼ / ☾ |

> AI 只会生成「草案」并做真实预检，**不会自动起飞**；启动一定要你亲手点确认。

### 2.5　退出

两个终端分别按 `Ctrl+C`。

### 2.6　场景 A 常见问题

| 现象 | 原因与解决 |
|---|---|
| 终端 ① 报 `Address already in use` / 8765 被占 | 上次没退干净。执行 `lsof -i :8765` 找到进程号，`kill <PID>`。 |
| 终端 ② 报 5173 端口被占 | 本项目 `strictPort`，不会自动换端口。同上用 `lsof -i :5173` 结束旧进程。 |
| 浏览器左上角是「连接中 / 断线重连」 | 后端没启动或已退出，回终端 ① 看是否还在运行。 |
| 「鉴权失败」 | Token 不对。示例配置的操作员 Token 是 `replace-with-operator-token`。点顶栏连接状态可重新填写。 |
| `ModuleNotFoundError: swarm_agent` | 没激活环境，或第 1.3 步没装成功。`conda activate swarmos` 后重做 1.3。 |
| `command not found: conda` | 装完 Conda 后没重开终端，或没执行 `conda init`。 |
| 一个 Agent 都没上线 | 后端启动要几秒，等 5 秒刷新页面；还不行就重启终端 ①。 |

### 2.7　（可选）不用前端，纯命令行也能跑

需要三个终端分别运行（详见仓库根目录 [README.md](../../README.md)）：
```bash
python -m swarm_ground --config configs/ground.example.yaml
python -m swarm_agent  --config configs/agent.example.yaml
python -m swarm_agent  --config configs/agent02.example.yaml
```
然后可用 `curl` 访问 `http://127.0.0.1:8765/api/...`。这种方式适合调试，初学者用前端更直观。

---

## 3　进入场景 B 之前：规划你的网络

局域网部署最容易出错的就是「地址和密码对不上」。**先把下面这张表填好，再动手。**

| 项目 | 示例值 | 你的实际值 |
|---|---|---|
| 地面电脑 IP | `192.168.1.10` | |
| 机载/仿真机 1 IP | `192.168.1.21` | |
| 机载/仿真机 1 登录用户名 | `pilot` | |
| Ground 端口 | `8765` | （保持默认） |
| 前端端口 | `5173` | （保持默认） |
| 飞机 1 的 `agent_id` | `agt-uav01` | |
| 飞机 1 的设备 Token | （随机生成） | |
| 操作员 Token | （随机生成） | |

### 3.1　查本机 IP
- macOS：`ipconfig getifaddr en0`（Wi-Fi）；有线网口可能是 `en1` 等。
- Linux：`hostname -I`。

**强烈建议：** 路由器给两台机器**固定 IP**（DHCP 静态绑定），否则重启后 IP 变了，所有配置都要改。地面机尽量接网线，且两机在**同一个网段**（如都是 `192.168.1.x`）。路由器若开了「AP/客户端隔离」，机器之间互相不通，需要关闭。

### 3.2　连通性自测
先把 `192.168.1.21` / `192.168.1.10` 换成第 3.1 步查到的真实 IP。在地面机上：
```bash
ping -c 3 192.168.1.21
nc -vz 192.168.1.21 22          # 确认机载机 22 端口（SSH）可连
```
在机载机上：
```bash
ping -c 3 192.168.1.10
```
两边都通才能继续。不通就先解决网络（查线、同网段、关闭路由器 AP/客户端隔离、防火墙）。

> **没有可用路由器时：用网线直连**
> 两台机器用一根网线直接相连，各自手动配置同网段静态 IP（子网掩码均为 `255.255.255.0`）：
> - Mac：系统设置 → 网络 → 有线网口 → 手动，IP 填 `192.168.50.10`
> - 机载电脑（Ubuntu）：设置 → 网络 → 有线 → IPv4 → 手动，IP 填 `192.168.50.21`
>
> 后续所有配置中的地面 IP / 机载 IP 同步改为 `192.168.50.10` 与 `192.168.50.21`。

### 3.3　生成随机 Token（每个都不一样！）
```bash
python3 -c 'import secrets; print(secrets.token_urlsafe(32))'
```
**运行几次，得到几个不同的串**：1 个操作员 Token + 每架飞机各 1 个设备 Token。抄到你自己的记事本里（不要截图、不要提交到 Git）。

---

## 4　场景 B：局域网多机部署

分工：**地面电脑**跑 Ground 和前端；**另一台 Linux 机器**（可以是机载电脑，也可以先用普通 Linux 电脑/虚拟机练手）跑 Agent。

### 4.1　地面电脑：写 Ground 的私有配置

```bash
cd 仓库根目录
umask 077                                       # 让新建文件只有你自己可读
cp configs/ground.example.yaml configs/ground.yaml
```
用你喜欢的编辑器（VS Code / nano / vim）打开 `configs/ground.yaml`，修改成：

```yaml
listen_host: "192.168.1.10"            # 地面机的局域网 IP（不要再用 127.0.0.1）
listen_port: 8765
operator_token: "把你生成的操作员 Token 粘贴在这里"
allowed_origins:                       # 允许哪些「网页地址」访问 Ground
  - "http://localhost:5173"
  - "http://127.0.0.1:5173"
  - "http://192.168.1.10:5173"         # 仅当你要用别的电脑访问前端时才需要
ssl_certfile: null                     # 隔离内网可先用明文；室外/共享网络见 4.7
ssl_keyfile: null
ground_packages_dir: "./algo_packages"
devices:                               # 左边是 agent_id，右边是该飞机的设备 Token
  agt-uav01: "飞机 1 的设备 Token"
  # agt-uav02: "飞机 2 的设备 Token"
comm_config:                           # 保持示例里的数值不变
  heartbeat_s: 0.5
  rpc_timeout_ms: 1500
  write_high: 16384
  write_low: 4096
  sndbuf: 16384
  stream_sndbuf: 8192
  freshness_ms: 800
  margin_ms: 2
  local_limit_ms: 100
```

要点：
- `configs/ground.yaml` 已被 `.gitignore` 忽略，不会误提交。但**不要把它发给别人**。
- `devices` 里每一行对应一架飞机；Agent 连接时 `agent_id` 和 Token **必须与这里完全一致**。
- 想让前端从别的电脑打开，才需要把那台前端的网址加进 `allowed_origins`（协议、IP、端口一个字符都不能差）。

### 4.2　地面电脑：放行防火墙并启动 Ground

- **macOS**：首次启动会弹窗询问「是否允许接受传入网络连接」，点**允许**。
- **Linux（ufw）**：只放行内网：
  ```bash
  sudo ufw allow from 192.168.1.0/24 to any port 8765 proto tcp
  ```

启动：
```bash
conda activate swarmos
python -m swarm_ground --config configs/ground.yaml
```
不报错、终端停住即在运行。**保持这个终端不要关。**

另开终端自检（把 Token 换成你的操作员 Token）：
```bash
curl -s -H "Authorization: Bearer 你的操作员Token" http://192.168.1.10:8765/api/state | python3 -m json.tool
```
应看到 JSON（此时 `agents` 里的飞机显示离线是正常的，Agent 还没连）。若返回 `UNAUTHORIZED`，说明 Token 写错了。

### 4.3　把代码送到另一台机器（Linux）

**① 在机载机上做一次性准备**（登录它的本地终端或用显示器键盘）：
```bash
whoami                                            # 记下你的实际用户名（不一定是 pilot）
hostname -I                                       # 确认它的实际 IP
sudo apt update
sudo apt install -y openssh-server rsync python3-pip
sudo systemctl enable --now ssh
sudo ufw allow 22/tcp                             # 若开启了 ufw 防火墙
```

**② 回到地面电脑，测试 SSH 登录**（把 `pilot` 和 `192.168.1.21` 换成第 ① 步查到的实际值）：
```bash
ssh pilot@192.168.1.21
```
第一次会问是否信任主机指纹，输入 `yes`；输入机载机用户密码；看到机载机的命令提示符即成功。输入 `exit` 退出。

> 推荐配置免密登录（更安全、更省事）：
> ```bash
> ssh-keygen -t ed25519            # 一路回车即可，已有就跳过
> ssh-copy-id pilot@192.168.1.21
> ```

**③ 用 rsync 同步代码**（地面电脑，仓库根目录；同时兼容 macOS `zsh` 与 Linux `bash`）：
```bash
# 把 pilot 和 192.168.1.21 换成第 ① 步查到的实际用户名和 IP
air=pilot@192.168.1.21
ssh "$air" 'mkdir -p ~/swarmos'
rsync -av --exclude='__pycache__/' --exclude='*.key' --exclude='.env' \
  --exclude='build/' --exclude='install/' --exclude='devel/' --exclude='log/' \
  --exclude='ground.yaml' --exclude='agent.yaml' --exclude='*.pem' \
  --exclude='apps/web_ui/' --exclude='node_modules/' \
  environment.yml packages apps algo_packages configs ros_drivers "${air}:swarmos/"
```
这条命令会**跳过**所有私密配置（`ground.yaml`、`agent.yaml`、证书私钥）以及机载端不需要的前端目录 `apps/web_ui/`。注意 `"${air}:swarmos/"` 必须带花括号，否则 macOS 默认 `zsh` 会报 `bad substitution`。

> 💡 前端界面「**部署**」页可以按你填的 IP/用户名自动生成这些命令并一键复制，见第 6 节。

**备选方案：用 U 盘拷贝代码（SSH 暂不通时）**

1. **在地面机（Mac/Linux）仓库根目录打包**（排除私密文件与前端目录）：
   ```bash
   COPYFILE_DISABLE=1 tar -czf swarmos.tar.gz \
     --exclude='__pycache__' --exclude='*.key' --exclude='*.pem' --exclude='.env' \
     --exclude='ground.yaml' --exclude='agent.yaml' \
     --exclude='build' --exclude='install' --exclude='devel' --exclude='log' \
     --exclude='apps/web_ui' --exclude='node_modules' \
     environment.yml packages apps algo_packages configs ros_drivers
   ls -lh swarmos.tar.gz
   ```
2. 把 `swarmos.tar.gz` 拷入 **FAT32** 格式的 U 盘（Ubuntu 插上即可识别；exFAT 需先装 `exfat-fuse`）。
3. **插到机载电脑上解压**：
   ```bash
   ls /media/$USER/                              # 查看 U 盘挂载目录名
   mkdir -p ~/swarmos
   tar -xzf "/media/$USER/<U盘名>/swarmos.tar.gz" -C ~/swarmos
   ls ~/swarmos                                  # 应看到 packages apps algo_packages configs ros_drivers environment.yml
   ```
4. 解压后继续第 4.4 节。注意：U 盘只解决“拷代码”；`conda env create` 仍需机载电脑能联网下载依赖，且运行 Agent 时机载电脑仍必须能通过局域网连到地面站 `8765` 端口。

### 4.4　机载机：安装环境

SSH 登录机载机后执行（和第 1.3 节相同）：
```bash
ssh pilot@192.168.1.21
cd ~/swarmos
# 如果机载机还没有 conda，请先安装 Miniforge（需匹配 CPU 架构：x86_64 或 aarch64）
conda env create -f environment.yml
conda activate swarmos
unset PYTHONPATH
pip install --no-build-isolation --no-deps \
  -e packages/swarm_common -e packages/swarm_comm -e packages/swarm_sdk -e apps/swarm_agent
python -c "import swarm_agent, swarm_sdk; print('OK')"
```
机载机**不需要**安装前端和 Ground（`apps/swarm_ground` 可不装）。

> 没有 conda 的最小安装：Linux 下可下载 Miniforge 安装脚本（`Miniforge3-Linux-x86_64.sh` 或 `-aarch64.sh`），`bash` 运行后重开终端。

### 4.5　机载机：写 Agent 配置并启动

**仿真机（先用这个练手）：**
```bash
cd ~/swarmos
umask 077
cp configs/agent.example.yaml configs/agent.yaml
nano configs/agent.yaml
```
改成（只列要改的）：
```yaml
agent_id: "agt-uav01"                  # 必须和 Ground 的 devices 键一致
device_id: "dev-uav01"
device_token: "飞机 1 的设备 Token"      # 必须和 Ground 的 devices 值一致
source_type: "sim"
adapter_type: "sim"
ground_url: "ws://192.168.1.10:8765"   # 地面机 IP；用了 WSS 则写 wss://
```
启动：
```bash
conda activate swarmos
python -m swarm_agent --config configs/agent.yaml
```
**真机**请改用 `configs/agent_px4.example.yaml` 作模板，并先完成 ROS Bridge 等准备，详见 [real-drone-onboarding.md](real-drone-onboarding.md) 第 4–6 节。

**自动连接与重连**

- 给地面机预留固定地址。每台 Agent 都主动连接同一个 `ground_url`，使用独立的 `agent_id`、`device_id` 和设备 Token。把 ID 和 Token 保存到地面机 `configs/ground.yaml` 的 `devices`，仅在网页登记的设备会在 Ground 重启后丢失。
- 局域网直连时，先从机载电脑运行 `curl -i http://192.168.1.10:8765/api/state`。未带凭据收到 401/403 表示已到达认证接口。若超时，检查路由、无线客户端隔离和防火墙。共享网络或室外按 4.7 节使用 HTTPS/WSS。通过 SSH 反向隧道时可以保留回环地址，但必须维持隧道。
- Agent 运行期间遇到网络中断，默认等待 0.5、1、2 秒，此后每 4 秒重试，连接建立后重置。若 Ground 明确拒绝握手，核对设备登记和 Token 后重新启动 Agent。证书验证失败时修复证书或主机名。恢复连接不会自动取得飞行控制权。
- 如需登录 Linux 后自动启动，在机载电脑创建 `~/.config/systemd/user/swarmos-agent.service`。将下面的仓库和 Python 路径替换为本机实际路径。PX4 还需按启动顺序准备好 ROS 驱动、Bridge 和套接字。切换前先落地、上锁、释放任务并停止旧 Agent，避免重复连接。

```ini
[Unit]
Description=SwarmOS Agent

[Service]
WorkingDirectory=%h/swarmos
ExecStart=%h/miniforge3/envs/swarmos/bin/python -m swarm_agent --config configs/agent.yaml
Restart=on-failure
RestartSec=5

[Install]
WantedBy=default.target
```

执行 `systemctl --user daemon-reload` 和 `systemctl --user enable --now swarmos-agent`，用 `journalctl --user -u swarmos-agent -n 30` 查看日志。若需要无人登录时也启动，由管理员按需执行 `loginctl enable-linger 用户名`。仅启用 Agent 服务不会启动 ROS、仿真器或 SSH 隧道。

**让 Agent 在 SSH 断开后继续运行（推荐用 tmux）：**
```bash
sudo apt install -y tmux
tmux new -s agent                       # 进入 tmux 会话
conda activate swarmos && python -m swarm_agent --config configs/agent.yaml
# 按 Ctrl+B 然后按 D 脱离会话（程序继续运行）；重新进入：tmux attach -t agent
```

### 4.6　启动前端并核对

**地面机上直接用（最简单、最推荐）：**
```bash
cd 仓库根目录/apps/web_ui
npm run dev
```
浏览器打开 `http://127.0.0.1:5173`，点顶栏左上的连接状态，填写：
- 服务地址：`http://192.168.1.10:8765`
- 操作员 Token：你在 `ground.yaml` 里设置的值

点「保存并重连」。应看到 `实时在线`，且 `agt-uav01` 在线、遥测新鲜度 `FRESH`。（凭据会保存在本浏览器里，在公用电脑上不要保存。）

**核对清单：**
- [ ] 顶栏显示「实时在线」
- [ ] 机队栏有 `agt-uav01`，状态为「待命」
- [ ] 「组网」页该设备显示在线、遥测 `FRESH`
- [ ] 「包库」页该设备没有红色 `4003 摘要漂移`

**从别的电脑访问前端（可选）：** 默认前端只监听本机。要让局域网内其他电脑打开，需要：
1. 把 `http://192.168.1.10:5173` 加进 `ground.yaml` 的 `allowed_origins` 并重启 Ground；
2. 用对外监听方式启动前端：
   ```bash
   cd apps/web_ui
   npm run dev -- --host 0.0.0.0
   ```
3. 其他电脑浏览器打开 `http://192.168.1.10:5173`；服务地址填 `http://192.168.1.10:8765`。
> 注意：非 HTTPS 的局域网网页里，浏览器会禁用「复制到剪贴板」，此时界面会提示你手动选择复制，属于浏览器限制，不是故障。

**想要更稳的前端（不开发模式）：**
```bash
cd apps/web_ui
npm run build
npx vite preview --host 0.0.0.0 --port 5173 --strictPort
```
（`vite preview` 适合实验室内网演示，不是对公网开放的正式 Web 服务器。）

### 4.7　室外 / 共享网络：必须启用 WSS（加密）

内网明文 `ws://` 只允许在**完全隔离的仿真内网**使用。室外或任何共享网络，必须加密。

**① 在地面机生成带 IP 的自签名证书：**
```bash
IP=192.168.1.10
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -keyout ground.key -out ground.crt \
  -subj "/CN=$IP" -addext "subjectAltName=IP:$IP"
chmod 600 ground.key
```
**私钥 `ground.key` 只留在地面机，绝不发给机载机。**

**② 把「证书」（只有 `.crt`）发给机载机：**
```bash
scp ground.crt pilot@192.168.1.21:~/swarmos/ground.crt
```

**③ 修改配置：**
- 地面 `configs/ground.yaml`：
  ```yaml
  ssl_certfile: "/绝对路径/ground.crt"
  ssl_keyfile:  "/绝对路径/ground.key"
  ```
- 机载 `configs/agent.yaml`：
  ```yaml
  ground_url: "wss://192.168.1.10:8765"
  tls_ca_cert: "/home/pilot/swarmos/ground.crt"
  ```
- 浏览器连接设置的服务地址改为 `https://192.168.1.10:8765`。第一次先在浏览器新开标签页访问 `https://192.168.1.10:8765/api/state`，在警告页选择「继续访问/信任」，之后前端才能连上（自签证书需要你手动信任一次）。

> 证书里的 IP 必须与你实际使用的地址一致；IP 变了要重新生成。自签证书只适合你自己的小系统。

### 4.8　推荐的启动 / 停止顺序

| 步骤 | 启动顺序 | 停止顺序（相反） |
|---|---|---|
| 1 | 地面机：Ground | 先在 UI 确认任务已结束、服务已停止 |
| 2 | 机载机：Agent（Ground 没起也行，Agent 会自动重连） | 机载机：Agent `Ctrl+C` |
| 3 | 地面机：前端 `npm run dev` | 地面机：前端 `Ctrl+C` |
| 4 | 浏览器核对「实时在线」 | 最后停 Ground `Ctrl+C` |

> Ground 重启后，通过前端「接入新设备」临时登记的设备**会丢失**。需要长期保留的设备，请写进 `ground.yaml` 的 `devices`。

---

## 5　场景 C：真机接入（只给路线图）

真机**不是**把场景 B 的 `adapter_type` 改成 `real` 就完事。请严格按 [real-drone-onboarding.md](real-drone-onboarding.md) 的顺序：

1. 先完成场景 A、B，确认仿真全程正常。
2. **PX4 SITL（软件仿真飞控）** 走通，逐项留证（手册第 7 节）。
3. 断电、**拆掉全部桨叶**、固定机体，做台架检查（手册第 8 节）。
4. 飞手手持物理遥控器全程监护，能随时接管。
5. 配 ROS Bridge（ROS 1 Noetic 对应 Ubuntu 20.04；ROS 2 Humble 对应 Ubuntu 22.04）。
6. 使用 `agent_px4.example.yaml`，室外必须 WSS。

🔴 **安全红线（务必牢记）**
- 当前驱动上报的飞控保护状态是「**未知**」，UI 里相关项显示「? 未知」，**不能当作安全确认**。
- AI 调度、前端按钮都不能替代飞手和物理遥控器。
- 急停结果显示 `TIMEOUT_UNKNOWN`（结果未知）时，**先核对遥测，禁止换 ID 盲目重发**。
- 未经台架验证，不要执行任何会解锁/起飞的任务。

---

## 6　使用前端「部署」页（命令生成器）

左侧栏第 5 项「**部署**」是**命令生成与预览**工具：它根据你填的信息，生成与手册一致的 `ping`、`ssh`、`rsync`、`agent.yaml`、ROS Bridge、Agent 启动命令。

> ⚠️ 它**不会**自己连接机载电脑或推送文件，页面上有明确提示：「命令生成与预览模式，真实服务端 SSH 通道待后续批次接入」。这样做是为了安全：不让网页拿着你的 SSH 密码去操作机器。命令需要你**复制到自己的终端**执行。

操作步骤：
1. 在「01 机载电脑」选择一个已登记设备（或「自定义机载电脑」），填主机 IP、SSH 端口、用户名、目录。
2. 在「02 部署内容」选 **完整部署**（首次）、**单包**（只更新某个算法包）或 **仅配置**。
3. 在「03 Agent 与驱动」核对来源（sim/real）、适配器（sim / ROS Noetic / ROS Humble）、Agent ID、硬件 ID、Ground WebSocket 地址。
4. 右侧「命令预览」按步骤分段显示。点每段的「复制」，**按段、分终端**执行；每段做完核对再做下一段。
5. 注意：页面生成的 `agent.yaml` 里设备 Token 是占位符 `<请在机载机填写已登记凭据>`，**请自己在机载机上填入真实 Token**；页面不收集密码（SSH 密码只在终端提示时输入）。
6. 参数不合法（比如 IP 含空格、真机却用 ws://）时，右侧会提示「请核对 SSH 地址…」并拒绝生成命令。

---

## 7　日常运维

### 7.1　更新代码
```bash
cd 仓库根目录
git pull
conda activate swarmos && pip install --no-build-isolation --no-deps -e packages/swarm_common -e packages/swarm_comm -e packages/swarm_sdk -e apps/swarm_ground -e apps/swarm_agent
npm --prefix apps/web_ui install
```
然后把更新同步到机载机（第 4.3 节 `rsync`；只改算法包时可只同步该目录，**同步前先停掉相关任务和服务**）。同步后**重启** Ground 和 Agent，使其重新扫描算法包。

> 机载机上如果你删过文件，rsync 默认不会删除旧文件；残留文件会参与哈希，导致 `4003`。需要时在干净目录重新部署。

### 7.2　备份
需要备份的只有：`configs/ground.yaml`、各机 `configs/agent.yaml`、证书文件。这些**不在 Git 里**，请自行保管（加密 U 盘 / 密码管理器），不要上传到网盘共享。

### 7.3　换 Token（怀疑泄露时）
1. 生成新 Token（3.3 节）。
2. 改地面 `ground.yaml` 的 `devices` 或 `operator_token`，改对应机器的 `agent.yaml`。
3. 重启 Ground 和对应 Agent。

### 7.4　部署后自检（建议每次都做）
```bash
conda run -n swarmos python -m pytest -p no:cacheprovider -q tests/unit tests/integration   # 约 2 分钟，应全部通过
(cd apps/web_ui && npm run build)                                                          # 应 0 错误
```

---

## 8　端口与目录速查

| 端口 | 服务 | 谁访问谁 |
|---|---|---|
| 8765/TCP | Ground（REST + 实时 WebSocket + Agent 接入） | 浏览器、Agent → Ground |
| 5173/TCP | 前端 Vite 开发/预览服务 | 浏览器 → 前端 |
| 22/TCP | SSH | 地面机 → 机载机（仅运维时） |
| 14540/UDP | PX4 SITL（仅 SITL/真机） | 见真机手册 |

| 目录 | 内容 |
|---|---|
| `packages/` | 共享基础库（common / comm / sdk） |
| `apps/swarm_ground` | 地面站 |
| `apps/swarm_agent` | 设备代理 |
| `apps/web_ui` | 前端 |
| `algo_packages/` | 算法包（任务、服务、原语） |
| `configs/` | 配置模板；你自己的 `ground.yaml`、`agent.yaml` 放这里（不入 Git） |
| `ros_drivers/` | ROS 1/2 飞控驱动与伴生 Bridge（仅真机/SITL） |
| `docs/guides/` | 本手册与真机手册 |

---

## 9　排障速查表

| 现象 | 最可能的原因 | 怎么办 |
|---|---|---|
| 前端「断线重连」 | Ground 没启动 / 地址不对 / 地面机防火墙拦了 8765 | 终端看 Ground 是否在运行；`curl http://IP:8765/api/state` 测试 |
| 前端「鉴权失败」 | 操作员 Token 填错；或浏览器页面地址不在 `allowed_origins` | 核对 `ground.yaml`；加入网页网址后重启 Ground |
| 浏览器控制台 CORS 报错 | `allowed_origins` 缺少当前网页地址 | 精确补全（含 `http://`、IP、端口） |
| Agent 一直不在线 | `agent_id`/Token 与 Ground `devices` 不一致；`ground_url` 错；网络不通 | 逐项核对；机载机 `ping` 地面机；`curl` 8765 端口 |
| SSH 超时 | 示例 IP 未替换、网段不同、路由器 AP 隔离、sshd 未启动或防火墙拦 22 端口 | 机载机查 `whoami` 和 `hostname -I`；地面机跑 `ping` 和 `nc -vz <IP> 22`；机载机查 `systemctl status ssh` 与 `sudo ufw allow 22/tcp` |
| `zsh: bad substitution` | macOS `zsh` 把 `"$air:swarmos/"` 中的 `:s` 解析成了变量修饰符 | 给变量名加花括号：`"${air}:swarmos/"` |
| 在线但遥测 `STALE` | 链路抖动或 Agent 数据源停了 | 看事件日志；真机查 `/drone/state`（真机手册第 9 节） |
| 预检 `4003` 摘要漂移 | 两端算法包版本/文件不一致 | 重新 rsync 同步；必要时干净重装；重启 Ground 和 Agent |
| 预检 `3002` | 缺能力，**属正常引导** | 点「确认一键补齐能力并复检」 |
| 预检 `2002/2004` | 设备断连/遥测过期/飞手已接管 | 排除故障后再试；接管状态禁止自动恢复 |
| 3D 地图不可用 | 浏览器/显卡不支持 WebGL | 自动降级 2D，可继续使用；或换 Chrome 并开启硬件加速 |
| 复制按钮失效 | 非 HTTPS 局域网页面，浏览器禁用剪贴板 | 手动选中文本复制 |
| `pip install` 报错 | 没激活环境 / 没 `unset PYTHONPATH` / 目录被移动 | 激活 `swarmos`，在仓库根目录重新执行 1.3 |
| 端口被占用 | 旧进程未退出 | `lsof -i :端口号` 查进程，`kill <PID>` |
| `permission denied` 写配置 | `umask`/权限问题 | `chmod 600 configs/*.yaml`，确认文件属于当前用户 |

如果上表没有覆盖：先看 Ground 终端输出、前端「日志」页（事件里有 `severity` 和 `code`），再对照真机手册第 9 节。

---

## 10　安全清单（部署前最后一遍）

- [ ] 所有 Token 都是随机生成的，**每架飞机各不相同**，且不是示例里的 `replace-with-...`。
- [ ] `configs/ground.yaml`、`configs/agent.yaml`、`*.key`、`*.pem` 没有被提交到 Git（`git status` 里看不到它们）。
- [ ] 私钥 `ground.key` 只在地面机；机载机只有证书 `ground.crt`。
- [ ] 室外或共享网络已启用 WSS。
- [ ] 8765 端口只对内网网段开放，没有映射到公网。
- [ ] 前端不在公共电脑上保存 Token。
- [ ] 真机：已通过 SITL、已拆桨台架检查，飞手手持遥控器。
- [ ] 任何出现 `TIMEOUT_UNKNOWN` 的情况，已人工核对遥测后再做下一步。

---

## 11　术语表

| 词 | 解释 |
|---|---|
| **ENU** | 东-北-天本地坐标系，地图上用米表示位置。 |
| **预检（preflight）** | 启动任务前的检查：设备在线、遥测新鲜、能力齐全、算法包一致、输入合法。 |
| **原语（primitive）** | 可开关的基础控制能力，如「航点跟踪」。 |
| **服务（service）** | 常驻的算法进程，如「目标检测」。 |
| **主任务（main_task）** | 一次完整任务，如「双机区域巡检」。同一时刻只能有一个。 |
| **HOLD / LAND** | 急停悬停 / 急停降落。LAND 需在 3 秒内二次点击确认。 |
| **DETACHED** | 设备已被撤权（如飞手接管），旧任务作废，不能直接恢复。 |
| **FRESH / STALE** | 遥测新鲜 / 过期。 |
| **SITL** | 软件在环仿真，用软件模拟飞控，不接真机。 |
