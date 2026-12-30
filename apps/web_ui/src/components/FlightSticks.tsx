import { useEffect, useRef, useState, type PointerEvent, type MutableRefObject } from 'react'

export const neutral = { forward: 0, left: 0, up: 0, yaw: 0 }
export type Axes = typeof neutral
type Point = { x: number; y: number }

function Pad({
  label,
  keys,
  value,
  change,
}: {
  label: string
  keys: string
  value: Point
  change: (point: Point) => void
}) {
  const pointer = useRef<number | null>(null)
  function drag(e: PointerEvent<HTMLDivElement>) {
    if (pointer.current !== e.pointerId) return
    const rect = e.currentTarget.getBoundingClientRect()
    if ((e.pointerType === 'mouse' && (e.buttons & 1) === 0) || rect.width <= 0 || rect.height <= 0)
      return release(e)
    const x = (e.clientX - rect.left - rect.width / 2) / (rect.width * 0.37)
    const y = (e.clientY - rect.top - rect.height / 2) / (rect.height * 0.37)
    const length = Math.hypot(x, y)
    const scale = Math.max(1, length)
    change(length < 0.08 ? { x: 0, y: 0 } : { x: x / scale, y: y / scale })
  }
  function release(e: PointerEvent<HTMLDivElement>) {
    if (pointer.current !== e.pointerId) return
    pointer.current = null
    change({ x: 0, y: 0 })
  }
  return (
    <div>
      <b>{label}</b>
      <div
        className="stick-pad"
        aria-label={label}
        onPointerDown={(e) => {
          if (pointer.current !== null || e.button !== 0) return
          e.preventDefault()
          pointer.current = e.pointerId
          try {
            e.currentTarget.setPointerCapture(e.pointerId)
          } catch {
            return release(e)
          }
          drag(e)
        }}
        onPointerMove={drag}
        onPointerUp={release}
        onLostPointerCapture={release}
        onPointerCancel={release}
        onContextMenu={(e) => e.preventDefault()}
      >
        <i style={{ left: 50 + value.x * 37 + '%', top: 50 + value.y * 37 + '%' }} />
      </div>
      <small>{keys}</small>
    </div>
  )
}

const codes = ['KeyW', 'KeyS', 'KeyA', 'KeyD', 'KeyQ', 'KeyE', 'KeyR', 'KeyF']
export default function FlightSticks({ axes }: { axes: MutableRefObject<Axes> }) {
  const [value, show] = useState(neutral)
  const pressed = useRef(new Set<string>())
  const touch = useRef(neutral)
  function update() {
    const keys = pressed.current
    function axis(positive: string, negative: string, pad: number) {
      return keys.has(positive) || keys.has(negative)
        ? Number(keys.has(positive)) - Number(keys.has(negative))
        : pad
    }
    const p = touch.current
    axes.current = {
      forward: axis('KeyW', 'KeyS', p.forward),
      left: axis('KeyA', 'KeyD', p.left),
      up: axis('KeyR', 'KeyF', p.up),
      yaw: axis('KeyQ', 'KeyE', p.yaw),
    }
    show(axes.current)
  }
  useEffect(() => {
    function clearModified(e: KeyboardEvent) {
      if (!e.metaKey && !e.ctrlKey && !e.altKey && !['Meta', 'Control', 'Alt'].includes(e.key)) return false
      pressed.current.clear()
      touch.current = neutral
      update()
      return true
    }
    function down(e: KeyboardEvent) {
      if (clearModified(e)) return
      if (
        !codes.includes(e.code) ||
        e.isComposing ||
        (e.target instanceof HTMLElement &&
          e.target.closest('input,textarea,select,[contenteditable=true],[role=dialog]'))
      )
        return
      e.preventDefault()
      if (e.repeat) return
      pressed.current.add(e.code)
      update()
    }
    function up(e: KeyboardEvent) {
      if (!clearModified(e) && pressed.current.delete(e.code)) update()
    }
    window.addEventListener('keydown', down, true)
    window.addEventListener('keyup', up, true)
    return () => {
      window.removeEventListener('keydown', down, true)
      window.removeEventListener('keyup', up, true)
      axes.current = neutral
    }
  }, [])
  return (
    <>
      <div className="sticks">
        <Pad
          label="升降 · 偏航"
          keys="R / F 升降　Q / E 左右转"
          value={{ x: -value.yaw, y: -value.up }}
          change={({ x, y }) => {
            touch.current = { ...touch.current, yaw: -x, up: -y }
            update()
          }}
        />
        <Pad
          label="前后 · 横移"
          keys="W / S 前后　A / D 左右"
          value={{ x: -value.left, y: -value.forward }}
          change={({ x, y }) => {
            touch.current = { ...touch.current, left: -x, forward: -y }
            update()
          }}
        />
      </div>
      <small>机头方向为前 · 松开回中 · 空格退出并悬停</small>
    </>
  )
}
