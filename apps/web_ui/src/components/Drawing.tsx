import { useState } from 'react'
import { drawingMetrics } from '../utils/geo'
import type { Geometry, MapDraft, PointENU } from '../map/types'

export function useDrawing() {
  const [draft, set] = useState<MapDraft | null>(null)
  const [saved, save] = useState<MapDraft | null>(null)
  const [cursor, move] = useState<PointENU>()
  const begin = (type: Geometry) => {
    set({ type, points: [] })
    move(undefined)
  }
  function add(point: PointENU) {
    set((d) => {
      if (!d) return null
      const last = d.points.at(-1)
      if (last && Math.hypot(point.x - last.x, point.y - last.y) < 0.01) return d
      return { ...d, points: d.type === 'point' ? [point] : [...d.points, point] }
    })
    move(undefined)
  }
  const points = draft?.points ?? []
  const polygon = draft?.type === 'polygon'
  const preview = cursor && points.length && draft?.type !== 'point' ? [...points, cursor] : points
  const metrics = drawingMetrics(polygon && preview.length > 2 ? [...preview, preview[0]] : preview)
  const valid =
    draft &&
    points.length >= { point: 1, polyline: 2, polygon: 3 }[draft.type] &&
    (!polygon || drawingMetrics(points).area > 0)
  function finish() {
    if (!draft || !valid) return false
    const [first] = points,
      last = points.at(-1)!
    save(polygon && first.x === last.x && first.y === last.y ? { ...draft, points: points.slice(0, -1) } : draft)
    set(null)
    return true
  }
  return {
    draft,
    saved,save,
    begin,
    add,
    move,
    finish,
    cancel: () => set(null),
    valid,
    metrics,
    preview: draft && { ...draft, points: preview },
    undo: () => {
      if (draft) set({ ...draft, points: points.slice(0, -1) })
      move(undefined)
    },
  }
}

export function Drawing({
  d,
  finish,
  cancel,
}: {
  d: ReturnType<typeof useDrawing>
  finish: () => void
  cancel: () => void
}) {
  return (
    <div className="glass row drawing">
      <select value={d.draft?.type} onChange={(e) => d.begin(e.target.value as Geometry)}>
        <option value="point">点</option>
        <option value="polyline">折线</option>
        <option value="polygon">多边形</option>
      </select>
      {d.draft?.points.length} 顶点 · {d.metrics.length.toFixed(1)} m
      {d.draft?.type === 'polygon' && ' · ' + d.metrics.area.toFixed(1) + ' m²'}
      <button onClick={d.undo}>撤销</button>
      <button onClick={cancel}>退出 Esc</button>
      <button className="primary" onClick={finish} disabled={!d.valid}>
        完成 ↵
      </button>
    </div>
  )
}
