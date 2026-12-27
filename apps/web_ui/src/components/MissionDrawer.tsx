import { useEffect, useState } from 'react'
import {
  eligible,
  GroundError,
  phrase,
  running,
  type Check,
  type Run,
  type Start,
  type Suggestion,
} from '../api/client'
import type { Ground } from '../api/useGround'
import type { Geometry, MapDraft } from '../map/types'

function Board({ g, run, compose }: { g: Ground; run: Run; compose: () => void }) {
  const stage = run.status === 'STARTING' || run.status === 'FAILED' ? 1 : 3
  return (
    <>
      <div className="row spread">
        <b>{run.package_id}</b>
        <button onClick={compose}>编排新任务</button>
      </div>
      <small>{run.run_id}</small>
      <div className="pipeline">
        {['预检', '启动', '放行', '执行'].map((name, i) => (
          <span key={name} className={i <= stage ? 'active' : ''}>
            {name}
          </span>
        ))}
      </div>
      <p>
        Run.status　<b>{run.status}</b>
      </p>
      <section>
        <h3>执行实例</h3>
        {Object.entries(run.instances).map(([id, item]) => (
          <p key={id}>
            {id}　{item.status} {item.message}
          </p>
        ))}
        {Object.entries(run.participants).map(([id, p]) => (
          <small key={id}>
            {id} · {p.status}
          </small>
        ))}
      </section>
      <section>
        <h3>业务结果</h3>
        <p>business_success　{String(run.result?.business_success ?? '未报告')}</p>
        {run.result?.summary}
        <h3>节点结果 · {Object.keys(run.node_results).length}</h3>
        {Object.entries(run.node_results).map(([id, r]) => (
          <article key={id}>
            <b>{id}</b> · {String(r.business_success ?? '未报告')}　{r.summary}
            <code>{JSON.stringify(r.metrics)}</code>
          </article>
        ))}
      </section>
      {running(run) && (
        <button className="danger" onClick={() => g.perform(g.api.stop(run.run_id))}>
          停止任务
        </button>
      )}
    </>
  )
}

export default function MissionDrawer({
  g,
  board,
  setBoard,
  ids,
  toggle,
  pkg,
  setPkg,
  saved,
  draw,
}: {
  g: Ground
  board: boolean
  setBoard: (value: boolean) => void
  ids: string[]
  toggle: (id: string) => void
  pkg: string
  setPkg: (value: string) => void
  saved: MapDraft | null
  draw: (type: Geometry) => void
}) {
  const tasks = g.packages.filter((p) => p.kind === 'main_task')
  const chosen = tasks.find((p) => p.package_id === pkg) ?? tasks[0]
  const type = chosen?.manifest.inputs.spatial_type
  const body: Start = { package_id: chosen?.package_id, agent_ids: ids }
  if (saved && saved.type === type)
    body.inputs = {
      spatial: { type, frame: 'LOCAL_ENU', points: saved.points.map((p) => ({ x_e_m: p.x, y_n_m: p.y })) },
    }
  const [busy, setBusy] = useState(false)
  const [checked, setChecked] = useState<{ key: string; check: Check }>()
  // 只对影响准入的字段复检，避免 8 Hz 遥测反复重置防抖计时器。
  const enabled = !board && !busy && g.ready && chosen && ids.length && (type === 'none' || body.inputs)
  const key = enabled
    ? JSON.stringify([
        body,
        g.revision,
        g.run?.status,
        ids.map((id) => [g.state.agents[id].context_epoch, g.state.agents[id].effective_capabilities]),
      ])
    : ''
  const result = checked?.key === key ? checked.check : null
  useEffect(() => {
    if (!key) {
      setChecked(undefined)
      return
    }
    let stale = false
    const timer = setTimeout(async () => {
      let check: Check
      try {
        check = await g.api.preflight(body)
      } catch (e) {
        check = e instanceof GroundError ? e.body : { ok: false, message: String(e) }
      }
      if (!stale) setChecked({ key, check })
    }, 300)
    return () => {
      stale = true
      clearTimeout(timer)
    }
  }, [key, g.api])

  async function confirm(s: Suggestion) {
    setChecked(undefined)
    setBusy(true)
    const job =
      s.action === 'run.start'
        ? g.api.start({ package_id: s.package_id, agent_ids: [s.agent_id] })
        : g.api.primitive(s.agent_id, s, true)
    await g.perform(job, s.agent_id)
    setBusy(false)
  }
  if (board && g.run) return <Board g={g} run={g.run} compose={() => setBoard(false)} />
  return (
    <>
      {g.run && <button onClick={() => setBoard(true)}>‹ 查看执行看板</button>}
      <h3>主任务算法包</h3>
      <select className="wide" value={chosen?.package_id ?? ''} onChange={(e) => setPkg(e.target.value)}>
        {tasks.map((p) => (
          <option key={p.package_id} value={p.package_id}>
            {p.manifest.name} · {p.package_id}
          </option>
        ))}
      </select>
      <section>
        <h3>参与设备 · {ids.length}</h3>
        <small>Shift + 点地图上的无人机可加减编队</small>
        {g.agents.map((a) => (
          <label className="row" key={a.agent_id}>
            <input
              type="checkbox"
              disabled={!eligible(a)}
              checked={ids.includes(a.agent_id)}
              onChange={() => toggle(a.agent_id)}
            />
            {a.agent_id}
            <span className="muted">{phrase(a)}</span>
          </label>
        ))}
      </section>
      {type && type !== 'none' && (
        <section>
          <h3>空间输入 · {type}</h3>
          <p>{body.inputs ? saved?.points.length + ' 个顶点' : '尚未标绘'}</p>
          <button onClick={() => draw(type)}>去 3D 地图标绘</button>
        </section>
      )}
      <section>
        <h3>实时预检</h3>
        <p className={result?.ok ? 'good' : 'amber'}>
          {busy
            ? '正在提交…'
            : !key
              ? '请选择设备并完成所需输入'
              : !result
                ? '预检中…'
                : result.ok
                  ? '✓ 全部通过'
                  : [result.error_code, result.agent_id, result.message].join(' ')}
        </p>
        {result?.error_code === 3002 &&
          result.suggested_actions?.map((s, i) => (
            <article key={i}>
              {s.agent_id} · {s.capability}
              <small>{s.package_id}</small>
              <button onClick={() => confirm(s)}>确认{s.action === 'run.start' ? '启动服务' : '激活原语'}</button>
            </article>
          ))}
      </section>
      <button
        className="primary wide"
        disabled={!result?.ok || busy}
        onClick={async () => {
          setBusy(true)
          if (await g.perform(g.api.start(body))) setBoard(true)
          setBusy(false)
        }}
      >
        启动任务
      </button>
    </>
  )
}
