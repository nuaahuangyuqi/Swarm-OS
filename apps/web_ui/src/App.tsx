import { useEffect, useState } from 'react'
import { eligible, running, type Config } from './api/client'
import { useGround } from './api/useGround'
import { adaptScene, poseOf } from './map/adaptScene'
import MapSurface, { makeRegistry } from './map/MapSurface'
import type { Basemap, CameraInfo, Geometry, ViewMode } from './map/types'
import TopBar from './components/TopBar'
import NetworkWorkspace from './components/NetworkWorkspace'
import FleetDock from './components/FleetDock'
import AgentInspector from './components/AgentInspector'
import MissionDrawer from './components/MissionDrawer'
import ServicesDrawer from './components/ServicesDrawer'
import EventsDrawer from './components/EventsDrawer'
import { Drawing, useDrawing } from './components/Drawing'

const panels = ['任务中心','服务与算法包','事件日志','组网']
const railLabels = ['任务','包库','日志','组网']
const icons = [
  'M5 3l14 9-14 9z',
  'M12 2l9 5-9 5-9-5z M3 12l9 5 9-5 M3 17l9 5 9-5',
  'M3 12h4l3-8 4 16 3-8h4',
  'M10.8 7.2 6.2 15.8M13.2 7.2l4.6 8.6M7.5 18h9',
]
export default function App({config,connect}:{config:Config;connect:(c:Config)=>void}) {
  const g = useGround(config), d = useDrawing()
  const [registry] = useState(makeRegistry)
  const [mode,setMode] = useState<ViewMode>('3d')
  const [base,setBase] = useState<Basemap>('dark-grid')
  const [theme,setTheme] = useState<'dark'|'light'>('dark')
  const [camera,setCamera] = useState<CameraInfo>()
  const [drawer,open] = useState(-1)
  const network = drawer===3
  const [board,setBoard] = useState(false)
  const [pkg,setPkg] = useState('')
  const [members,setMembers] = useState<string[]>([])
  const [selected,setSelected] = useState<string|null>(null)
  const [follow,setFollow] = useState<string|null>(null)
  const [menu,setMenu] = useState<{id:string;x:number;y:number}>()
  const [palette,show] = useState(false)
  const [focus,setFocus] = useState(false)
  const [returnToTask,setReturn] = useState(false)
  const agents = g.state.agents
  const agent = selected ? agents[selected] : null
  const ids = members.filter(id=>agents[id] && eligible(agents[id]))
  function panel(i:number) {
    setFocus(false); open(i); setMenu(undefined)
    if (i===3) { setSelected(null); setFollow(null); d.cancel() }
    if (i===0) setBoard(running(g.run))
  }
  function toggle(id:string) {
    if (!eligible(agents[id])) return g.notify('该设备当前不可编队')
    setMembers(ids.includes(id)?ids.filter(x=>x!==id):[...ids,id])
  }
  function select(id:string|null) {
    setSelected(id); setMenu(undefined); setFollow(null)
    if (!id) return
    if (network) open(-1)
    setFocus(false)
    const pose = poseOf(agents[id]?.telemetry)
    if (pose) registry.active?.flyTo(pose)
  }
  function fit() { setFollow(null); registry.active?.fitScene() }
  function draw(type:Geometry='polygon',mission=false) {
    setReturn(mission); d.begin(type); open(-1); setSelected(null); setFollow(null); setMenu(undefined)
  }
  function end(save:boolean) {
    if (save && !d.finish()) return
    d.cancel()
    if (returnToTask) { panel(0); setBoard(false) }
  }
  const switchMode = ()=>setMode(mode==='3d'?'2d':'3d')
  const toggleFocus = ()=>{ if (network) open(-1); setFocus(!focus) }
  const commands = [
    ...panels.map((name,i)=>({name,key:String(i+1),run:()=>panel(i===3 && network?-1:i)})),
    {name:'定位机队',key:'f',run:fit},{name:'专注地图',key:' ',run:toggleFocus},
    {name:'切换 3D / 2D',key:'',run:switchMode},{name:'标绘作业区',key:'',run:()=>draw()},
    ...g.agents.map(a=>({name:'检视 '+a.agent_id,key:'',run:()=>select(a.agent_id)}))
  ]
  useEffect(()=>{
    function key(e:KeyboardEvent) {
      if (e.repeat || e.isComposing || document.querySelector('[role="dialog"]')) return
      if (e.key==='Escape') {
        if (palette) show(false)
        else if (network) open(-1)
        else if (menu) setMenu(undefined)
        else if (d.draft) end(false)
        else if (focus) setFocus(false)
        else if (selected) select(null)
        else open(-1)
        return
      }
      if ((e.metaKey||e.ctrlKey) && e.key.toLowerCase()==='k') {e.preventDefault();show(!palette);return}
      if (palette || e.metaKey || e.ctrlKey || (e.target as HTMLElement).matches('input:not([type=checkbox]),select,textarea')) return
      if (d.draft && e.key==='Enter') { e.preventDefault();end(true);return }
      const cmd = commands.find(c=>c.key===e.key.toLowerCase())
      if (cmd) {e.preventDefault();cmd.run()}
    }
    window.addEventListener('keydown',key)
    return ()=>window.removeEventListener('keydown',key)
  })
  const group = drawer===0 && !board ? ids : running(g.run)?Object.keys(g.run!.participants):[]
  const scene = adaptScene(g.state,g.tracks,selected,follow,theme,d.preview,d.saved,group)
  return <main data-theme={theme}>
    <MapSurface registry={registry} engine={mode==='3d'?'cesium-3d':'flat-2d'} mode={mode} scene={scene} basemap={base} grid
      onFallback={()=>{setMode('2d');g.notify('3D 不可用，已切换至离线 2D ENU')}}
      callbacks={{
        onCameraChange:setCamera,onCursorMove:p=>{if(d.draft)d.move(p.enu)},
        onMapClick:p=>{if(d.draft)d.add(p);setMenu(undefined)},onMapDblClick:()=>{if(d.draft)end(true)},
        onSelectEntity:(_,id,shift)=>{
          if (shift && id) {panel(0);setBoard(false);toggle(id)}
          else select(id)
        },
        onContextMenu:(_,x,y,id)=>setMenu(id?{id,x,y}:undefined)
      }}/>
    <TopBar g={g} config={config} connect={connect} theme={theme} toggleTheme={()=>setTheme(theme==='dark'?'light':'dark')}
      mission={()=>{panel(0);setBoard(!!g.run)}}/>
    {!focus && <>
      <nav aria-label="工作区">{panels.map((name,i)=><button key={name} title={name+' · '+(i+1)} aria-label={name}
        aria-pressed={drawer===i} onClick={()=>panel(drawer===i?-1:i)}>
        <svg viewBox="0 0 24 24">
          <path d={icons[i]}/>
          {i===3 && <><circle cx="12" cy="5" r="2.5"/><circle cx="5" cy="18" r="2.5"/><circle cx="19" cy="18" r="2.5"/></>}
        </svg>
        <span>{railLabels[i]}</span>
      </button>)}
        <button title="预留扩展槽位" disabled>＋</button></nav>
      {network && <NetworkWorkspace g={g} back={id=>{
        open(-1)
        if (id) select(id)
      }}/>}
      {drawer>=0 && !network && <aside className="glass left">
        <h2>{panels[drawer]}<button onClick={()=>open(-1)}>×</button></h2>
        {drawer===0 && <MissionDrawer {...{g,board,setBoard,ids,toggle,pkg,setPkg}} saved={d.saved} draw={t=>draw(t,true)}/>}
        {drawer===1 && <ServicesDrawer g={g}/>}
        {drawer===2 && <EventsDrawer events={g.state.recent_events}/>}
      </aside>}
      {agent && <aside className="glass right">
        <h2>{selected}<button onClick={()=>select(null)}>×</button></h2>
        <AgentInspector key={selected} g={g} a={agent} following={follow===selected} follow={()=>setFollow(follow?null:selected)}
          compose={()=>{setMembers([agent.agent_id]);panel(0);setBoard(false)}}/>
      </aside>}
      {!network && !agent && <div className="maptools glass">
        {mode==='3d' && <select value={base} aria-label="底图" onChange={e=>{
          if (!import.meta.env.VITE_TIANDITU_TOKEN?.trim()) return g.notify('未配置 VITE_TIANDITU_TOKEN，继续使用离线 ENU 网格')
          setBase(e.target.value as Basemap)
        }}><option value="dark-grid">离线 ENU</option><option value="tianditu-img">天地图影像</option><option value="tianditu-vec">天地图矢量</option></select>}
        <button onClick={()=>registry.active?.northUp()} title="指北">↑ N</button>
        <button onClick={()=>registry.active?.zoomIn()}>＋</button><button onClick={()=>registry.active?.zoomOut()}>−</button>
      </div>}
      {!network && camera && <div className="scale" style={{width:camera.scalePx}}>{camera.scaleLabel}</div>}
    </>}
    {d.draft && <Drawing d={d} finish={()=>end(true)} cancel={()=>end(false)}/>}
    {!network && <FleetDock {...{g,selected,select,mode,switchMode,fit,focus}} draw={()=>draw()} palette={()=>show(true)} toggle={toggleFocus}/>}
    {menu && <div className="glass menu" style={{left:Math.min(menu.x,innerWidth-190),top:Math.min(menu.y,innerHeight-240)}}>
      <b>{menu.id}</b><button onClick={()=>select(menu.id)}>单机检视</button>
      <button onClick={()=>{select(menu.id);setFollow(menu.id)}}>视角跟随</button>
      <button className="hold" onClick={()=>{g.emergency(menu.id,'hold');setMenu(undefined)}}>HOLD</button>
      {agents[menu.id]?.control_state === 'HOLDING' && eligible(agents[menu.id]) && (
        <button onClick={()=>{g.resume(menu.id);setMenu(undefined)}}>Resume</button>
      )}
    </div>}
    {palette && <div className="veil" onClick={()=>show(false)}><div className="glass commands">
      <h3>快捷命令</h3>{commands.map(c=><button key={c.name} onClick={c.run}>{c.name}<kbd>{c.key===' '?'Space':c.key.toUpperCase()}</kbd></button>)}
    </div></div>}
    {g.notice && <button className="glass toast" onClick={()=>g.notify('')}>{g.notice}　×</button>}
  </main>
}
