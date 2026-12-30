import { useRef, useState } from 'react'
import { fmt, running, type Agent } from '../api/client'
import type { Ground } from '../api/useGround'
import DeviceModal from './DeviceModal'
import TopologyCanvas from './TopologyCanvas'
import './network.css'

const issue = (a: Agent) =>
  !a.agent_online || !a.device_connected || a.conflict || a.reconciling || a.telemetry_freshness !== 'FRESH'

export default function NetworkWorkspace({
  g,
  back,
  single,
  deploy,
}: {
  g: Ground
  single: (id: string) => void
  deploy: (id: string) => void
  back: (id?: string) => void
}) {
  const root = useRef<HTMLDivElement>(null)
  const [split, setSplit] = useState(40)
  const [full, setFull] = useState(false)
  const [filter, setFilter] = useState('全部')
  const [modal, edit] = useState<Agent | null>()
  const [target, center] = useState<{ id: string }>()
  const visible = g.agents.filter((a) => filter === '全部' || (filter === '在线' ? a.agent_online : issue(a)))
  const services = Object.values(g.state.active_services)
  async function disconnect(id: string) {
    if (await g.perform(g.api.disconnect(id), id)) g.notify(id + ' 已断开，Agent 可自动重连')
  }
  async function remove(id: string) {
    if (!window.confirm('确认移除 ' + id + '？当前连接将断开，重新接入需再次登记。')) return
    if ((await g.perform(g.api.remove(id), id)) && target?.id === id) center(undefined)
  }
  return (
    <div
      ref={root}
      className="network"
      style={{ gridTemplateRows: full ? '1fr' : split + '% 12px minmax(0,1fr)' }}
    >
      {!full && (
        <div className="net-list">
          <div className="net-bar">
            <strong>机群连接与配置</strong>
            <span className="badge muted">登记 {g.agents.length}</span>
            <span className="badge good">在线 {g.agents.filter((a) => a.agent_online).length}</span>
            <span className="badge bad">异常 / 离线 {g.agents.filter(issue).length}</span>
            <div className="filters">
              {['全部', '在线', '异常与离线'].map((f) => (
                <button key={f} aria-pressed={filter === f} onClick={() => setFilter(f)}>
                  {f}
                </button>
              ))}
            </div>
            <button onClick={() => back()}>← 返回 3D 地图</button>
            <button className="primary" disabled={!g.ready} onClick={() => edit(null)}>
              ＋ 接入新设备
            </button>
          </div>
          <div className="table-scroll">
            <table>
              <thead>
                <tr>
                  {[
                    '代理 / 硬件',
                    '适配器 / 来源',
                    '代理 · 硬件状态',
                    'RTT / 新鲜度',
                    'context_epoch',
                    '主任务 / 服务',
                    '操作',
                  ].map((t) => (
                    <th key={t}>{t}</th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {visible.map((a) => {
                  const id = a.agent_id
                  const main = running(g.run) && g.run?.participants[id] ? g.run.package_id : null
                  const attached = services.filter((s) => s.participants[id])
                  return (
                    <tr key={id} aria-selected={target?.id === id} onClick={() => center({ id })}>
                      <td>
                        <b>{id}</b>
                        <small>{a.device_id || '未上报'}</small>
                      </td>
                      <td>
                        {a.adapter_type || '—'} / {a.source_type || '—'}
                        <small>{a.device_type || '—'}</small>
                      </td>
                      <td className="statuses">
                        <span className={a.agent_online ? 'good' : 'muted'}>
                          ● {a.agent_online ? '在线' : '离线'}
                        </span>
                        <span className={!a.agent_online ? 'muted' : a.device_connected ? 'good' : 'bad'}>
                          {!a.agent_online ? '未知' : a.device_connected ? '已连接' : '断连'}
                        </span>
                        {a.conflict && <span className="bad">身份冲突</span>}
                        {a.reconciling && <span className="amber">清理中</span>}
                      </td>
                      <td>
                        {fmt(a.rtt_ms)} ms<small>{a.telemetry_freshness}</small>
                      </td>
                      <td>{a.context_epoch}</td>
                      <td>
                        {main || '—'}
                        {attached.map((s) => (
                          <small key={s.run_id}>{s.package_id}</small>
                        ))}
                      </td>
                      <td onClick={(e) => e.stopPropagation()}>
                        <button onClick={() => single(id)}>单机</button>
                        <button onClick={() => deploy(id)}>推送</button>
                        <button onClick={() => edit(a)}>配置</button>
                        <button disabled={!a.agent_online} onClick={() => disconnect(id)}>
                          断开
                        </button>
                        {a.conflict && (
                          <button onClick={() => g.perform(g.api.clear(id), id)}>解除冲突</button>
                        )}
                        <button className="bad" disabled={!g.ready} onClick={() => remove(id)}>
                          移除
                        </button>
                      </td>
                    </tr>
                  )
                })}
              </tbody>
            </table>
            {!visible.length && <p className="muted">暂无符合条件的设备</p>}
          </div>
        </div>
      )}
      {!full && (
        <div
          role="separator"
          aria-label="调整上下分屏"
          className="splitter"
          onPointerDown={(e) => e.currentTarget.setPointerCapture(e.pointerId)}
          onPointerMove={(e) => {
            if (!e.currentTarget.hasPointerCapture(e.pointerId)) return
            const { top, height } = root.current!.getBoundingClientRect()
            const min = Math.min(40, 16000 / height)
            setSplit(Math.max(min, Math.min(100 - min, (100 * (e.clientY - top)) / height)))
          }}
        />
      )}
      <TopologyCanvas
        g={g}
        target={target}
        edit={edit}
        disconnect={disconnect}
        back={back}
        full={full}
        toggle={() => setFull(!full)}
      />
      {modal !== undefined && <DeviceModal g={g} agent={modal ?? undefined} close={() => edit(undefined)} />}
    </div>
  )
}
