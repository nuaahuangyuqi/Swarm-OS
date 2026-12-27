import { useEffect, useState } from 'react'
import type { Agent } from '../api/client'
import type { Ground } from '../api/useGround'

function generateToken() {
  return Array.from(crypto.getRandomValues(new Uint8Array(24)), (b) => b.toString(16).padStart(2, '0')).join('')
}

export default function DeviceModal({ g, agent, close }: { g: Ground; agent?: Agent; close: () => void }) {
  const [id, setId] = useState(agent?.agent_id ?? '')
  const [device, setDevice] = useState(agent?.device_id ?? '')
  const [adapter, setAdapter] = useState(agent?.adapter_type ?? 'sim')
  const [source, setSource] = useState(agent?.source_type ?? 'sim')
  const [endpoint, setEndpoint] = useState(agent?.endpoint ?? '')
  const [token, setToken] = useState('')
  const [busy, setBusy] = useState(false)
  const [feedback, setFeedback] = useState('')
  const metadata = { device_id: device, adapter_type: adapter, source_type: source }
  // 旧凭据不会下发。编辑时留空即省略该字段，合并片段时保留本机凭据。
  const fields = {
    agent_id: id,
    ...metadata,
    ...(token && { device_token: token }),
    ground_url: g.url.replace(/^http/, 'ws'),
  }
  const yaml = Object.entries(fields)
    .map(([key, value]) => key + ': ' + JSON.stringify(value))
    .join('\n')

  useEffect(() => {
    function onKeyDown(e: KeyboardEvent) {
      if (!busy && e.key === 'Escape') close()
    }
    window.addEventListener('keydown', onKeyDown)
    return () => window.removeEventListener('keydown', onKeyDown)
  }, [busy, close])

  async function copy() {
    try {
      await navigator.clipboard.writeText(yaml)
      setFeedback('已复制，请合并到 Agent 的本地配置')
    } catch {
      setFeedback('无法访问剪贴板，请手动复制下方片段')
    }
  }
  return (
    <div className="device-shade">
      <form
        className="glass device-form"
        role="dialog"
        aria-modal="true"
        aria-label="设备配置"
        onSubmit={async (e) => {
          e.preventDefault()
          setBusy(true)
          const data = { ...metadata, endpoint }
          const job = agent
            ? g.api.update(id, { ...data, ...(token && { device_token: token }) })
            : g.api.register({ ...data, agent_id: id, device_token: token })
          if (await g.perform(job, id)) close()
          else setBusy(false)
        }}
      >
        <h2>
          {agent ? '配置设备' : '接入新设备'}
          <button type="button" disabled={busy} onClick={close}>
            ×
          </button>
        </h2>
        <div className="device-fields">
          <label>
            代理 ID
            <input
              autoFocus={!agent}
              required
              disabled={!!agent}
              value={id}
              placeholder="agt-uav01"
              pattern="agt-[a-z0-9_\-]{2,24}"
              title="agt- 后接 2 至 24 位小写字母、数字、下划线或连字符"
              onChange={(e) => setId(e.target.value)}
            />
          </label>
          <label>
            硬件 ID
            <input
              autoFocus={!!agent}
              value={device}
              placeholder="dev-uav01"
              onChange={(e) => setDevice(e.target.value)}
            />
          </label>
          <label>
            适配器
            <select value={adapter} onChange={(e) => setAdapter(e.target.value)}>
              {Array.from(new Set(['sim', 'mavlink', 'ros1', 'ros2', 'tello', adapter])).map((a) => (
                <option key={a}>{a}</option>
              ))}
            </select>
          </label>
          <label>
            来源
            <select value={source} onChange={(e) => setSource(e.target.value)}>
              <option value="sim">仿真 · sim</option>
              <option value="real">实机 · real</option>
            </select>
          </label>
        </div>
        <label>
          接入地址 / 备注
          <input
            value={endpoint}
            onChange={(e) => setEndpoint(e.target.value)}
            placeholder="仅用于登记，不主动拨号"
          />
        </label>
        <label>
          设备 Token{agent ? ' · 留空保留原凭据' : ''}
          <span className="row">
            <input
              type="password"
              autoComplete="new-password"
              required={!agent}
              value={token}
              onChange={(e) => {
                setToken(e.target.value)
                setFeedback('')
              }}
            />
            <button
              type="button"
              onClick={() => {
                setToken(generateToken())
                setFeedback('')
              }}
            >
              随机生成
            </button>
          </span>
        </label>
        {agent && token && <p className="amber">保存将断开旧连接，Agent 需使用新凭据重新接入。</p>}
        <div className="row spread">
          <b>agent.yaml 片段</b>
          <button type="button" disabled={!id || (!agent && !token)} onClick={copy}>
            复制配置
          </button>
        </div>
        <pre>{yaml}</pre>
        <small>
          凭据仅在本次输入时可见，请在保存前复制。登记信息随 Ground 重启清空，设备上线后优先显示上报值。
        </small>
        <div className="row device-actions">
          <span className="good" role="status">
            {feedback}
          </span>
          <button type="button" disabled={busy} onClick={close}>取消</button>
          <button className="primary" disabled={busy || !g.ready}>保存配置</button>
        </div>
      </form>
    </div>
  )
}
