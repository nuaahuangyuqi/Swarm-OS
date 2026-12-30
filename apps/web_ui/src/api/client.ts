import { readSetting } from '../utils/storage'
import type { Geometry } from '../map/types'

export type Config = { url: string; token: string }
export function groundUrl(value: string) {
  try {
    if (!/^https?:\/\/[^\s\\/?#]+\/?$/i.test(value)) return undefined
    const url = new URL(value)
    if (!url.username && !url.password && !url.hostname.includes('%')) return url
  } catch {
    return undefined
  }
}

const savedUrl = readSetting('ground_url')
const origin = groundUrl(savedUrl || '')?.origin
// 地址损坏时，不能把原站凭据发送到回退地址。
export const defaults = {
  url: origin ?? 'http://127.0.0.1:8765',
  token: (origin && readSetting('operator_token')) || 'replace-with-operator-token',
}
export type Sample = {
  session_id: string
  sample_seq: number
  rel_alt_m: number
  battery_percent: number | null
  enu_pose: { x_e_m: number; y_n_m: number; z_up_m?: number; yaw_rad?: number } | null
  z_up_m: number | null
  rc_override: boolean
  armed: boolean
  in_air: boolean
  flight_mode: string
  flight_health?: {
    flight_phase: string | null
    landed: boolean | null
    offboard: boolean | null
    armable: boolean | null
    failsafe: boolean | null
    local_position_ok: boolean | null
    global_position_ok: boolean | null
    home_position_ok: boolean | null
  } | null
}
type Package = { package_id: string; version: string; kind: 'main_task' | 'service' | 'primitive' }
export type Installed = Package & {
  manifest_hash: string
  component_hashes: Record<string, string>
  components: string[]
  provided_capabilities: string[]
  active_as_primitive: boolean
}
export type Catalog = Omit<Installed, 'active_as_primitive'> & {
  name: string
  decision_mode: string | null
  spatial_type: Geometry | 'none'
  default_params: Record<string, unknown>
  required_capabilities: string[]
}
export type DeviceMetadata = {
  device_id?: string | null
  device_type?: string
  source_type?: 'sim' | 'real'
}
export type DeviceUpdate = DeviceMetadata & { device_token?: string }
export type Agent = DeviceMetadata & {
  agent_id: string
  adapter_type?: string
  agent_online: boolean
  device_connected: boolean
  telemetry: Sample | null
  telemetry_freshness: string
  control_state: 'IDLE' | 'ACTIVE' | 'HOLDING' | 'DETACHED'
  context_epoch: number
  reconciling: boolean
  conflict: boolean
  rtt_ms: number | null
  installed_packages: Installed[]
  effective_capabilities: string[]
}
export type Geo = { lat_deg: number; lon_deg: number; alt_amsl_m?: number | null }
type Points =
  { frame: 'LOCAL_ENU'; points: { x_e_m: number; y_n_m: number }[] } | { frame: 'WGS84'; points: Geo[] }
type Spatial = Points & { type: Geometry | 'none' }
export type Start = {
  package_id: string
  version: string
  participants: string[]
  inputs: { spatial: Spatial; params: Record<string, unknown> }
  enu_origin?: Geo
}
type Result = {
  business_success: boolean | null
  summary: string
  reported_by: string
  metrics: Record<string, unknown>
  overlays: (Points & {
    overlay_id: string
    geometry_type: Geometry
    label: string
    style?: { color?: string }
  })[]
}
export type Run = {
  run_id: string
  package_id: string
  status: string
  instances: Record<string, { status: string; message?: string }>
  participants: Record<string, { status: string }>
  inputs: { spatial: Spatial }
  enu_origin: Geo | null
  result: Result | null
  node_results: Record<string, Result>
}
export type LogEvent = {
  timestamp_ms: number
  code: string | number
  event_id: string
  severity: string
  title: string
  source: string
  detail?: string | Record<string, unknown> | null
}
export function eventAgent(e: LogEvent) {
  const id = typeof e.detail === 'object' && e.detail?.agent_id
  return typeof id === 'string' ? id : e.source
}
export type Snapshot = {
  agents: Record<string, Agent>
  current_main_run: Run | null
  active_services: Record<string, Run>
  recent_events: LogEvent[]
}
export type Primitive = { package_id: string; version: string; capability: string }
export type Suggestion = {
  package_id: string
  version: string
  agent_id: string
  action_type: 'start_service' | 'activate_primitive'
}
export type Check = {
  ok: boolean
  error_code?: number
  message?: string
  missing_capabilities?: { agent_id: string; capability: string }[]
  suggested_actions?: Suggestion[]
  agent_id?: string
}
export type Ack = { outcome?: string; status?: string; error_code?: number; message?: string }
export type Scope = 'DEVICE' | 'TASK'
export class GroundError extends Error {
  constructor(readonly body: Check, readonly path = '') {
    super([body.error_code, body.agent_id, body.message].filter(Boolean).join(' · '))
  }
}

// 适配器、连接地址等仅供本地 YAML 预览，不能随表单提交给 Ground。
function deviceFields({ device_id, device_type, source_type, device_token }: DeviceUpdate) {
  return { device_id, device_type, source_type, device_token }
}

export function client({ url, token }: Config) {
  async function request<T>(
    path: string,
    body?: unknown,
    method = body === undefined ? 'GET' : 'POST',
  ): Promise<T> {
    const res = await fetch(url + '/api/' + path, {
      method,
      headers: { Authorization: 'Bearer ' + token, 'Content-Type': 'application/json' },
      body: JSON.stringify(body),
    })
    const data = await res.json()
    if (!res.ok) throw new GroundError({ ...data, ok: false, agent_id: data.detail?.agent_id }, path)
    return data
  }
  const agent = (id: string, path: string, body = {}) =>
    request<Ack>('agents/' + encodeURIComponent(id) + '/' + path, body)
  return {
    register: (body: DeviceMetadata & { agent_id: string; device_token: string }) =>
      request<Ack>('devices', { agent_id: body.agent_id, ...deviceFields(body) }),
    update: (id: string, body: DeviceUpdate) =>
      request<Ack>('devices/' + encodeURIComponent(id), deviceFields(body), 'PUT'),
    disconnect: (id: string) => request<Ack>('devices/' + encodeURIComponent(id) + '/disconnect', {}),
    remove: (id: string) => request<Ack>('devices/' + encodeURIComponent(id), undefined, 'DELETE'),
    state: () => request<Snapshot>('state'),
    packages: () =>
      request<{
        ground_packages: Installed[]
        agent_packages: Record<string, Installed[]>
        package_catalog: Catalog[]
      }>('packages'),
    preflight: (body: Start) => request<Check>('runs/preflight', body),
    start: (body: Start) => request<Run>('runs', body),
    stop: (id: string) => request<Run>('runs/' + encodeURIComponent(id) + '/stop', {}),
    emergency: (id: string, action: 'hold' | 'land', scope: Scope, run_id?: string) =>
      agent(id, 'emergency', { action, scope, ...(scope === 'TASK' ? { target_run_id: run_id } : {}) }),
    resume: (id: string, run_id?: string) => agent(id, 'resume', { run_id }),
    primitive: (id: string, p: Primitive, enabled: boolean) =>
      agent(id, 'primitives', {
        package_id: p.package_id,
        version: p.version,
        capability: p.capability,
        enabled,
      }),
    clear: (id: string) => agent(id, 'clear-conflict'),
  }
}
export const running = (run: Run | null) => !!run && ['STARTING', 'RUNNING', 'STOPPING'].includes(run.status)
export const eligible = (a: Agent) =>
  a.agent_online &&
  a.device_connected &&
  !a.conflict &&
  !a.reconciling &&
  a.telemetry_freshness === 'FRESH' &&
  a.telemetry?.rc_override === false
export const canRestResume = (run: Run | null, a: Agent) =>
  eligible(a) &&
  a.control_state === 'HOLDING' &&
  run?.status === 'RUNNING' &&
  run.package_id !== 'pkg.builtin.manual_control' &&
  Boolean(run.participants[a.agent_id])

export function phrase(a: Agent) {
  if (!a.agent_online) return '离线'
  if (a.conflict) return '冲突'
  if (a.reconciling) return '清理中'
  if (!a.device_connected) return '断连'
  if (a.telemetry?.rc_override) return '遥控接管'
  if (a.telemetry_freshness !== 'FRESH') return '遥测过期'
  return { ACTIVE: '巡航', HOLDING: '悬停', DETACHED: '已撤权', IDLE: '待命' }[a.control_state]
}
export const fmt = (v?: number | null) => (v == null ? '—' : v.toFixed(1))
