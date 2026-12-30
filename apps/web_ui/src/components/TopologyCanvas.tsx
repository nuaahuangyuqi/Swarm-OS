import { readSetting, saveSetting } from '../utils/storage'
import { useEffect, useLayoutEffect, useMemo, useRef, useState, type PointerEvent } from 'react'
import { groundUrl, fmt, phrase, type Agent } from '../api/client'
import type { Ground } from '../api/useGround'

type Point = { x: number; y: number }
type Item = { id: string; kind: 'Ground' | 'Agent' | 'Device' }
type Circle = Item & Point & { r: number; color: string; label: string }
type Positions = Record<string, Point>
type Props = {
  g: Ground
  target?: { id: string }
  edit: (a: Agent) => void
  disconnect: (id: string) => void
  back: (id?: string) => void
  full: boolean
  toggle: () => void
}

const adapterLabels: Record<string, string> = {
  sim: 'SIM',
  px4_bridge: 'PX4 Bridge',
  mavlink: 'PX4',
  tello: 'Tello',
  ros2: 'ROS2',
}

function layout(agents: Agent[]): Positions {
  const positions: Positions = { ground: { x: 0, y: 0 } }
  const n = agents.length
  agents.forEach((a, i) => {
    const angle =
      n === 1 ? Math.PI / 2 : n <= 4 ? 0.45 + (i * (Math.PI - 0.9)) / (n - 1) : (2 * Math.PI * i) / n
    const radius = Math.max(165, n * 25)
    positions[a.agent_id] = { x: 1.6 * radius * Math.cos(angle), y: radius * Math.sin(angle) }
  })
  return positions
}

function Details({ g, item }: { g: Ground; item: Item }) {
  const a = g.state.agents[item.id]
  if (item.kind === 'Ground')
    return (
      <>
        <b>Ground · {g.connection}</b>
        <small>{g.url}</small>
        {g.agents.filter((a) => a.agent_online).length} / {g.agents.length} 在线 ·{' '}
        {Object.keys(g.state.active_services).length} 个服务
      </>
    )
  if (!a) return null
  return (
    <>
      <b>
        {item.kind} · {item.kind === 'Device' ? a.device_id || '未上报' : item.id}
      </b>
      <small>
        {a.agent_id} · {a.adapter_type || '—'} / {a.source_type || '—'}　{a.device_type}
      </small>
      <div>
        {phrase(a)} · {a.control_state} · epoch {a.context_epoch}
      </div>
      <div>
        RTT {fmt(a.rtt_ms)} ms · {a.telemetry_freshness}
      </div>
      <div className={a.agent_online && !a.device_connected ? 'bad' : ''}>
        硬件 {a.device_id} · {!a.agent_online ? '未知' : a.device_connected ? '已连接' : '断连 E29'}
      </div>
    </>
  )
}

function makeBackground(el: HTMLCanvasElement, ratio: number, theme: string) {
  const layer = document.createElement('canvas')
  layer.width = el.width
  layer.height = el.height
  const ctx = layer.getContext('2d')!
  const style = getComputedStyle(el)
  const color = (key: string) => style.getPropertyValue('--' + key).trim()
  const colors = {
    bg: color('bg'), card: color('card'), text: color('text'), accent: color('accent'),
    red: color('red'), green: color('green'), muted: color('muted'), amber: color('amber'),
  }
  ctx.fillStyle = colors.bg
  ctx.fillRect(0, 0, layer.width, layer.height)
  ctx.scale(ratio, ratio)
  ctx.fillStyle = color('line')
  for (let x = 12; x < layer.width / ratio; x += 24)
    for (let y = 12; y < layer.height / ratio; y += 24) ctx.fillRect(x, y, 1.5, 1.5)
  return { layer, colors, theme, ratio }
}

export default function TopologyCanvas({ g, target, edit, disconnect, back, full, toggle }: Props) {
  const canvas = useRef<HTMLCanvasElement>(null)
  const background = useRef<ReturnType<typeof makeBackground>>()
  const url = useMemo(() => groundUrl(g.url), [g.url])
  const [size, resize] = useState({ w: 0, h: 0 })
  const storage = 'swarmos.topology.' + g.url
  // 只有人工拖动的世界坐标需要保存，遥测变化只触发重绘。
  const [manual, setManual] = useState<Positions>(() => {
    try {
      return JSON.parse(readSetting(storage) || '{}') ?? {}
    } catch {
      return {}
    }
  })
  const positions = { ...layout(g.agents), ...manual }
  const [camera, setCamera] = useState<{ center: Point; zoom: number }>()
  const [preview, setPreview] = useState(false)
  const [selected, select] = useState<Item>()
  const [hover, setHover] = useState<Item & Point>()
  const drag = useRef<{ start: Point; origin: Point; hit?: Circle; moved: boolean; latest?: Positions }>()
  const circles = useRef<Circle[]>([])
  const { w, h } = size
  const points = ['ground', ...g.agents.map((a) => a.agent_id)].map((id) => positions[id])
  const xs = points.map((p) => p.x),
    ys = points.map((p) => p.y)
  const left = Math.min(...xs) - 60,
    right = Math.max(...xs) + 60
  const top = Math.min(...ys) - 54,
    bottom = Math.max(...ys) + 86
  const fit = Math.max(0.15, Math.min(1.25, (w - 24) / (right - left), (h - 24) / (bottom - top)))
  const zoom = camera?.zoom ?? fit
  const center = camera?.center ?? { x: (left + right) / 2, y: (top + bottom) / 2 }
  const screen = (p: Point) => ({ x: w / 2 + (p.x - center.x) * zoom, y: h / 2 + (p.y - center.y) * zoom })

  useLayoutEffect(() => {
    const el = canvas.current!
    const measure = () => resize({ w: el.clientWidth, h: el.clientHeight })
    measure()
    const observer = new ResizeObserver(measure)
    observer.observe(el)
    return () => observer.disconnect()
  }, [full])
  useEffect(() => {
    if (!target || !positions[target.id]) return
    select({ id: target.id, kind: 'Agent' })
    setCamera({ center: positions[target.id], zoom: Math.max(0.9, zoom) })
    // 仅响应表格点击，避免下一帧遥测把用户拖走的视图拉回。
  }, [target])

  useLayoutEffect(() => {
    if (!w || !h) return
    const el = canvas.current!,
      ctx = el.getContext('2d')!
    const ratio = window.devicePixelRatio
    if (el.width !== Math.round(w * ratio) || el.height !== Math.round(h * ratio)) {
      el.width = Math.round(w * ratio)
      el.height = Math.round(h * ratio)
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0)
    const theme = el.closest('[data-theme]')?.getAttribute('data-theme') ?? ''
    const cached = background.current
    if (!cached || cached.theme !== theme || cached.ratio !== ratio ||
        cached.layer.width !== el.width || cached.layer.height !== el.height)
      background.current = makeBackground(el, ratio, theme)
    const { layer, colors } = background.current!
    const { bg, card, text, accent, red, green, muted, amber } = colors
    ctx.drawImage(layer, 0, 0, w, h)
    function line(a: Point, b: Point, ink: string, dash = false) {
      ctx.strokeStyle = ink
      ctx.lineWidth = 1.6
      ctx.setLineDash(dash ? [5, 5] : [])
      ctx.beginPath()
      ctx.moveTo(a.x, a.y)
      ctx.lineTo(b.x, b.y)
      ctx.stroke()
      ctx.setLineDash([])
    }
    function disk(p: Point, r: number, fill: string, stroke: string, width = 2) {
      ctx.beginPath()
      ctx.arc(p.x, p.y, r, 0, Math.PI * 2)
      ctx.fillStyle = fill
      ctx.fill()
      ctx.strokeStyle = stroke
      ctx.lineWidth = width
      ctx.stroke()
    }
    const hub = screen(positions.ground)
    const scale = Math.min(1.25, Math.max(0.5, zoom))
    const nodes: Circle[] = [
      { ...hub, id: 'ground', kind: 'Ground', r: 39 * scale, color: g.ready ? accent : red, label: 'Ground' },
    ]
    const peers = g.agents
      .filter((a) => a.agent_online && !a.conflict)
      .map((a) => screen(positions[a.agent_id]))
    if (preview) {
      for (let i = 0; i < peers.length; i++) {
        for (let j = i + 1; j < peers.length; j++) line(peers[i], peers[j], accent, true)
      }
    }
    ctx.textAlign = 'center'
    ctx.textBaseline = 'middle'
    for (const a of g.agents) {
      const id = a.agent_id,
        p = screen(positions[id])
      const device = { x: p.x, y: p.y + 54 * scale }
      const lost = !a.agent_online || a.conflict
      const state = lost
        ? red
        : a.control_state === 'HOLDING' ||
            a.reconciling ||
            a.telemetry_freshness !== 'FRESH' ||
            (a.rtt_ms ?? 0) > 30
          ? amber
          : green
      const hardware = !a.agent_online ? muted : a.device_connected ? green : red
      line(hub, p, state, lost)
      line(p, device, hardware, !a.device_connected || !a.agent_online)
      const label = a.conflict ? '冲突' : lost ? '离线' : fmt(a.rtt_ms) + ' ms'
      const mx = (hub.x + p.x) / 2,
        my = (hub.y + p.y) / 2
      ctx.font = '600 12px monospace'
      ctx.lineJoin = 'round'
      ctx.lineWidth = 5
      ctx.strokeStyle = bg
      ctx.strokeText(label, mx, my)
      ctx.fillStyle = lost ? red : muted
      ctx.fillText(label, mx, my)
      const adapter = a.adapter_type ?? ''
      nodes.push(
        { ...p, id, kind: 'Agent', r: 28 * scale, color: state, label: id.slice(4, 12) },
        {
          ...device,
          id,
          kind: 'Device',
          r: 9 * scale,
          color: hardware,
          label: adapterLabels[adapter] ?? adapter.toUpperCase(),
        },
      )
    }
    const port = url ? url.port || (url.protocol === 'https:' ? '443' : '80') : '—'
    for (const n of nodes) {
      const highlighted = [selected, hover].some((v) => v?.id === n.id && v.kind === n.kind)
      if (highlighted || n.kind === 'Ground') {
        ctx.save()
        ctx.shadowColor = accent
        ctx.shadowBlur = highlighted ? 14 : 24
        ctx.globalAlpha = highlighted ? 0.8 : 0.32
        disk(n, n.r + (highlighted ? 5 : 2), card, accent)
        ctx.restore()
      }
      disk(n, n.r, n.kind === 'Device' ? n.color : card, n.color)
      if (n.kind === 'Device') {
        ctx.fillStyle = muted
        ctx.font = '600 10px system-ui'
        ctx.fillText(n.label, n.x, n.y + n.r + 12, 54)
        continue
      }
      if (n.kind === 'Agent') disk({ x: n.x + n.r * 0.72, y: n.y - n.r * 0.72 }, 5, n.color, card)
      ctx.font = '600 ' + Math.max(10, 12 * scale) + 'px system-ui'
      ctx.fillStyle = text
      ctx.fillText(n.label, n.x, n.y - (n.kind === 'Ground' ? 6 : 0), n.r * 1.7)
      if (n.kind === 'Ground') {
        ctx.fillStyle = muted
        ctx.font = '11px monospace'
        ctx.fillText(':' + port, n.x, n.y + 10, n.r * 1.6)
      }
    }
    circles.current = nodes
  })

  function zoomBy(factor: number, x = w / 2, y = h / 2) {
    const next = Math.min(3, Math.max(0.15, zoom * factor))
    const delta = 1 / zoom - 1 / next
    setCamera({
      zoom: next,
      center: { x: center.x + (x - w / 2) * delta, y: center.y + (y - h / 2) * delta },
    })
    setHover(undefined)
  }
  function pointer(e: PointerEvent<HTMLCanvasElement>) {
    const { left, top } = e.currentTarget.getBoundingClientRect()
    const x = e.clientX - left,
      y = e.clientY - top
    const hit = [...circles.current].reverse().find((n) => Math.hypot(n.x - x, n.y - y) <= n.r + 3)
    return { x, y, hit }
  }
  const pinned = selected && g.state.agents[selected.id]
  return (
    <div className="topology">
      <div className="topo-caption">
        <div className="glass topo-title">
          <strong>节点拓扑网图</strong>
          <span className="muted">拖拽节点排布 · 拖拽空白平移 · 滚轮缩放</span>
        </div>
        <div className="glass legend">
          <span>
            <i className="good" />
            正常
          </span>
          <span>
            <i className="amber" />
            悬停 / 清理
          </span>
          <span>
            <i className="bad" />
            断连 / 冲突
          </span>
          <span>
            <i className="peer-line" />
            协同 / P2P
          </span>
        </div>
      </div>
      <div className="glass topo-tools">
        <button
          onClick={() => {
            setManual({})
            saveSetting(storage, null)
            setCamera(undefined)
          }}
        >
          自动排布
        </button>
        <button onClick={() => setCamera(undefined)}>居中</button>
        <button aria-pressed={preview} onClick={() => setPreview(!preview)}>
          P2P 预演
        </button>
        <button onClick={() => zoomBy(1 / 1.2)}>−</button>
        <button onClick={() => zoomBy(1.2)}>+</button>
        <span className="tool-divider" />
        <button className="expand" onClick={toggle}>
          {full ? '恢复分屏' : '全屏网图'}
        </button>
        {full && <button onClick={() => back()}>返回 3D 地图</button>}
      </div>
      <div className="graph">
        <canvas
          ref={canvas}
          aria-label="机群节点拓扑"
          onWheel={(e) =>
            zoomBy(e.deltaY < 0 ? 1.12 : 1 / 1.12, e.nativeEvent.offsetX, e.nativeEvent.offsetY)
          }
          onPointerDown={(e) => {
            if (e.button !== 0) return
            const { x, y, hit } = pointer(e)
            drag.current = { start: { x, y }, hit, origin: hit ? positions[hit.id] : center, moved: false }
            setHover(undefined)
            e.currentTarget.setPointerCapture(e.pointerId)
          }}
          onPointerMove={(e) => {
            const { x, y, hit } = pointer(e),
              d = drag.current
            if (!d) {
              setHover(hit ? { ...hit, x, y } : undefined)
              return
            }
            const dx = x - d.start.x,
              dy = y - d.start.y
            if (!d.moved && Math.hypot(dx, dy) < 3) return
            d.moved = true
            if (d.hit) {
              setCamera({ center, zoom })
              // 同一帧松手时 React 可能还没提交最后一次坐标更新。
              d.latest = { ...manual, [d.hit.id]: { x: d.origin.x + dx / zoom, y: d.origin.y + dy / zoom } }
              setManual(d.latest)
            } else setCamera({ zoom, center: { x: d.origin.x - dx / zoom, y: d.origin.y - dy / zoom } })
          }}
          onPointerUp={() => {
            const d = drag.current
            if (!d?.moved) select(d?.hit)
            else if (d.latest) saveSetting(storage, JSON.stringify(d.latest))
            drag.current = undefined
          }}
          onPointerCancel={() => {
            drag.current = undefined
          }}
          onPointerLeave={() => setHover(undefined)}
        />
        {hover && (
          <div
            className="glass diagnostic hover-card"
            style={{
              left: Math.max(4, Math.min(w - 250, hover.x + 16)),
              top: Math.max(4, Math.min(h - 162, hover.y + 16)),
            }}
          >
            <Details g={g} item={hover} />
          </div>
        )}
        {selected && (pinned || selected.kind === 'Ground') && (
          <div className="glass diagnostic pinned">
            <button className="dismiss" onClick={() => select(undefined)}>
              ×
            </button>
            <Details g={g} item={selected} />
            {pinned && (
              <div className="row">
                <button onClick={() => edit(pinned)}>编辑配置</button>
                <button onClick={() => back(pinned.agent_id)}>去 3D 地图</button>
                <button disabled={!pinned.agent_online} onClick={() => disconnect(pinned.agent_id)}>
                  断开
                </button>
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  )
}
