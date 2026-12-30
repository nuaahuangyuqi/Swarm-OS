import { canRestResume, fmt, phrase, eligible } from '../api/client'
import type { Ground } from '../api/useGround'

export default function FleetDock({
  g,
  selected,
  select,
  mode,
  switchMode,
  fit,
  draw,
  palette,
  focus,
  toggle,
}: {
  g: Ground
  selected: string | null
  select: (id: string) => void
  mode: string
  switchMode: () => void
  fit: () => void
  draw: () => void
  palette: () => void
  focus: boolean
  toggle: () => void
}) {
  return (
    <footer className="glass row">
      <div className="row fleet">
        {g.agents.map((a) => (
          <div className="row capsule" key={a.agent_id}>
            <button aria-pressed={selected === a.agent_id} onClick={() => select(a.agent_id)}>
              <span className={!eligible(a) ? 'amber' : a.control_state === 'HOLDING' ? 'amber' : 'good'}>● </span>
              {a.agent_id}　{fmt(a.telemetry?.rel_alt_m)} m　{phrase(a)}
            </button>
            {a.control_state === 'HOLDING' && (
              <button disabled={!canRestResume(g.run, a)} title="恢复悬停" onClick={() => g.resume(a.agent_id)}>
                ↻
              </button>
            )}
          </div>
        ))}
      </div>
      <button onClick={switchMode} title="切换 3D / 2D">
        {mode === '3d' ? '3D / 2D' : '2D / 3D'}
      </button>
      <button onClick={fit}>⌖ 定位</button>
      <button onClick={draw}>标绘</button>
      <button onClick={palette}>⌘K</button>
      <button onClick={toggle}>{focus ? '退出' : '专注'}</button>
    </footer>
  )
}
