import type { MapSceneSnapshot, PointENU, MapOrigin } from './types'

export const mapColors = {
  dark: {
    bg: '#0e1015',
    grid: '#1e2433',
    axis: '#334155',
    coordinate: '#94a3b8',
    plate: '#181c25',
    border: 'rgba(148,163,184,0.35)',
    text: '#f1f5f9',
    accent: '#3b82f6',
    cyan: '#22d3ee',
    green: '#22c55e',
    amber: '#f59e0b',
  },
  light: {
    bg: '#f1f5f9',
    grid: '#cbd5e1',
    axis: '#64748b',
    coordinate: '#475569',
    plate: '#ffffff',
    border: '#cbd5e1',
    text: '#0f172a',
    accent: '#2563eb',
    cyan: '#0891b2',
    green: '#16a34a',
    amber: '#d97706',
  },
}
export const DEFAULT_ORIGIN: MapOrigin = { lon: 118.789846, lat: 31.938635, alt_amsl: 0 }
export const originOf = (scene?: MapSceneSnapshot) => scene?.origin ?? DEFAULT_ORIGIN
export const DRONE_FOOTPRINT_M = 0.3
export const ground = { grid: 0.03, footprint: 0.16 }
export const siteGrid = () => ({ step: 2, left: -100, right: 100, bottom: -100, top: 100 })
export const boundsPoints = (scene: MapSceneSnapshot) => [
  ...scene.drones.map((d) => d.pose),
  ...scene.overlays.flatMap((o) => o.points),
]

type Shape = {
  key: string
  points: PointENU[]
  color: string
  label?: string
  polygon?: boolean
  dash?: boolean
}

export function sceneShapes(scene: MapSceneSnapshot) {
  const shapes: Shape[] = scene.overlays.map((item) => ({
    ...item,
    polygon: item.type === 'polygon',
    points: item.points.map((p) => ({ ...p, z: 0.08 })),
  }))
  scene.links.forEach(({ from, to }, i) =>
    shapes.push({
      key: 'link' + i,
      points: [from, to],
      color: mapColors[scene.theme].accent,
      dash: true,
    }),
  )
  for (const [id, points] of Object.entries(scene.tracks)) {
    if (points.length > 1) shapes.push({ key: 'track-' + id, points, color: mapColors[scene.theme].cyan })
  }
  if (scene.draft.length)
    shapes.push({
      key: 'draft',
      points: scene.draft.map((p) => ({ ...p, z: 0.18 })),
      color: mapColors[scene.theme].cyan,
      dash: true,
    })
  return shapes
}
export function scaleInfo(metersPerPixel: number) {
  const power = 10 ** Math.floor(Math.log10(Math.max(metersPerPixel * 95, 0.001)))
  const distance = ([5, 2, 1].find((value) => value * power <= metersPerPixel * 110) ?? 1) * power
  return {
    scalePx: Math.min(140, distance / metersPerPixel),
    scaleLabel: distance >= 1000 ? distance / 1000 + ' km' : Number(distance.toPrecision(3)) + ' m',
  }
}
