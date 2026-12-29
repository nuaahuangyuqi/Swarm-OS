import { saveSetting } from './utils/storage'
import { createRoot } from 'react-dom/client'
import { useState } from 'react'
import App from './App'
import { defaults, type Config } from './api/client'
import './style.css'

function Root() {
  const [session, setSession] = useState({ config: defaults, id: 0 })
  function connect(config: Config) {
    saveSetting('ground_url', config.url)
    saveSetting('operator_token', config.token)
    setSession({ config, id: session.id + 1 })
  }
  return <App key={session.id} config={session.config} connect={connect} />
}
createRoot(document.getElementById('root')!).render(<Root />)
