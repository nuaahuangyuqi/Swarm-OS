import { useState } from 'react'
import { eligible, fmt, phrase, running, type Agent, type Scope } from '../api/client'
import type { Ground } from '../api/useGround'
import { Land } from './TopBar'

export default function AgentInspector({
  g,
  a,
  compose,
  following,
  follow,
}: {
  g: Ground
  a: Agent
  compose: () => void
  following: boolean
  follow: () => void
}) {
  const [scope, setScope] = useState<Scope>('DEVICE')
  const id = a.agent_id,
    t = a.telemetry,
    p = t?.enu_pose
  const blocked =
    !a.agent_online || a.conflict || (scope === 'TASK' && (!running(g.run) || !g.run?.participants[id]))
  return (
    <>
      <div className="row spread">
        <span>
          {phrase(a)} · {a.control_state}
        </span>
        <button aria-pressed={following} onClick={follow}>
          ◎ 视角跟随
        </button>
      </div>
      <div className="metrics">
        <div>
          <small>高度 m</small>
          {fmt(t?.rel_alt_m)}
        </div>
        <div>
          <small>电量 %</small>
          {fmt(t?.battery_percent)}
        </div>
        <div>
          <small>RTT ms</small>
          {fmt(a.rtt_ms)}
        </div>
      </div>
      <p>
        ENU　{fmt(p?.x_e_m)} / {fmt(p?.y_n_m)} / {fmt(p?.z_up_m ?? t?.z_up_m)} m
      </p>
      <small>
        context_epoch {a.context_epoch}　·　遥测 {a.telemetry_freshness}
      </small>
      <section>
        <h3>物理安全检查</h3>
        {[a.agent_online && a.device_connected, t?.rc_override === false, !a.reconciling].map((ok, i) => (
          <p key={i} className={ok ? 'good' : 'amber'}>
            {ok ? '✓' : '!'}　{['设备连接', '遥控器未接管', '非清理中'][i]}
          </p>
        ))}
        {a.conflict && <button onClick={() => g.perform(g.api.clear(id), id)}>解除冲突</button>}
      </section>
      <section>
        <div className="row spread">
          <h3>安全控制</h3>
          <select value={scope} onChange={(e) => setScope(e.target.value as Scope)}>
            <option>DEVICE</option>
            <option>TASK</option>
          </select>
        </div>
        <small>急停可能终止整项主任务</small>
        <div className="row controls">
          <button disabled={blocked} className="hold" onClick={() => g.emergency(id, 'hold', scope)}>
            HOLD
          </button>
          <Land
            key={scope + g.run?.run_id + a.context_epoch}
            disabled={blocked}
            send={() => g.emergency(id, 'land', scope)}
          />
          <button disabled={a.control_state !== 'HOLDING' || !eligible(a)} onClick={() => g.resume(id)}>
            Resume
          </button>
        </div>
        {a.control_state === 'DETACHED' && (
          <>
            <p className="amber">旧任务已作废禁止 Resume</p>
            {eligible(a) && (
              <button className="primary" onClick={compose}>
                去编排新任务
              </button>
            )}
          </>
        )}
      </section>
      <section>
        <h3>设备原语</h3>
        {a.installed_packages
          .filter((x) => x.kind === 'primitive')
          .map((x) => (
            <label className="row spread" key={x.package_id}>
              {x.package_id}
              <input
                type="checkbox"
                role="switch"
                checked={x.active_as_primitive}
                disabled={!a.agent_online}
                onChange={(e) =>
                  g.perform(
                    g.api.primitive(id, { ...x, capability: x.provided_capabilities[0] }, e.target.checked),
                    id,
                  )
                }
              />
            </label>
          ))}
      </section>
    </>
  )
}
