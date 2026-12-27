import type { Ground } from '../api/useGround'

export default function ServicesDrawer({ g }: { g: Ground }) {
  const services = Object.values(g.state.active_services)
  return (
    <>
      <h3>活跃服务 · {services.length}</h3>
      {services.map((s) => (
        <div key={s.run_id} className="row spread">
          <div>
            {s.package_id}
            <small>
              {s.status} · {Object.keys(s.participants).join(' / ')}
            </small>
          </div>
          <button onClick={() => g.perform(g.api.stop(s.run_id))}>停止</button>
        </div>
      ))}
      <section>
        <h3>已注册算法包 · {g.packages.length}</h3>
        {g.packages.map((p) => (
          <article key={p.package_id}>
            <b>{p.package_id}</b>{' '}
            <small>
              {p.kind} · v{p.version}
            </small>
            <code>manifest　{p.manifest_hash}</code>
            {Object.entries(p.component_hashes).map(([role, hash]) => (
              <code key={role}>
                {role}　{hash}
              </code>
            ))}
          </article>
        ))}
      </section>
    </>
  )
}
