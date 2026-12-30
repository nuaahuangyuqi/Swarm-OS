import { useEffect, useState } from 'react'
import { groundUrl, canRestResume, type Config } from '../api/client'
import type { Ground } from '../api/useGround'

export function Land({ send, disabled, onConfirmStart }: {
  send: () => void
  disabled: boolean
  onConfirmStart?: () => void
}) {
  const [until, arm] = useState(0)
  const [left, count] = useState(0)
  useEffect(() => {
    if (!until) return
    const timer = window.setInterval(() => {
      const seconds = Math.ceil((until - Date.now()) / 1000)
      count(Math.max(0, seconds))
      if (seconds <= 0) arm(0)
    }, 100)
    return () => clearInterval(timer)
  }, [until])
  return (
    <button
      className="danger"
      disabled={disabled}
      onClick={() => {
        if (Date.now() < until) {
          arm(0)
          count(0)
          send()
        } else {
          onConfirmStart?.()
          arm(Date.now() + 3000)
          count(3)
        }
      }}
    >
      {left ? '再点降落 ' + left + 's' : 'LAND'}
    </button>
  )
}

export default function TopBar({
  g,
  locked,
  stopManual,
  config,
  connect,
  mission,
  theme,
  toggleTheme,
}: {
  g: Ground
  locked: boolean
  stopManual: () => void
  config: Config
  connect: (c: Config) => void
  mission: () => void
  theme: string
  toggleTheme: () => void
}) {
  const [open, setOpen] = useState(false)
  const online = g.agents.filter((a) => a.agent_online)
  const held = online.filter((a) => canRestResume(g.run, a))
  const all = (action: 'land' | 'hold') => {
    stopManual()
    return Promise.all(online.map((a) => g.emergency(a.agent_id, action)))
  }
  return (
    <>
      <header>
        <div className="row">
          <strong className="brand">
            <span>S</span>
            SwarmOS
          </strong>
          <button
            className={'pill ' + (g.ready ? 'good' : 'amber')}
            disabled={locked}
            onClick={() => {
              if (!open) stopManual()
              setOpen(!open)
            }}
          >
            ● {g.connection} ⌄
          </button>
          <span className="muted">
            {online.length} / {g.agents.length} 在线 · REAL{' '}
            {online.filter((a) => a.source_type === 'real').length} · SIM{' '}
            {online.filter((a) => a.source_type === 'sim').length}
          </span>
        </div>
        <button className="pill task" data-status={g.run?.status} onClick={mission}>
          {g.run ? g.run.package_id + ' · ' + g.run.status : '主任务 · 空闲'} ›
        </button>
        <div className="row">
          <button title="切换明暗主题" onClick={toggleTheme}>
            {theme === 'dark' ? '☼' : '☾'}
          </button>
          {!!held.length && (
            <button className="good" onClick={() => Promise.all(held.map((a) => g.resume(a.agent_id)))}>
              ↻ 恢复悬停 ({held.length})
            </button>
          )}
          <button disabled={!online.length} className="hold" onClick={() => all('hold')}>
            HOLD
          </button>
          <Land
            key={online.map((a) => a.agent_id + a.context_epoch).join() + g.run?.run_id}
            disabled={!online.length}
            onConfirmStart={stopManual}
            send={() => all('land')}
          />
        </div>
      </header>
      {open && (
        <form
          role="dialog"
          className="glass settings"
          onSubmit={(e) => {
            e.preventDefault()
            const form = new FormData(e.currentTarget)
            const url = groundUrl(String(form.get('url')))
            if (!url)
              return g.notify('请输入 http 或 https 的 Ground 根地址')
            connect({ url: url.origin, token: String(form.get('token')) })
          }}
        >
          <div className="row spread">
            <h3>Ground 连接</h3>
            <button type="button" onClick={() => setOpen(false)}>
              ×
            </button>
          </div>
          <label>
            服务地址
            <input name="url" type="url" pattern="https?://.+" required defaultValue={config.url} />
          </label>
          <label>
            操作员 Token
            <input name="token" type="password" required defaultValue={config.token} />
          </label>
          <small>允许站点存储时，凭据保存在本机浏览器</small>
          <button className="primary">保存并重连</button>
        </form>
      )}
      {!!g.warning.length && (
        <div className="alarm" role="alert">
          TIMEOUT_UNKNOWN · {g.warning.join('、')} 结果未知，禁止自动换 ID 重试，请人工核对遥测
          <button onClick={g.clearWarning}>我已核对遥测</button>
        </div>
      )}
    </>
  )
}
