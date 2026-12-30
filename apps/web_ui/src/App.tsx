import { useEffect, useRef, useState } from 'react'
import { canRestResume, eligible, running, type Geo, type Config } from './api/client'
import { useGround } from './api/useGround'
import { adaptScene, poseOf } from './map/adaptScene'
import MapSurface, { makeRegistry } from './map/MapSurface'
import type { Basemap, CameraInfo, Geometry, ViewMode } from './map/types'
import TopBar from './components/TopBar'
import NetworkWorkspace from './components/NetworkWorkspace'
import FleetDock from './components/FleetDock'
import ManualControl from './components/ManualControl'
import AgentInspector from './components/AgentInspector'
import MissionDrawer from './components/MissionDrawer'
import ServicesDrawer from './components/ServicesDrawer'
import EventsDrawer from './components/EventsDrawer'
import { Drawing, useDrawing } from './components/Drawing'

import Assistant, { type Plan } from './components/Assistant'
import { patrolId } from './components/mission'
import DeviceModal from './components/DeviceModal'
import Deploy from './components/Deploy'

const panels = ['任务中心', '服务与算法包', '事件日志', '组网', '机载部署', 'AI 对话历史', '单机控制']
const railLabels = ['任务', '包库', '日志', '组网', '部署', 'AI', '单机']
const icons = [
  'M5 3l14 9-14 9z',
  'M12 2l9 5-9 5-9-5z M3 12l9 5 9-5 M3 17l9 5 9-5',
  'M3 12h4l3-8 4 16 3-8h4',
  'M10.8 7.2 6.2 15.8M13.2 7.2l4.6 8.6M7.5 18h9',
  'M4 14v6h16v-6M12 16V3m-6 6 6-6 6 6',
  'M12 2l3 7 7 3-7 3-3 7-3-7-7-3 7-3z',
  'M12 2v5m0 10v5M2 12h5m10 0h5M20 12a8 8 0 1 1-16 0 8 8 0 1 1 16 0M11 12h2',
]
export default function App({ config, connect }: { config: Config; connect: (c: Config) => void }) {
  const g = useGround(config),
    d = useDrawing()
  const [registry] = useState(makeRegistry)
  const [mode, setMode] = useState<ViewMode>('3d')
  const [base, setBase] = useState<Basemap>('dark-grid')
  const [theme, setTheme] = useState<'dark' | 'light'>('dark')
  const [camera, setCamera] = useState<CameraInfo>()
  const [drawer, open] = useState(-1)
  const manual = drawer === 6
  const [locked, lock] = useState(false)
  const stopManual = useRef<(() => void) | null>(null)
  const fullWorkspace = drawer === 3 || drawer === 4
  const [device, showDevice] = useState(false)
  const [deployId, setDeployId] = useState('')
  const [params, setParams] = useState<Record<string, unknown>>({})
  const [origin, setOrigin] = useState<Geo>()
  const [ai, setAi] = useState(false)
  const [board, setBoard] = useState(false)
  const [pkg, choose] = useState(patrolId)
  const [members, setMembers] = useState<string[]>([])
  const [selected, setSelected] = useState<string | null>(null)
  const [follow, setFollow] = useState<string | null>(null)
  const [menu, setMenu] = useState<{ id: string; x: number; y: number }>()
  const [palette, show] = useState(false)
  const [focus, setFocus] = useState(false)
  const [returnToTask, setReturn] = useState(false)
  const agents = g.state.agents
  const agent = selected ? agents[selected] : null
  const ids = members
  function setPkg(id: string) {
    choose(id)
    setParams({})
    setOrigin(undefined)
    setAi(false)
  }
  function preview(plan: Plan) {
    const task = g.packages.find((p) => p.package_id === plan.pkg && p.kind === 'main_task')
    if (!task) return g.notify('找不到对应任务包，请检查包库')
    setPkg(plan.pkg)
    setParams(plan.params)
    setMembers(plan.ids)
    d.save(plan.area ?? null)
    panel(0)
    setBoard(false)
    setAi(true)
    select(null)
    setFollow(null)
    requestAnimationFrame(() => registry.active?.fitScene())
  }
  function assistant(value: boolean) {
    if (value) {
      if (fullWorkspace) panel(-1)
      setFocus(false)
      setSelected(null)
    } else if (drawer === 5) open(-1)
    show(value)
  }
  function single(id: string) {
    panel(6, id)
  }
  function panel(i: number, targetId?: string) {
    if (locked) return g.notify('请先释放单机控制权')
    setFocus(false)
    open(i)
    setMenu(undefined)
    if (d.draft) d.cancel()
    show(i === 5)
    if (i === 6) {
      const id = targetId || agent?.agent_id || g.agents.find(eligible)?.agent_id || g.agents[0]?.agent_id
      if (id) select(id)
    } else if (i >= 3) {
      setSelected(null)
      setFollow(null)
    }
    if (i === 0) setBoard(running(g.run))
  }
  function toggle(id: string) {
    if (!ids.includes(id) && !eligible(agents[id])) return g.notify('该设备当前不可编队')
    setMembers(ids.includes(id) ? ids.filter((x) => x !== id) : [...ids, id])
  }
  function select(id: string | null) {
    if (locked) return
    setSelected(id)
    setMenu(undefined)
    setFollow(null)
    if (!id) return
    setFocus(false)
    const pose = poseOf(agents[id]?.telemetry)
    if (pose) registry.active?.flyTo(pose)
  }
  function fit() {
    setFollow(null)
    registry.active?.fitScene()
  }
  function draw(type: Geometry = 'polygon', mission = false) {
    show(false)
    setReturn(mission)
    d.begin(type)
    open(-1)
    setSelected(null)
    setFollow(null)
    setMenu(undefined)
  }
  function end(save: boolean) {
    if (save && !d.finish()) return
    d.cancel()
    if (returnToTask) {
      panel(0)
      setBoard(false)
    }
  }
  const switchMode = () => setMode(mode === '3d' ? '2d' : '3d')
  const toggleFocus = () => {
    if (fullWorkspace) open(-1)
    setFocus(!focus)
  }
  const keyHandler = useRef<(e: KeyboardEvent) => void>()
  keyHandler.current = (e) => {
    if (e.repeat || e.isComposing || document.querySelector('[role="dialog"]')) return
    if (manual) {
      if (e.key === 'Escape') panel(-1)
      return
    }
    if (e.key === 'Escape') {
      if (palette) assistant(false)
      else if (fullWorkspace) open(-1)
      else if (menu) setMenu(undefined)
      else if (d.draft) end(false)
      else if (focus) setFocus(false)
      else if (selected) select(null)
      else open(-1)
      return
    }
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') {
      e.preventDefault()
      if (!d.draft) assistant(!palette)
      return
    }
    if (
      e.metaKey ||
      e.ctrlKey ||
      (e.target as HTMLElement).matches('input:not([type=checkbox]),select,textarea')
    )
      return
    if (d.draft && e.key === 'Enter') {
      e.preventDefault()
      end(true)
      return
    }
    const index = Number(e.key) - 1
    if (index >= 0 && index < panels.length) panel(drawer === index ? -1 : index)
    else if (e.key.toLowerCase() === 'f') fit()
    else if (e.key === ' ' && !(e.target instanceof HTMLButtonElement)) {
      e.preventDefault()
      toggleFocus()
    }
  }
  useEffect(() => {
    const key = (e: KeyboardEvent) => keyHandler.current?.(e)
    window.addEventListener('keydown', key)
    return () => window.removeEventListener('keydown', key)
  }, [])
  const group = drawer === 0 && !board ? ids : running(g.run) ? Object.keys(g.run!.participants) : []
  // 编排时隐藏已结束任务的图层，避免将旧航线误认为本次草案。
  const composing = (drawer === 0 && !board) || !!d.draft
  const scene = adaptScene(
    manual || (composing && !running(g.run)) ? { ...g.state, current_main_run: null } : g.state,
    g.tracks,
    selected,
    follow,
    theme,
    d.preview,
    !manual && (composing || !g.run) ? d.saved : null,
    group,
  )
  if (ai && d.saved) {
    const layer = scene.overlays.find((o) => o.key === 'saved')
    if (layer) layer.label = 'AI 规划预览'
  }
  if (
    origin &&
    !running(g.run) &&
    ((drawer === 0 && !board) || (d.draft && returnToTask)) &&
    Number.isFinite(origin.lat_deg) &&
    Number.isFinite(origin.lon_deg) &&
    Math.abs(origin.lat_deg) <= 90 &&
    Math.abs(origin.lon_deg) <= 180
  )
    scene.origin = { lat: origin.lat_deg, lon: origin.lon_deg, alt_amsl: origin.alt_amsl_m ?? 0 }
  return (
    <main data-theme={theme}>
      <MapSurface
        registry={registry}
        engine={mode === '3d' ? 'cesium-3d' : 'flat-2d'}
        mode={mode}
        scene={scene}
        basemap={base}
        grid
        onFallback={() => {
          setMode('2d')
          g.notify('3D 不可用，已切换至离线 2D ENU')
        }}
        callbacks={{
          onCameraChange: setCamera,
          onCursorMove: (p) => {
            if (d.draft) d.move(p.enu)
          },
          onMapClick: (p) => {
            if (d.draft) d.add(p)
            setMenu(undefined)
          },
          onMapDblClick: () => {
            if (d.draft) end(true)
          },
          onSelectEntity: (_, id, shift) => {
            if (manual) return id && select(id)
            if (shift && id) {
              panel(0)
              setBoard(false)
              toggle(id)
            } else {
              if (fullWorkspace && id) open(-1)
              select(id)
            }
          },
          onContextMenu: (_, x, y, id) => setMenu(!manual && id ? { id, x, y } : undefined),
        }}
      />
      <TopBar
        g={g}
        locked={locked}
        stopManual={() => stopManual.current?.()}
        config={config}
        connect={locked ? () => g.notify('请先释放控制权') : connect}
        theme={theme}
        toggleTheme={() => setTheme(theme === 'dark' ? 'light' : 'dark')}
        mission={() => {
          panel(0)
          setBoard(!!g.run)
        }}
      />
      {!focus && (
        <>
          <nav aria-label="工作区">
            {panels.map((name, i) => (
              <button
                key={name}
                title={name + ' · ' + (i + 1)}
                aria-label={name}
                aria-pressed={drawer === i}
                onClick={() => panel(drawer === i ? -1 : i)}
              >
                <svg viewBox="0 0 24 24">
                  <path d={icons[i]} />
                  {i === 3 && (
                    <>
                      <circle cx="12" cy="5" r="2.5" />
                      <circle cx="5" cy="18" r="2.5" />
                      <circle cx="19" cy="18" r="2.5" />
                    </>
                  )}
                </svg>
                <span>{railLabels[i]}</span>
              </button>
            ))}
            <button
              aria-label="接入新设备"
              title="接入新设备"
              disabled={locked}
              onClick={() => {
                stopManual.current?.()
                showDevice(true)
              }}
            >
              ＋
            </button>
          </nav>
          {device && <DeviceModal g={g} close={() => showDevice(false)} />}
          {drawer === 4 && <Deploy g={g} initial={deployId} close={() => panel(-1)} />}
          {drawer === 3 && (
            <NetworkWorkspace
              g={g}
              single={single}
              deploy={(id) => {
                setDeployId(id)
                panel(4)
              }}
              back={(id) => {
                open(-1)
                if (id) select(id)
              }}
            />
          )}
          {drawer >= 0 && drawer < 3 && (
            <aside className="glass left">
              <h2>
                {panels[drawer]}
                <button onClick={() => open(-1)}>×</button>
              </h2>
              {drawer === 0 && (
                <MissionDrawer
                  {...{
                    g,
                    board,
                    setBoard,
                    ids,
                    toggle,
                    pkg,
                    setPkg,
                    params,
                    setParams,
                    origin,
                    setOrigin,
                    ai,
                  }}
                  save={(area) => {
                    d.save(area)
                    requestAnimationFrame(fit)
                  }}
                  saved={d.saved}
                  draw={(t) => draw(t, true)}
                />
              )}
              {drawer === 1 && <ServicesDrawer g={g} />}
              {drawer === 2 && (
                <EventsDrawer select={select} ids={Object.keys(agents)} events={g.state.recent_events} />
              )}
            </aside>
          )}
          {manual && (
            <ManualControl
              key={selected}
              {...{ g, config, agent, select, locked, lock, mode, switchMode, stopManual }}
              following={!!selected && selected === follow}
              follow={() => setFollow(follow ? null : selected)}
              close={() => panel(-1)}
            />
          )}
          {!manual && agent && (
            <aside className="glass right">
              <h2>
                {selected}
                <button onClick={() => select(null)}>×</button>
              </h2>
              <AgentInspector
                key={selected}
                g={g}
                a={agent}
                following={follow === selected}
                follow={() => setFollow(follow ? null : selected)}
                single={() => single(agent.agent_id)}
                compose={() => {
                  setMembers([agent.agent_id])
                  panel(0)
                  setBoard(false)
                }}
              />
            </aside>
          )}
          {!manual && !fullWorkspace && !agent && (
            <div className="maptools glass">
              {mode === '3d' && (
                <select
                  value={base}
                  aria-label="底图"
                  onChange={(e) => {
                    if (!import.meta.env.VITE_TIANDITU_TOKEN?.trim())
                      return g.notify('未配置 VITE_TIANDITU_TOKEN，继续使用离线 ENU 网格')
                    setBase(e.target.value as Basemap)
                  }}
                >
                  <option value="dark-grid">离线 ENU</option>
                  <option value="tianditu-img">天地图影像</option>
                  <option value="tianditu-vec">天地图矢量</option>
                </select>
              )}
              <button onClick={() => registry.active?.northUp()} title="指北">
                ↑ N
              </button>
              <button onClick={() => registry.active?.zoomIn()}>＋</button>
              <button onClick={() => registry.active?.zoomOut()}>−</button>
            </div>
          )}
          {!fullWorkspace && camera && (
            <div className="scale" style={{ width: camera.scalePx }}>
              {camera.scaleLabel}
            </div>
          )}
        </>
      )}
      {d.draft && <Drawing d={d} finish={() => end(true)} cancel={() => end(false)} />}
      {!manual && !fullWorkspace && (
        <FleetDock
          {...{ g, selected, select, mode, switchMode, fit, focus }}
          draw={() => draw()}
          palette={() => assistant(true)}
          toggle={toggleFocus}
        />
      )}
      {menu && (
        <div
          className="glass menu"
          style={{ left: Math.min(menu.x, innerWidth - 190), top: Math.min(menu.y, innerHeight - 240) }}
        >
          <b>{menu.id}</b>
          <button onClick={() => select(menu.id)}>单机检视</button>
          <button
            onClick={() => {
              select(menu.id)
              setFollow(menu.id)
            }}
          >
            视角跟随
          </button>
          <button
            className="hold"
            onClick={() => {
              g.emergency(menu.id, 'hold')
              setMenu(undefined)
            }}
          >
            HOLD
          </button>
          {agents[menu.id] && canRestResume(g.run, agents[menu.id]) && (
            <button
              onClick={() => {
                g.resume(menu.id)
                setMenu(undefined)
              }}
            >
              Resume
            </button>
          )}
        </div>
      )}
      <Assistant
        history={drawer === 5}
        hidden={manual || fullWorkspace || focus || !!d.draft}
        expanded={palette}
        toggle={assistant}
        agents={g.agents}
        preview={preview}
      />
      {g.notice && (
        <button className="glass toast" onClick={() => g.notify('')}>
          {g.notice}　×
        </button>
      )}
    </main>
  )
}
