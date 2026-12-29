import { useState } from 'react'
import type { Ground } from '../api/useGround'
import { agentYaml } from '../utils/agentYaml'

function preset(g: Ground, id: string) {
  const agent = g.state.agents[id]
  return {
    id: id || 'agt-uav01',
    device: agent?.device_id || 'dev-' + (id.slice(4) || 'px4-01'),
    type: agent?.device_type || 'uav',
    route: agent?.source_type !== 'real' && agent?.adapter_type === 'sim' ? 'sim' : 'noetic',
    source: agent?.source_type ?? 'sim',
    url: g.url
      .replace(/^http/, 'ws')
      .replace(/^ws:/, agent?.source_type === 'real' ? 'wss:' : 'ws:')
      .replace('127.0.0.1', '192.168.1.10')
      .replace('localhost', '192.168.1.10'),
  }
}

function commands(
  target: ReturnType<typeof preset>,
  host: string,
  user: string,
  port: string,
  dir: string,
  key: string,
  mode: string,
  pkg: string,
) {
  const { id, device, type, route, source, url } = target
  const bridge = route !== 'sim',
    ros1 = route === 'noetic'
  // 限定可嵌入 SSH / rsync 的字符，避免预览脚本把表单内容解释成 shell 指令。
  if (
    !/^[a-zA-Z0-9][\w.-]*$/.test(host) ||
    !/^\w[\w-]*$/.test(user) ||
    !/^\d+$/.test(port) ||
    +port < 1 ||
    +port > 65535 ||
    !/^[\w][\w./-]*$/.test(dir) ||
    dir.includes('..') ||
    (key && !/^\/[\w./-]+$/.test(key)) ||
    !/^agt-[a-z0-9_-]{2,24}$/.test(id) ||
    !/^\w[\w.-]*$/.test(device) ||
    (source === 'real' && !url.startsWith('wss://')) ||
    !/^wss?:\/\/[\w.-]+(:\d+)?$/.test(url) ||
    (mode === '单包' && !/^[\w-]+\/[\w-]+$/.test(pkg))
  )
    return null
  const ssh = 'ssh -p ' + port + (key ? ' -i ' + key : '')
  const air = user + '@' + host
  const yaml = agentYaml(id, device, type, source, bridge ? 'px4_bridge' : 'sim', url, '', route)
  const remote = '~/' + dir
  const sections: Record<string, string> = {}
  sections['网络检查'] = `# 地面机 · 仓库根目录，首次 SSH 先核验主机指纹
ping -c 3 ${host}
${ssh} ${air} 'mkdir -p ${remote} && id -nG'`
  const sync = `rsync -av -e "${ssh}" --exclude='__pycache__/' --exclude='*.key' --exclude='.env' --exclude='build/' --exclude='install/' --exclude='devel/' --exclude='log/' --exclude='ground.yaml' --exclude='agent.yaml' --exclude='*.pem' --exclude='node_modules/'`
  if (mode === '完整部署')
    sections['同步源码'] =
      `${sync} environment.yml packages apps algo_packages configs ros_drivers "${air}:${dir}/"
${ssh} ${air} 'cd ${remote} && ls configs && ls algo_packages'`
  if (mode === '单包')
    sections['同步算法包'] = `# 仅在端侧已有工作区且相关任务已停止时更新
${ssh} ${air} 'mkdir -p ${remote}/algo_packages/${pkg}'
${sync} algo_packages/${pkg}/ "${air}:${dir}/algo_packages/${pkg}/"`
  if (mode === '单包') return sections
  sections['登录机载机'] = `# 后续步骤分别在独立 SSH 会话中执行
${ssh} ${air}`
  if (mode === '完整部署')
    sections['核心环境'] = `# 机载 B · 不加载 ROS
cd ${remote}
conda env create -f environment.yml  # 已创建时跳过
conda activate swarmos
unset PYTHONPATH
python -m pip install --no-build-isolation --no-deps -e packages/swarm_common -e packages/swarm_comm -e packages/swarm_sdk -e apps/swarm_agent -e apps/swarm_ground
python -c 'import swarm_agent, swarm_ground, swarm_sdk; print("OK")'`
  sections['配置文件'] = `# 机载 B · 保留现有配置，按下方 YAML 核对并填写独立 Token
cd ${remote}
umask 077
cp -n configs/agent${bridge ? '_px4' : ''}.example.yaml configs/agent.yaml
chmod 600 configs/agent.yaml
vi configs/agent.yaml`
  sections['agent.yaml'] = yaml
  if (mode === '仅配置') return sections
  if (bridge) {
    sections['ROS 构建'] = `# 机载 A · 使用系统 Python，退出 Conda 并预装对应 ROS
cd ${remote}
python3 -m pip install --user mavsdk
python3 -c 'from mavsdk import System, telemetry; print(System)'
test -f /etc/ros/rosdep/sources.list.d/20-default.list || sudo rosdep init
rosdep update --include-eol-distros
source /opt/ros/${route}/setup.bash
${ros1 ? '' : 'sudo apt install python3-colcon-common-extensions python3-numpy\n'}cd ros_drivers/ros${ros1 ? 1 : 2}_drone_ws
rosdep install --from-paths src --ignore-src -r -y
${ros1 ? 'catkin_make\nsource devel/setup.bash\nrospack find drone_bringup\nrossrv show drone_interfaces/Takeoff' : 'colcon build\nsource install/setup.bash\nros2 pkg prefix drone_bringup\nros2 interface show drone_interfaces/srv/Takeoff'}`
    sections['ROS Bridge'] = `# 机载 A · 核对驱动参数后单独执行最后一行
cd ${remote}
source /opt/ros/${route}/setup.bash
source ros_drivers/ros${ros1 ? 1 : 2}_drone_ws/${ros1 ? 'devel' : 'install'}/setup.bash
sudo install -d -m 700 -o "$(id -un)" -g "$(id -gn)" /run/swarm
sock=/run/swarm/px4_bridge_${device}.sock
cfgdir="$PWD/ros_drivers/ros${ros1 ? 1 : 2}_drone_ws/src/drone_bringup/config"
${source === 'real' ? '# 已通过独立 SITL，断电拆桨固定后核对串口、定位与速度限制\ncfg="$HOME/px4-hardware.yaml"\ncp -n "$cfgdir/hardware.yaml" "$cfg"\nvi "$cfg"' : 'cfg="$cfgdir/sitl.yaml"'}
grep -E 'connection_uri|simulation|mavsdk_server_port' "$cfg"
bash ros_drivers/bridges/start.sh "$sock" "$cfg"`
  }
  sections['Agent'] = `# 机载 B · 核对配置与连接状态后执行
cd ${remote}
conda activate swarmos
unset PYTHONPATH
python -m swarm_agent --config configs/agent.yaml`
  return sections
}

export default function Deploy({ g, initial, close }: { g: Ground; initial: string; close: () => void }) {
  const [id, select] = useState(initial)
  const [target, set] = useState(() => preset(g, initial))
  const [host, setHost] = useState('192.168.1.21'),
    [user, setUser] = useState('pilot'),
    [port, setPort] = useState('22')
  const [dir, setDir] = useState('swarmos'),
    [key, setKey] = useState('')
  const [mode, setMode] = useState('完整部署'),
    [pkg, setPkg] = useState('main_tasks/patrol_dual_area')
  const sections = commands(target, host, user, port, dir, key, mode, pkg)
  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text)
      g.notify('已复制预览内容，请分终端逐步核对执行')
    } catch {
      g.notify('剪贴板不可用，请手动选择命令复制')
    }
  }
  return (
    <div className="deploy">
      <div className="net-bar">
        <strong>机载部署</strong>
        <span className="badge amber">命令生成与预览模式，真实服务端 SSH 通道待后续批次接入</span>
        <button onClick={close}>返回地图</button>
      </div>
      <div className="deploy-body">
        <div>
          <h3>01　机载电脑</h3>
          <select
            className="wide"
            value={id}
            onChange={(e) => {
              select(e.target.value)
              set(preset(g, e.target.value))
            }}
          >
            <option value="">自定义机载电脑</option>
            {g.agents.map((a) => (
              <option key={a.agent_id}>{a.agent_id}</option>
            ))}
          </select>
          <div className="device-fields">
            {(
              [
                ['主机', host, setHost],
                ['SSH 端口', port, setPort],
                ['用户名', user, setUser],
                ['主目录下路径', dir, setDir],
              ] as const
            ).map(([name, value, change]) => (
              <label key={name}>
                {name}
                <input value={value} onChange={(e) => change(e.target.value)} />
              </label>
            ))}
          </div>
          <label>
            SSH 私钥路径
            <input
              placeholder="绝对路径，留空使用 SSH 默认认证"
              value={key}
              onChange={(e) => setKey(e.target.value)}
            />
          </label>
          <small>密码只在本机 SSH 提示时输入。页面不收集密码。</small>
          <section>
            <h3>02　部署内容</h3>
            {['完整部署', '单包', '仅配置'].map((m) => (
              <button key={m} aria-pressed={m === mode} onClick={() => setMode(m)}>
                {m}
              </button>
            ))}
            {mode === '单包' && (
              <label>
                algo_packages/ 下的相对目录
                <input value={pkg} onChange={(e) => setPkg(e.target.value)} />
              </label>
            )}
          </section>
          <h3>03　Agent 与驱动</h3>
          <div className="device-fields">
            <label>
              来源
              <select
                value={target.source}
                onChange={(e) =>
                  set({
                    ...target,
                    url: e.target.value === 'real' ? target.url.replace(/^ws:/, 'wss:') : target.url,
                    source: e.target.value as typeof target.source,
                    route: e.target.value === 'real' && target.route === 'sim' ? 'noetic' : target.route,
                  })
                }
              >
                <option>sim</option>
                <option>real</option>
              </select>
            </label>
            <label>
              适配器 / ROS
              <select value={target.route} onChange={(e) => set({ ...target, route: e.target.value })}>
                {target.source === 'sim' && <option>sim</option>}
                <option value="noetic">ROS 1 Noetic</option>
                <option value="humble">ROS 2 Humble</option>
              </select>
            </label>
          </div>
          {(['id', 'device', 'type', 'url'] as const).map((k, i) => (
            <label key={k}>
              {['Agent ID', '硬件 ID', '设备类型', 'Ground WebSocket'][i]}
              <input value={target[k]} onChange={(e) => set({ ...target, [k]: e.target.value })} />
            </label>
          ))}
        </div>
        <div>
          <div className="row spread">
            <h2>命令预览</h2>
            <button
              className="primary"
              disabled={!sections}
              onClick={() =>
                copy(
                  Object.entries(sections!)
                    .map(
                      ([name, text]) =>
                        '# ' +
                        name +
                        '\n' +
                        (name === 'agent.yaml'
                          ? text
                              .split('\n')
                              .map((l) => '# ' + l)
                              .join('\n')
                          : text),
                    )
                    .join('\n\n'),
                )
              }
            >
              复制全部步骤
            </button>
          </div>
          <p className="amber">
            按终端分段执行，每步验证后再继续。仅隔离仿真内网可用 WS，室外或共享网络必须使用 WSS。先独立
            SITL，再断电拆桨固定，飞手全程监护。
          </p>
          {!sections && (
            <p className="bad">请核对 SSH 地址、端口、路径、设备 ID 和 Ground 地址。真机请使用 WSS。</p>
          )}
          {Object.entries(sections ?? {}).map(([name, text]) => (
            <section key={name}>
              <div className="row spread">
                <b>{name}</b>
                <button onClick={() => copy(text)}>复制</button>
              </div>
              <pre>{text}</pre>
            </section>
          ))}
        </div>
      </div>
    </div>
  )
}
