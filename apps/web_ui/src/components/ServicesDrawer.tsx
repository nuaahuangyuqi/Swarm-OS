import { eligible } from '../api/client'
import { startBody } from './mission'
import type { Ground } from '../api/useGround'

export default function ServicesDrawer({ g }: { g: Ground }) {
  const services = Object.values(g.state.active_services)
  const online = g.agents.filter((a) => a.agent_online)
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
        <h3>启动常驻服务</h3>
        {g.packages
          .filter((p) => p.kind === 'service')
          .map((p) => (
            <article key={p.package_id}>
              <b>{p.name}</b>
              <small>
                {p.package_id} · {p.provided_capabilities.join(' / ')}
              </small>
              {online.map((a) => (
                <button
                  key={a.agent_id}
                  disabled={
                    !eligible(a) ||
                    services.some((s) => s.package_id === p.package_id && s.participants[a.agent_id])
                  }
                  onClick={() =>
                    g.perform(g.api.start(startBody(p, [a.agent_id], p.default_params)), a.agent_id)
                  }
                >
                  启动 · {a.agent_id}
                </button>
              ))}
            </article>
          ))}
      </section>
      <section>
        <h3>已注册算法包 · {g.packages.length}</h3>
        {g.packages.map((p) => {
          const nodes = online.map((a) => ({
            id: a.agent_id,
            item: a.installed_packages.find((i) => i.package_id === p.package_id),
          }))
          const reference =
            p.component_hashes.agent ??
            nodes.find((n) => n.item?.component_hashes.agent)?.item?.component_hashes.agent
          return (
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
              {p.components.includes('agent') &&
                nodes.map(({ id, item }) => {
                  const drift =
                    item &&
                    (!item.components.includes('agent') ||
                      item.version !== p.version ||
                      item.manifest_hash !== p.manifest_hash ||
                      !item.component_hashes.agent ||
                      item.component_hashes.agent !== reference)
                  return (
                    <details key={id}>
                      <summary className={drift ? 'bad' : item ? 'good' : 'muted'}>
                        {id} · {drift ? '4003 摘要漂移' : item ? '双哈希一致' : '未安装'}
                      </summary>
                      {item && (
                        <code>
                          v{item.version} · manifest {item.manifest_hash} · agent{' '}
                          {item.component_hashes.agent}
                        </code>
                      )}
                    </details>
                  )
                })}
            </article>
          )
        })}
      </section>
    </>
  )
}
