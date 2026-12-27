import { useEffect, useMemo, useRef, useState } from 'react'
import { client, type Ack, type Catalog, type Config, type Sample, type Scope, type Snapshot } from './client'
import { poseOf } from '../map/adaptScene'
import type { PointENU } from '../map/types'

const empty: Snapshot = { agents: {}, current_main_run: null, active_services: {}, recent_events: [] }
type Batch = Record<string, { sample: Sample | null; rtt_ms: number | null }>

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
    function batch(data: Batch) {
      for (const [id, { sample }] of Object.entries(data)) {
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
        for (const [id, { sample, rtt_ms }] of Object.entries(data))
          if (agents[id]) agents[id] = { ...agents[id], telemetry: sample, rtt_ms }
        return { ...prev, agents }
      })
    }
    function connect() {
      socket = new WebSocket(config.url.replace(/^http/, 'ws') + '/ws/ui')
      socket.onopen = () => socket.send(config.token)
      socket.onmessage = (event) => {
        if (disposed) return
        const { msg_type, payload } = JSON.parse(event.data)
        if (msg_type === 'ui.snapshot') {
          attempt = 0
          setState(payload)
          setConnection('实时在线')
          api
            .packages()
            .then((data) => setPackages(data.packages))
            .catch((e) => notify(String(e)))
          poll = window.setInterval(sync, 1500)
          reload.current = sync
        } else if (msg_type === 'ui.telemetry_batch') batch(payload)
        else if (msg_type === 'ui.event') {
          if (payload.code === 'EMERGENCY_TIMEOUT' || payload.code === 'TIMEOUT_UNKNOWN')
            warn((prev) => [...new Set([...prev, payload.agent_id ?? 'Ground'])])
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
      if (reply.status === 'TIMEOUT_UNKNOWN') warn((prev) => [...new Set([...prev, id])])
      if (reply.status === 'FAILED') notify('任务或服务启动失败，请查看执行看板和事件日志')
      if (reply.error_code || ['NOT_SENT', 'REJECTED', 'TIMEOUT_UNKNOWN'].includes(reply.status ?? '')) {
        throw new Error(
          reply.error_code === 5001
            ? '5001 · 请在任务结束且设备落地后切换原语'
            : [reply.status, reply.error_code, reply.message].filter(Boolean).join(' · '),
        )
      }
      return true
    } catch (error) {
      notify(id + ' ' + String(error))
      return false
    } finally {
      await reload.current()
      refresh((v) => v + 1)
    }
  }
  const run = state.current_main_run
  const emergency = (id: string, action: 'hold' | 'land', scope: Scope = 'DEVICE') =>
    perform(api.emergency(id, action, scope, scope === 'TASK' ? run?.run_id : undefined), id)
  const resume = (id: string) => perform(api.resume(id), id)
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
