import { useState } from 'react'
import type { LogEvent } from '../api/client'

export default function EventsDrawer({ events }: { events: LogEvent[] }) {
  const [only, setOnly] = useState(false)
  return (
    <>
      <div className="row">
        <button aria-pressed={!only} onClick={() => setOnly(false)}>
          全部
        </button>
        <button aria-pressed={only} onClick={() => setOnly(true)}>
          仅告警
        </button>
      </div>
      {events
        .slice()
        .reverse()
        .map((e, i) => {
          const alert = /WARN|ERROR|CRITICAL|TIMEOUT_UNKNOWN/.test(JSON.stringify(e))
          if (only && !alert) return null
          return (
            <article key={i} className={alert ? 'amber' : ''}>
              <small>
                {new Date(e.timestamp_ms).toLocaleTimeString()} · {e.source || e.agent_id || 'Ground'}
              </small>
              <b>
                {e.severity} {e.code}
              </b>{' '}
              {e.status} {e.package_id}
              <div>
                {e.title} {e.message} {e.detail != null && JSON.stringify(e.detail)}
              </div>
            </article>
          )
        })}
    </>
  )
}
