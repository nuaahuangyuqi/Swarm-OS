import { useState } from 'react'
import { eventAgent, type LogEvent } from '../api/client'

export default function EventsDrawer({
  events,
  select,
  ids,
}: {
  events: LogEvent[]
  select: (id: string) => void
  ids: string[]
}) {
  const [level, setLevel] = useState('全部')
  return (
    <>
      <div className="row spread">
        <select aria-label="事件级别" value={level} onChange={(e) => setLevel(e.target.value)}>
          {['全部', 'INFO', 'WARN', 'ERROR', 'CRITICAL'].map((l) => (
            <option key={l}>{l}</option>
          ))}
        </select>
        <small>{events.length} / 500</small>
      </div>
      {events
        .slice(-500)
        .reverse()
        .filter((e) => level === '全部' || level === e.severity)
        .map((e) => {
          const id = eventAgent(e)
          return (
            <article key={e.event_id}>
              <small>
                {new Date(e.timestamp_ms).toLocaleTimeString()} ·{' '}
                {ids.includes(id) ? <button onClick={() => select(id)}>{id}</button> : e.source}
              </small>
              <b className={e.severity === 'INFO' ? '' : e.severity === 'WARN' ? 'amber' : 'bad'}>
                {e.severity} · {e.code}
              </b>
              <p>{e.title}</p>
              {e.detail != null && (
                <code>{typeof e.detail === 'string' ? e.detail : JSON.stringify(e.detail)}</code>
              )}
            </article>
          )
        })}
    </>
  )
}
