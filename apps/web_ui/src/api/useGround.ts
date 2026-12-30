import { useEffect, useMemo, useRef, useState } from 'react'
import {
  client,
  GroundError,
  eventAgent,
  type Agent,
  type LogEvent,
  type Ack,
  type Catalog,
  type Config,
  type Sample,
  type Scope,
  type Snapshot,
} from './client'
import { poseOf } from '../map/adaptScene'
import type { PointENU } from '../map/types'

const empty: Snapshot = { agents: {}, current_main_run: null, active_services: {}, recent_events: [] }
type Batch = Record<
  string,
  Pick<Agent, 'agent_online' | 'device_connected' | 'telemetry_freshness' | 'control_state' | 'rtt_ms'> &
    Sample
>
function timeout(e: LogEvent) {
  return (
    e.code === 'EMERGENCY_TIMEOUT' ||
    e.code === 'TIMEOUT_UNKNOWN' ||
    (typeof e.detail === 'object' && [e.detail?.outcome, e.detail?.status].includes('TIMEOUT_UNKNOWN'))
  )
}
function validTelemetry(t: Batch[string]) {
  if (
    !t ||
    typeof t.agent_online !== 'boolean' ||
    typeof t.device_connected !== 'boolean' ||
    !['IDLE', 'ACTIVE', 'HOLDING', 'DETACHED'].includes(t.control_state) ||
    !['FRESH', 'STALE'].includes(t.telemetry_freshness) ||
    !(t.rtt_ms === null || Number.isFinite(t.rtt_ms))
  )
    return false
  if (t.session_id === null) return t.sample_seq === null && t.telemetry_freshness === 'STALE'
  return (
    typeof t.session_id === 'string' &&
    Number.isSafeInteger(t.sample_seq) &&
    t.sample_seq > 0 &&
    Number.isFinite(t.rel_alt_m) &&
    typeof t.armed === 'boolean' &&
    typeof t.in_air === 'boolean' &&
    typeof t.rc_override === 'boolean' &&
    (t.battery_percent === null || Number.isFinite(t.battery_percent))
  )
}
function parseFrame(raw: string) {
  const frame = JSON.parse(raw)
  const { type, data, ts_ms } = frame
  if (
    Object.keys(frame).length !== 3 ||
    !Number.isSafeInteger(ts_ms) ||
    !data ||
    typeof data !== 'object' ||
    Array.isArray(data)
  )
    throw new Error('无效的 UI 帧')
  if (
    type === 'ui.snapshot' &&
    data.agents &&
    !Array.isArray(data.agents) &&
    'current_main_run' in data &&
    data.active_services &&
    Array.isArray(data.recent_events)
  )
    return { type: 'ui.snapshot', data: data as Snapshot } as const
  if (type === 'ui.telemetry_batch' && Object.values<Batch[string]>(data).every(validTelemetry))
    return { type: 'ui.telemetry_batch', data: data as Batch } as const
  if (
    type === 'ui.event' &&
    typeof data.event_id === 'string' &&
    typeof data.source === 'string' &&
    Number.isSafeInteger(data.timestamp_ms) &&
    typeof data.title === 'string' &&
    ['INFO', 'WARN', 'ERROR', 'CRITICAL'].includes(data.severity) &&
    ['string', 'number'].includes(typeof data.code)
  )
    return { type: 'ui.event', data: data as LogEvent } as const
  throw new Error('未知或不完整的 UI 消息')
}

export function useGround(config: Config) {
  const api = useMemo(() => client(config), [config])
  const [state, setState] = useState(empty)
  const [packages, setPackages] = useState<Catalog[]>([])
  const [connection, setConnection] = useState('连接中')
  const [notice, notify] = useState('')
  const [warning, warn] = useState<string[]>([])
  const [revision, refresh] = useState(0)
  const tracks = useRef<Record<string, PointENU[]>>({})
  const reload = useRef<() => Promise<void>>(async () => {})
  const ready = connection === '实时在线'

  useEffect(() => {
    let disposed = false,
      attempt = 0,
      sequence = 0
    let retry: number, debounce: number, poll: number
    let socket: WebSocket
    async function sync() {
      const current = ++sequence
      try {
        const data = await api.state()
        if (current !== sequence || disposed) return
        for (const id of Object.keys(tracks.current)) {
          if (!data.agents[id]) delete tracks.current[id]
        }
        setState((previous) => {
          // REST 往返期间可能已有更新的遥测到达。
          for (const [id, a] of Object.entries(data.agents)) {
            const old = previous.agents[id]
            const t = old?.telemetry
            if (t && a.telemetry?.session_id === t.session_id && t.sample_seq > a.telemetry.sample_seq)
              Object.assign(a, { telemetry: t, rtt_ms: old.rtt_ms })
          }
          return data
        })
      } catch (error) {
        if (!disposed) notify(String(error))
      }
    }
    const sessions: Record<string, string> = {}
    function batch(data: Batch) {
      for (const [id, sample] of Object.entries(data)) {
        if (sessions[id] !== sample.session_id) delete tracks.current[id]
        sessions[id] = sample.session_id
        const point = poseOf(sample)
        if (!point) continue
        const path = (tracks.current[id] ??= [])
        const last = path.at(-1)
        if (last && last.x === point.x && last.y === point.y && last.z === point.z) continue
        path.push(point)
        if (path.length > 300) path.shift()
      }
      setState((prev) => {
        const agents = { ...prev.agents }
        for (const [id, row] of Object.entries(data)) {
          const agent = agents[id]
          if (!agent) continue
          const { agent_online, device_connected, telemetry_freshness, control_state, rtt_ms, ...sample } =
            row
          const old = agent.telemetry
          if (old && old.session_id === sample.session_id && old.sample_seq > sample.sample_seq) continue
          const telemetry = sample.session_id
            ? { ...(old?.session_id === sample.session_id ? old : null), ...sample }
            : null
          agents[id] = {
            ...agent,
            agent_online,
            device_connected,
            telemetry_freshness,
            control_state,
            rtt_ms,
            telemetry,
          }
        }
        return { ...prev, agents }
      })
    }
    function connect() {
      socket = new WebSocket(config.url.replace(/^http/, 'ws') + '/ws/ui')
      socket.onopen = () => socket.send(config.token)
      socket.onmessage = (event) => {
        if (disposed) return
        let frame
        try {
          frame = parseFrame(event.data)
        } catch (error) {
          notify(String(error))
          socket.close(4000, 'invalid UI frame')
          return
        }
        const { type: msg_type, data: payload } = frame
        if (msg_type === 'ui.snapshot') {
          attempt = 0
          setState({ ...payload, recent_events: payload.recent_events.slice(-500) })
          const alerts = payload.recent_events.filter(timeout).map(eventAgent)
          if (alerts.length) warn((prev) => [...new Set([...prev, ...alerts])])
          clearInterval(poll)
          setConnection('实时在线')
          api
            .packages()
            .then((data) => setPackages(data.package_catalog))
            .catch((e) => notify(String(e)))
          poll = window.setInterval(sync, 1500)
          reload.current = sync
        } else if (msg_type === 'ui.telemetry_batch') batch(payload)
        else if (msg_type === 'ui.event') {
          if (timeout(payload)) warn((prev) => [...new Set([...prev, eventAgent(payload)])])
          sequence++
          setState((prev) => ({ ...prev, recent_events: [...prev.recent_events, payload].slice(-500) }))
          clearTimeout(debounce)
          debounce = window.setTimeout(sync, 180)
        }
      }
      socket.onclose = (event) => {
        if (disposed) return
        sequence++
        reload.current = async () => {}
        clearInterval(poll)
        clearTimeout(debounce)
        setConnection(event.code === 1008 ? '鉴权失败' : '断线重连')
        setState((prev) => ({
          ...prev,
          agents: Object.fromEntries(
            Object.entries(prev.agents).map(([id, a]) => [
              id,
              { ...a, agent_online: false, telemetry_freshness: 'STALE' },
            ]),
          ),
        }))
        retry = window.setTimeout(connect, Math.min(15000, 500 * 2 ** attempt++))
      }
    }
    connect()
    return () => {
      disposed = true
      clearTimeout(retry)
      clearTimeout(debounce)
      clearInterval(poll)
      socket.close()
    }
  }, [api, config])
  async function perform(job: Promise<Ack>, id = '') {
    try {
      const reply = await job
      const status = reply.outcome ?? reply.status
      if (status === 'TIMEOUT_UNKNOWN') warn((prev) => [...new Set([...prev, id])])
      if (reply.status === 'FAILED') throw new Error('任务或服务启动失败，请查看执行看板和事件日志')
      if (reply.error_code || ['NOT_SENT', 'REJECTED', 'TIMEOUT_UNKNOWN'].includes(status ?? '')) {
        throw new Error([status, reply.error_code, reply.message].filter(Boolean).join(' · '))
      }
      return true
    } catch (error) {
      const primitiveBusy = error instanceof GroundError && error.body.error_code === 5001 &&
        error.path.endsWith('/primitives')
      notify(id + ' ' + (primitiveBusy ? '5001 · 请在任务结束且设备落地后切换原语' : String(error)))
      return false
    } finally {
      await reload.current()
      refresh((v) => v + 1)
    }
  }
  const run = state.current_main_run
  const emergency = (id: string, action: 'hold' | 'land', scope: Scope = 'DEVICE') =>
    perform(api.emergency(id, action, scope, scope === 'TASK' ? run?.run_id : undefined), id)
  const resume = (id: string) => perform(api.resume(id, run?.run_id), id)
  return {
    api,
    url: config.url,
    state,
    run,
    agents: Object.values(state.agents),
    packages,
    tracks: tracks.current,
    connection,
    ready,
    notice,
    notify,
    warning,
    clearWarning: () => warn([]),
    revision,
    perform,
    emergency,
    resume,
  }
}
export type Ground = ReturnType<typeof useGround>
