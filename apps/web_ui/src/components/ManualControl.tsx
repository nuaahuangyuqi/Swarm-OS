import { useEffect, useRef, useState } from 'react'
import { eligible, fmt, phrase, running, type Agent, type Config } from '../api/client'
import type { Ground } from '../api/useGround'
import { FlightHealth } from './AgentInspector'
import FlightSticks, { neutral, type Axes } from './FlightSticks'
import { Land } from './TopBar'

const actions = {
  arm: '解锁',
  disarm: '上锁',
  takeoff: '起飞',
  hold: '悬停',
  land: '降落',
  resume: '恢复控制',
}
type Action = keyof typeof actions
type Entry = {
  cmd_id: string
  action: Action
  alt_rel_m?: number
  outcome: string
  status: string | null
  message?: string
  error_code?: number
}
const labels: Record<string, string> = {
  ACCEPTED: '已受理',
  NOT_SENT: '未发送',
  REJECTED: '已拒绝',
  TIMEOUT_UNKNOWN: '受理未知',
  RUNNING: '执行中',
  SUCCEEDED: '执行成功',
  FAILED: '执行失败',
  CANCELLED: '已取消',
}

function useSession(config: Config, lock: (value: boolean) => void) {
  const socket = useRef<WebSocket | null>(null)
  const seq = useRef(0)
  const waiting = useRef(false)
  const axes = useRef<Axes>(neutral)
  const driving = useRef(false)
  const stopping = useRef(false)
  const [streaming, setStreaming] = useState(false)
  const [supported, setSupported] = useState(false)
  const [run, setRun] = useState('')
  const [busy, setBusy] = useState(false)
  const [history, setHistory] = useState<Entry[]>([])
  const [message, report] = useState('')
  useEffect(() => {
    const close = () => socket.current?.close()
    // 等待 OFFBOARD 确认时，摇杆尚未显示，也应能立即退出。
    const brake = (event: KeyboardEvent) => {
      if (!driving.current || !['Space', 'Escape'].includes(event.code)) return
      event.preventDefault()
      event.stopPropagation()
      if (!event.repeat) stop()
    }
    const hidden = () => {
      if (document.hidden) stop()
    }
    window.addEventListener('keydown', brake, true)
    window.addEventListener('blur', stop)
    document.addEventListener('visibilitychange', hidden)
    window.addEventListener('pagehide', close)
    return () => {
      window.removeEventListener('keydown', brake, true)
      window.removeEventListener('blur', stop)
      document.removeEventListener('visibilitychange', hidden)
      window.removeEventListener('pagehide', close)
      close()
    }
  }, [])
  function start() {
    if (waiting.current || !socket.current || driving.current) return report('等待链路响应，请稍后重试')
    axes.current = neutral
    driving.current = true
    setStreaming(true)
    report('')
    send('velocity')
  }
  function stop() {
    axes.current = neutral
    if (!driving.current) return
    stopping.current = true
    setStreaming(false)
    setBusy(true)
    // 只保留一个在途请求，回执到达后优先悬停，不补发积压的摇杆帧。
    if (!waiting.current) {
      driving.current = false
      stopping.current = false
      send('hold')
    }
  }
  function send(action: Action | 'release' | 'heartbeat' | 'velocity', height?: number) {
    const ws = socket.current
    if (!ws || ws.readyState !== WebSocket.OPEN || waiting.current) {
      if (action !== 'heartbeat') report('链路等待响应，本次未发送')
      return
    }
    waiting.current = true
    if (action !== 'heartbeat' && action !== 'velocity') {
      setBusy(true)
      report('')
    }
    ws.send(
      JSON.stringify({
        seq: ++seq.current,
        action,
        alt_rel_m: height,
        sticks: action === 'velocity' ? axes.current : undefined,
      }),
    )
  }
  function claim(agent_id: string) {
    if (socket.current) return
    const ws = new WebSocket(config.url.replace(/^http/, 'ws') + '/ws/manual')
    socket.current = ws
    lock(true)
    report('')
    setHistory([])
    waiting.current = true
    let last = performance.now(),
      ended = false
    ws.onopen = () => ws.send(JSON.stringify({ token: config.token, agent_id }))
    ws.onmessage = ({ data }) => {
      if (ended) return
      const state = JSON.parse(data)
      last = performance.now()
      if (!state.run_id) {
        axes.current = neutral
        setStreaming(false)
        ended = true
        report(state.released ? '控制权已释放' : state.error)
        ws.close()
        return
      }
      seq.current = state.seq
      waiting.current = false
      setSupported(typeof state.streaming === 'boolean')
      if (driving.current && !state.streaming) {
        driving.current = false
        stopping.current = false
        setStreaming(false)
      }
      if (stopping.current) return stop()
      setRun(state.run_id)
      setBusy(state.busy)
      setHistory(state.history)
      report(state.error || '')
    }
    const timer = window.setInterval(() => {
      if (ended) return
      if (performance.now() - last >= (driving.current ? 800 : 5000)) {
        clearInterval(timer)
        axes.current = neutral
        driving.current = stopping.current = false
        setStreaming(false)
        setBusy(true)
        ended = true
        report('控制链路超时，已停止推流，请立即核对设备状态')
        ws.close()
      } else if (!waiting.current && driving.current) send('velocity')
      else if (!driving.current && performance.now() - last >= 750) send('heartbeat')
    }, 50)
    ws.onclose = (e) => {
      clearInterval(timer)
      axes.current = neutral
      driving.current = false
      stopping.current = false
      setStreaming(false)
      setSupported(false)
      socket.current = null
      lock(false)
      setRun('')
      setBusy(false)
      if (!ended)
        report(e.code === 1008 ? '认证失败或会话超时，请核对设备状态' : '控制连接已结束，请核对设备状态')
    }
  }
  return { claim, send, run, busy, history, message, axes, streaming, supported, start, stop }
}

export default function ManualControl({
  g,
  config,
  agent: a,
  select,
  locked,
  lock,
  stopManual,
  mode,
  switchMode,
  following,
  follow,
  close,
}: {
  g: Ground
  config: Config
  agent?: Agent | null
  select: (id: string) => void
  locked: boolean
  lock: (v: boolean) => void
  stopManual: React.MutableRefObject<(() => void) | null>
  mode: string
  switchMode: () => void
  following: boolean
  follow: () => void
  close: () => void
}) {
  const { claim, send, run, busy, history, message, axes, streaming, supported, start, stop } = useSession(
    config,
    lock,
  )
  useEffect(() => {
    stopManual.current = stop
    return () => {
      stopManual.current = null
    }
  }, [stopManual, stop])
  function emergency(action: 'hold' | 'land') {
    stop()
    if (a) return g.emergency(a.agent_id, action)
  }
  const [height, setHeight] = useState('2')
  const [confirm, setConfirm] = useState<Action>()
  const id = a?.agent_id,
    t = a?.telemetry,
    h = t?.flight_health
  useEffect(() => setConfirm(undefined), [id, run, height, a?.context_epoch])
  useEffect(() => {
    if (!confirm) return
    const timer = window.setTimeout(() => setConfirm(undefined), 4000)
    return () => clearTimeout(timer)
  }, [confirm])
  const ready = !!a && g.ready && eligible(a)
  const airborne = t?.in_air === true,
    grounded = t?.in_air === false && h?.landed !== false
  const lifting = h?.flight_phase === 'taking_off' && h.landed === false
  const enabled: Record<Action, boolean> = {
    arm: grounded && t?.armed === false && !h?.failsafe && h?.armable !== false,
    disarm: grounded && !!t?.armed,
    takeoff: grounded && !!t?.armed && !h?.failsafe && +height >= 0.5 && +height <= 10,
    hold: (airborne || lifting) && !!t?.armed,
    land: (airborne || lifting) && !!t?.armed,
    resume: airborne && !!t?.armed && !h?.failsafe,
  }
  const holding = !!run && a?.control_state === 'HOLDING'
  const active = ready && !!run && a?.control_state === 'ACTIVE'
  const controlled = active && !busy
  const capable = a?.effective_capabilities.includes('control.l1_velocity')
  const canDrive =
    controlled &&
    supported &&
    capable &&
    airborne &&
    t?.armed &&
    t.enu_pose &&
    !h?.failsafe &&
    h?.local_position_ok !== false &&
    (!h?.flight_phase || h.flight_phase === 'airborne')
  const offboard = a?.adapter_type !== 'px4_bridge' || (h?.offboard && t?.flight_mode === 'OFFBOARD')
  useEffect(() => {
    if (streaming && !canDrive) stop()
    if (streaming && !offboard) {
      const timeout = window.setTimeout(stop, 6000)
      return () => window.clearTimeout(timeout)
    }
  }, [streaming, !!canDrive, offboard])
  function button(action: Action) {
    const protect = action === 'hold' || action === 'land'
    const available = action === 'resume' ? holding && ready && !busy : active && (protect || !busy)
    return (
      <button
        disabled={!available || !enabled[action]}
        className={confirm === action ? 'hold' : action === 'takeoff' ? 'primary' : ''}
        onClick={() => {
          if (action !== 'hold' && confirm !== action) return setConfirm(action)
          setConfirm(undefined)
          send(action, action === 'takeoff' ? +height : undefined)
        }}
      >
        {confirm === action ? '确认' : ''}
        {actions[action]}
      </button>
    )
  }
  return (
    <aside className="glass right manual">
      <h2>
        单机控制
        <button disabled={locked} onClick={close}>
          ×
        </button>
      </h2>
      <div className="row">
        <select
          aria-label="控制目标"
          value={id ?? ''}
          disabled={locked}
          onChange={(e) => select(e.target.value)}
        >
          <option disabled value="">
            选择设备
          </option>
          {g.agents.map((v) => (
            <option key={v.agent_id} value={v.agent_id}>
              {v.agent_id} · {phrase(v)}
            </option>
          ))}
        </select>
        <button onClick={follow} disabled={!a} aria-pressed={following}>
          ◎ 跟随
        </button>
        <button onClick={switchMode}>{mode === '3d' ? '切到 2D' : '切到 3D'}</button>
      </div>
      {a && (
        <>
          <div className="row spread">
            <b className={a.source_type === 'real' ? 'amber' : 'muted'}>
              {a.source_type?.toUpperCase()} · {t?.flight_mode || '—'}
            </b>
            <span>
              {t?.armed == null ? '锁定未知' : t.armed ? '已解锁' : '已上锁'} ·{' '}
              {t?.in_air == null ? '位置未知' : lifting ? '起飞中' : airborne ? '空中' : '地面'}
            </span>
          </div>
          <div className="metrics">
            <div>
              <small>相对高度 m</small>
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
          <small>
            ENU　{fmt(t?.enu_pose?.x_e_m)} / {fmt(t?.enu_pose?.y_n_m)} /{' '}
            {fmt(t?.enu_pose?.z_up_m ?? t?.z_up_m)} m　·　{a.telemetry_freshness}
          </small>
          <section>
            <div className="row spread">
              <b
                className={
                  holding ? 'amber' : run && ready && a.control_state === 'ACTIVE' ? 'good' : 'muted'
                }
              >
                {holding
                  ? '保护悬停'
                  : run
                    ? ready && a.control_state === 'ACTIVE'
                      ? '● 已获控制权'
                      : '控制暂停'
                    : locked
                      ? '正在申请…'
                      : running(g.run)
                        ? '主任务占用'
                        : '只读监视'}{' '}
                · {a.control_state}
              </b>
              {locked ? (
                <button
                  disabled={!controlled || !grounded || t?.armed !== false}
                  onClick={() => send('release')}
                >
                  释放控制权
                </button>
              ) : (
                <button
                  className="primary"
                  disabled={!ready || running(g.run)}
                  onClick={() => claim(a.agent_id)}
                >
                  申请控制权
                </button>
              )}
            </div>
            <small>{run ? '落地并上锁后可释放。请保持本页连接。' : '申请只占用主任务，不会自动解锁。'}</small>
            {!ready && <p className="amber">{g.ready ? phrase(a) : '地面站连接异常'} · 暂停普通控制</p>}
            {h?.failsafe && <p className="bad">飞控保护已触发</p>}
            {a.source_type === 'real' && h?.failsafe == null && (
              <p className="amber">真机保护状态未知，请飞手监护</p>
            )}
            {holding && (
              <div>
                <p className="amber">机载端已暂停运动。确认链路正常后恢复控制，再单独启用摇杆。</p>
                {button('resume')}
              </div>
            )}
            {busy && history[0]?.action === 'takeoff' && (
              <p className="amber">
                正在确认起飞 · 目标 {history[0].alt_rel_m} m，当前 {t?.rel_alt_m?.toFixed(2) ?? '—'} m
              </p>
            )}
            {!streaming && !holding && (
              <>
                <div className="row controls">
                  {button('arm')}
                  {button('disarm')}
                  {button('hold')}
                  {button('land')}
                </div>
                <label className="row">
                  起飞高度
                  <input
                    type="number"
                    min="0.5"
                    max="10"
                    step="0.1"
                    value={height}
                    onChange={(e) => setHeight(e.target.value)}
                  />
                  m {button('takeoff')}
                </label>
              </>
            )}
            {message && (
              <p role="status" className="amber">
                {message}
              </p>
            )}
          </section>
          <section>
            <div className="row spread">
              <b>本机紧急控制</b>
              <button
                className="hold"
                disabled={!a.agent_online || a.conflict}
                onClick={() => emergency('hold')}
              >
                紧急悬停
              </button>
              <Land
                key={a.agent_id + a.context_epoch + run}
                disabled={!a.agent_online || a.conflict}
                onConfirmStart={stop}
                send={() => emergency('land')}
              />
            </div>
            <small>紧急操作可能终止整项主任务。LAND 需再次点击。</small>
          </section>
          <section>
            <div className="row spread">
              <b>双摇杆 · 键盘</b>
              {streaming ? (
                <button className="hold" onClick={stop}>
                  退出并悬停
                </button>
              ) : (
                <button
                  disabled={!canDrive}
                  onClick={() => {
                    setConfirm(undefined)
                    start()
                  }}
                >
                  启用摇杆
                </button>
              )}
            </div>
            {!capable ? (
              <small>设备未提供速度控制能力</small>
            ) : streaming ? (
              offboard ? (
                <FlightSticks axes={axes} />
              ) : (
                <p className="amber">正在发送零速，等待 OFFBOARD 确认…</p>
              )
            ) : (
              <small>
                {run && !supported
                  ? '地面站版本不支持摇杆，请重启后端'
                  : '起飞稳定后启用，切换窗口将退出并请求悬停。'}
              </small>
            )}
            <small className="stick-limits">水平 1 m/s　升降 0.5 m/s　偏航 0.5 rad/s</small>
          </section>
          <details>
            <summary>FlightHealth · 飞行状态</summary>
            <FlightHealth a={a} />
          </details>
        </>
      )}
      <section aria-live="polite">
        <h3>本次指令记录 {busy ? ' · 等待确认' : ''}</h3>
        {!history.length && <small>暂无指令</small>}
        {history.map((item) => (
          <article key={item.cmd_id}>
            <div className="row spread">
              <b>
                {actions[item.action]}
                {item.alt_rel_m && ' ' + item.alt_rel_m + ' m'}
              </b>
              <span className={item.status === 'SUCCEEDED' ? 'good' : 'amber'}>
                {labels[item.outcome] ?? item.outcome} {item.status && ' · ' + labels[item.status]}
              </span>
            </div>
            <small>
              {item.cmd_id} {item.error_code} {item.message}
            </small>
          </article>
        ))}
      </section>
    </aside>
  )
}
