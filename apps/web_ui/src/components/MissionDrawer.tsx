import { useEffect, useState } from 'react'
import { eligible, GroundError, phrase, running, type Check, type Run, type Geo } from '../api/client'
import type { Ground } from '../api/useGround'
import type { Geometry, MapDraft } from '../map/types'

import { patrolId, rectangle, startBody } from './mission'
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
        {Object.entries(run.result?.metrics ?? {}).map(([name, v]) => (
          <p key={name}>
            {name}　<b>{String(v)}</b>
          </p>
        ))}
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
  params,
  setParams,
  origin,
  setOrigin,
  save,
  ai,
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
  params: Record<string, unknown>
  setParams: (v: Record<string, unknown>) => void
  origin?: Geo
  setOrigin: (value?: Geo) => void
  save: (v: MapDraft) => void
  ai: boolean
  saved: MapDraft | null
  draw: (type: Geometry) => void
}) {
  const tasks = g.packages.filter((p) => p.kind === 'main_task' && p.package_id !== 'pkg.builtin.manual_control')
  const chosen = tasks.find((p) => p.package_id === pkg) ?? tasks[0]
  const type = chosen?.spatial_type
  const draft = saved?.type === type ? saved : undefined
  const values = { ...chosen?.default_params, ...params }
  const valid = Object.entries(chosen?.default_params ?? {}).every(
    ([k, v]) => typeof v !== 'number' || Number.isFinite(values[k]),
  )
  const patrolError =
    chosen?.package_id !== patrolId
      ? ''
      : ids.length !== 2
        ? 'C1 需要选择两台设备'
        : Number(values.alt_rel_m) > 0 && Number(values.lane_spacing_m) > 0
          ? ''
          : '高度和航线间距须为正数'
  const body = chosen && startBody(chosen, ids, values, draft, draft ? origin : undefined)
  const [busy, setBusy] = useState(false)
  const [checked, setChecked] = useState<{ key: string; check: Check }>()
  // 只对影响准入的字段复检，避免 8 Hz 遥测反复重置防抖计时器。
  const enabled =
    !board &&
    !busy &&
    g.ready &&
    body &&
    valid &&
    !patrolError &&
    (!origin || !draft || (Number.isFinite(origin.lat_deg) && Number.isFinite(origin.lon_deg))) &&
    ids.length &&
    ids.every((id) => g.state.agents[id] && eligible(g.state.agents[id])) &&
    (type === 'none' || draft)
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

  async function complete() {
    setChecked(undefined)
    setBusy(true)
    // 同一服务一次覆盖多台设备，能力有多个候选时只选首个匹配项。
    const services = new Map<string, string[]>()
    const actions = result?.suggested_actions ?? []
    for (const { agent_id, capability } of result?.missing_capabilities ?? []) {
      const action = actions.find(
        (a) =>
          a.agent_id === agent_id &&
          g.packages.some(
            (p) =>
              p.package_id === a.package_id &&
              p.version === a.version &&
              p.provided_capabilities.includes(capability),
          ),
      )
      if (!action) {
        g.notify('缺少匹配的能力提供方')
        setBusy(false)
        return
      }
      if (action.action_type === 'start_service') {
        const group = services.get(action.package_id) ?? []
        if (!group.includes(agent_id)) group.push(agent_id)
        services.set(action.package_id, group)
      } else if (
        action.action_type !== 'activate_primitive' ||
        !(await g.perform(g.api.primitive(agent_id, { ...action, capability }, true), agent_id))
      ) {
        setBusy(false)
        return
      }
    }
    for (const [id, members] of services) {
      const action = actions.find((a) => a.package_id === id)!
      if (!(await g.perform(g.api.start(startBody(action, members))))) break
    }
    setBusy(false)
  }
  if (board && g.run) return <Board g={g} run={g.run} compose={() => setBoard(false)} />
  return (
    <>
      {g.run && <button onClick={() => setBoard(true)}>‹ 查看执行看板</button>}
      {ai && <p className="amber">AI 草案 · 请核对地图、参数和参与设备，确认前不会启动。</p>}
      <h3>主任务算法包 · {tasks.length}</h3>
      <select className="wide" value={chosen?.package_id ?? ''} onChange={(e) => setPkg(e.target.value)}>
        {tasks.map((p) => (
          <option key={p.package_id} value={p.package_id}>
            {p.package_id === patrolId ? 'C1 双机区域巡检' : p.name} · {p.package_id}
          </option>
        ))}
      </select>
      <small>
        {chosen?.decision_mode} · v{chosen?.version} · {chosen?.required_capabilities.join(' / ')}
      </small>
      <div className="device-fields">
        {Object.entries(chosen?.default_params ?? {}).map(([name, v]) => (
          <label key={name}>
            {name}
            <input
              type={typeof v === 'number' ? 'number' : 'text'}
              step="any"
              value={String(values[name] ?? '')}
              onChange={(e) =>
                setParams({
                  ...params,
                  [name]:
                    typeof v === 'number' && e.target.value !== '' ? Number(e.target.value) : e.target.value,
                })
              }
            />
          </label>
        ))}
      </div>
      <section>
        <h3>参与设备 · {ids.length}</h3>
        <small>Shift + 点地图上的无人机可加减编队</small>
        {ids
          .filter((id) => !g.state.agents[id])
          .map((id) => (
            <button key={id} onClick={() => toggle(id)}>
              移除已注销设备 {id}
            </button>
          ))}
        {g.agents.map((a) => (
          <label className="row" key={a.agent_id}>
            <input
              type="checkbox"
              disabled={!eligible(a) && !ids.includes(a.agent_id)}
              checked={ids.includes(a.agent_id)}
              onChange={() => toggle(a.agent_id)}
            />
            {a.agent_id} · {a.source_type?.toUpperCase()}
            <span className="muted">{phrase(a)}</span>
          </label>
        ))}
      </section>
      {type && type !== 'none' && (
        <section>
          <h3>空间输入 · {type}</h3>
          <select
            aria-label="坐标系"
            value={origin ? 'WGS84' : 'LOCAL_ENU'}
            onChange={(e) =>
              setOrigin(
                e.target.value === 'WGS84'
                  ? (g.run?.enu_origin ?? { lat_deg: NaN, lon_deg: NaN })
                  : undefined,
              )
            }
          >
            <option>LOCAL_ENU</option>
            <option>WGS84</option>
          </select>
          {origin && (
            <>
              <p>请核对标绘所用的 ENU 原点</p>
              {(['lat_deg', 'lon_deg', 'alt_amsl_m'] as const).map((k) => (
                <label key={k}>
                  {k}
                  <input
                    type="number"
                    step="any"
                    value={Number.isFinite(origin[k]) ? String(origin[k]) : ''}
                    onChange={(e) =>
                      setOrigin({
                        ...origin,
                        [k]: e.target.value === '' && k === 'alt_amsl_m' ? null : e.target.valueAsNumber,
                      })
                    }
                  />
                </label>
              ))}
            </>
          )}
          <p>{draft ? draft.points.length + ' 个顶点' : '尚未标绘'}</p>
          <div className="row">
            <button onClick={() => draw(type)}>地图标绘</button>
            {type === 'polygon' && <button onClick={() => save(rectangle())}>24×12 m 示例区</button>}
          </div>
          {draft && (
            <details>
              <summary>核对坐标</summary>
              <code>{JSON.stringify(body.inputs.spatial.points)}</code>
            </details>
          )}
        </section>
      )}
      <section>
        <h3>实时预检</h3>
        <p className={result?.error_code === 4003 ? 'bad' : result?.ok ? 'good' : 'amber'}>
          {busy
            ? '正在提交…'
            : !key
              ? patrolError || '请选择设备并完成所需输入'
              : !result
                ? '预检中…'
                : result.ok
                  ? '✓ 全部通过'
                  : [result.error_code, result.agent_id, result.message].join(' ')}
        </p>
        {result?.error_code === 3002 && (
          <>
            {result.suggested_actions?.map((s, i) => (
              <small key={i}>
                {s.agent_id} · {s.action_type} · {s.package_id} v{s.version}
              </small>
            ))}
            <button className="wide" disabled={busy} onClick={complete}>
              确认一键补齐能力并复检
            </button>
          </>
        )}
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
        {ai ? '确认并启动任务' : '启动任务'}
      </button>
    </>
  )
}
