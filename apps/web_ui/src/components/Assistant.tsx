import { useEffect, useRef, useState } from 'react'
import { eligible, phrase, type Agent } from '../api/client'
import { patrolId, rectangle } from './mission'
import type { MapDraft } from '../map/types'

export type Plan = { pkg: string; ids: string[]; params: Record<string, number>; area?: MapDraft }
type Reply = { text: string; plan?: Plan }
type Engine = (query: string, agents: Agent[]) => Reply
const local: Engine = (q, agents): Reply => {
  if (/停止|取消|降落|急停|不要/.test(q))
    return { text: '请使用任务看板或顶部安全控制。对话不会下发控制指令。' }
  if (/状态|异常|检查|健康/.test(q))
    return {
      text:
        agents.map((a) => a.agent_id + ' · ' + phrase(a) + ' · ' + a.telemetry_freshness).join('\n') ||
        '暂无设备',
    }
  const ids = agents
    .filter((a) => eligible(a) && a.source_type === 'sim')
    .slice(0, 2)
    .map((a) => a.agent_id)
  if (ids.length < 2) return { text: '需要两台可用的仿真设备，请检查组网和遥测。' }
  if (/巡检|patrol|区域|补齐/i.test(q)) {
    const size = q.match(/([\d.]+)\s*[x×*]\s*([\d.]+)/i)
    const w = Number(size?.[1] ?? 24),
      h = Number(size?.[2] ?? 12)
    const alt = Number(q.match(/(?:高度?|alt)\s*([\d.]+)/i)?.[1] ?? 3)
    const spacing = Number(q.match(/(?:间距|spacing)\s*([\d.]+)/i)?.[1] ?? 5)
    if (
      /-\d/.test(q) ||
      ![w, h, alt, spacing].every((v) => Number.isFinite(v) && v > 0) ||
      alt > 10 ||
      alt < 0.5 ||
      spacing < 2 ||
      spacing > 12 ||
      w > 44 ||
      h > 30
    )
      return { text: '请核对尺寸（最大 44×30 m）、高度（0.5–10 m）和间距（2–12 m）。' }
    return {
      text: `C1 · ${ids.join(' / ')} · ${w}×${h} m，高度 ${alt} m，间距 ${spacing} m。请在任务中心核对地图和预检结果。`,
      plan: {
        pkg: patrolId,
        ids,
        params: { alt_rel_m: alt, lane_spacing_m: spacing },
        area: rectangle(w, h),
      },
    }
  }
  const mode = /集中式/.test(q)
    ? 'centralized'
    : /分布式/.test(q)
      ? 'distributed'
      : /混合/.test(q)
        ? 'hybrid'
        : ''
  if (mode)
    return {
      text: '已生成 ' + mode + ' 模板草案，请核对地图上的参与设备。',
      plan: { pkg: 'pkg.template.minimal_' + mode, ids, params: {} },
    }
  return { text: '可输入“双机巡检 24×12 高度 3 间距 5”、“检查设备状态”或“运行集中式模板”。' }
}
// 引擎只接收设备视图并返回草案，不持有 Ground 控制接口。
const engines: Record<'local' | 'llm', Engine | null> = { local, llm: null }
export default function Assistant({
  history,
  hidden,
  expanded,
  toggle,
  agents,
  preview,
}: {
  history: boolean
  hidden: boolean
  expanded: boolean
  toggle: (open: boolean) => void
  agents: Agent[]
  preview: (plan: Plan) => void
}) {
  const [sessions, setSessions] = useState<string[][]>([[]])
  const [index, choose] = useState(0)
  const [query, setQuery] = useState('')
  const [engine, setEngine] = useState<'local' | 'llm'>('local')
  const messages = sessions[index]
  const input = useRef<HTMLInputElement>(null)
  const log = useRef<HTMLDivElement>(null)
  useEffect(() => {
    if (expanded) input.current?.focus()
  }, [expanded, index])
  useEffect(() => {
    if (log.current) log.current.scrollTop = log.current.scrollHeight
  }, [expanded, messages])
  if (hidden) return null
  return (
    <>
      {history && (
        <aside className="glass left">
          <h2>
            AI 对话历史<button onClick={() => toggle(false)}>×</button>
          </h2>
          <button
            className="primary wide"
            onClick={() => {
              setSessions([[], ...sessions])
              choose(0)
              setQuery('')
              toggle(true)
            }}
          >
            ＋ 新对话
          </button>
          {sessions.map((s, i) => (
            <article key={i}>
              <button
                className="wide"
                aria-pressed={index === i}
                onClick={() => {
                  choose(i)
                  setQuery('')
                  toggle(true)
                }}
              >
                {s[0]?.slice(0, 18) || '新对话'}
              </button>
            </article>
          ))}
        </aside>
      )}
      <div className="assistant glass">
        {expanded && (
          <>
            <div className="row spread">
              <b>AI 调度 · 仿真草案</b>
              <select value={engine} onChange={(e) => setEngine(e.target.value as typeof engine)}>
                <option>local</option>
                <option value="llm" disabled={!engines.llm}>
                  llm · 未配置
                </option>
              </select>
              <button onClick={() => toggle(false)}>收起</button>
            </div>
            <div ref={log} className="dialogue">
              {!messages.length && (
                <button onClick={() => setQuery('双机巡检 24×12 高度 3 间距 5')}>
                  双机巡检 24×12 高度 3 间距 5
                </button>
              )}
              {messages.map((m, i) => (
                <p key={i}>
                  <small>{i % 2 ? '调度助手' : '操作员'}</small>
                  {m}
                </p>
              ))}
            </div>
          </>
        )}
        <form
          className="row"
          onSubmit={(e) => {
            e.preventDefault()
            const run = engines[engine]
            if (!query.trim() || !run) return
            const reply = run(query, agents)
            setSessions(sessions.map((s, i) => (index === i ? [...s, query, reply.text] : s)))
            setQuery('')
            if (reply.plan) preview(reply.plan)
            else toggle(true)
          }}
        >
          <b>✦</b>
          <input
            ref={input}
            aria-label="AI 指令"
            placeholder="输入调度指令　⌘K"
            value={query}
            onFocus={() => toggle(true)}
            onClick={() => toggle(true)}
            onChange={(e) => setQuery(e.target.value)}
          />
          <button className="primary" disabled={!query.trim()}>
            发送
          </button>
        </form>
      </div>
    </>
  )
}
