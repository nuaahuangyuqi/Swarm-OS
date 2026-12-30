import { phrase, type Sample, type Snapshot } from '../api/client'
import { llaToEnu } from '../utils/geo'
import { DEFAULT_ORIGIN, mapColors } from './scene'
import type { MapDraft, MapOverlayItem, MapSceneSnapshot, PointENU } from './types'

export function poseOf(sample?: Sample | null): PointENU | undefined {
  const p = sample?.enu_pose
  if (p && sample && p.x_e_m != null && p.y_n_m != null)
    return { x: p.x_e_m, y: p.y_n_m, z: p.z_up_m ?? sample.z_up_m ?? sample.rel_alt_m, yaw: p.yaw_rad }
}

export function adaptScene(
  state: Snapshot,
  tracks: MapSceneSnapshot['tracks'],
  selected: string | null,
  followDroneId: string | null,
  theme: MapSceneSnapshot['theme'],
  draft: MapDraft | null,
  saved: MapDraft | null,
  members: string[],
): MapSceneSnapshot {
  const run = state.current_main_run
  const geo = run?.enu_origin
  const origin = geo ? { lat: geo.lat_deg, lon: geo.lon_deg, alt_amsl: geo.alt_amsl_m ?? 0 } : DEFAULT_ORIGIN
  const drones = Object.values(state.agents).flatMap((a) => {
    const pose = poseOf(a.telemetry)
    const power = a.telemetry?.battery_percent
    return pose && a.telemetry
      ? [
          {
            pose,
            sessionId: a.telemetry.session_id,
            sampleSeq: a.telemetry.sample_seq,
            drone_id: a.agent_id,
            status: a.agent_online ? a.control_state : 'OFFLINE',
            label: [a.agent_id, power == null ? '—' : Math.round(power) + '%', phrase(a)].join(' · '),
          },
        ]
      : []
  })
  const overlays: MapOverlayItem[] = []
  function convert(data: NonNullable<typeof run>['inputs']['spatial']) {
    return data.frame === 'LOCAL_ENU'
      ? data.points.map((p) => ({ x: p.x_e_m, y: p.y_n_m, z: 0 }))
      : data.points.map((p) => llaToEnu(origin, p.lat_deg, p.lon_deg))
  }
  const spatial = run?.inputs.spatial
  if (spatial && spatial.type !== 'none')
    overlays.push({
      key: 'mission',
      type: spatial.type,
      points: convert(spatial),
      label: '任务区域',
      color: mapColors[theme].green,
    })
  if (run) {
    // 汇总结果可能同时出现在 node_results。
    const results = { ...run.node_results }
    if (run.result) results[run.result.reported_by] = run.result
    for (const [host, result] of Object.entries(results))
      for (const item of result.overlays) {
        const color = item.style?.color
        overlays.push({
          key: host + ':' + item.overlay_id,
          label: item.label,
          type: item.geometry_type,
          points: convert({ ...item, type: item.geometry_type }),
          color: color && /^#[\da-f]{6}$/i.test(color) ? color : mapColors[theme].amber,
        })
      }
  }
  if (saved && !draft)
    overlays.push({ ...saved, key: 'saved', label: '本地标绘', color: mapColors[theme].accent })
  const group = drones.filter((d) => members.includes(d.drone_id) && d.status !== 'OFFLINE')
  const links = group.slice(1).map((d) => ({ from: group[0].pose, to: d.pose }))
  return {
    origin,
    drones,
    overlays,
    tracks,
    links,
    theme,
    followDroneId,
    selection: { kind: selected ? 'drone' : 'none', id: selected },
    tool: draft?.type ?? 'select',
    draft: draft?.points ?? [],
  }
}
