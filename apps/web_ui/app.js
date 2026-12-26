const $ = selector => document.querySelector(selector)
const cards = new Map()
let session, agents = {}, current, previousRuns
const fmt = value => value == null ? '—' : value.toFixed(1)

function element(tag, text = '', css = '') {
  const el = document.createElement(tag)
  el.textContent = text
  el.className = css
  return el
}

function button(label, action) {
  const el = element('button', label)
  el.onclick = () => action(el)
  return el
}

function log(text, error = false, timestamp = Date.now()) {
  const row = element('li', '', error ? 'error' : '')
  row.append(element('time', new Date(timestamp).toLocaleTimeString('zh-CN', {hour12:false})), text)
  const list = $('#events')
  list.prepend(row)
  if (list.children.length > 100) list.lastChild.remove()
}

function unknown(id) {
  const text = id + ' · TIMEOUT_UNKNOWN　结果未知，请核对遥测，禁止自动重试'
  $('#warning').hidden = false
  $('#warning').textContent = text
  log(text, true)
}

function eventLine(e) {
  if (['EMERGENCY_TIMEOUT','TIMEOUT_UNKNOWN'].includes(e.code) || e.status === 'TIMEOUT_UNKNOWN') return unknown(e.agent_id || e.source || '')
  const text = [e.severity, e.source || e.agent_id, e.code, e.status, e.run_id, e.error_code, e.message || e.detail]
  log(text.filter(Boolean).join(' · '), ['ERROR','CRITICAL'].includes(e.severity) || e.status === 'FAILED' || !!e.error_code,
      e.timestamp_ms)
}

async function api(path, body) {
  const {url, token, controller} = session
  const headers = {Authorization: 'Bearer ' + token}
  if (body) headers['Content-Type'] = 'application/json'
  const response = await fetch(url + '/api/' + path, {
    method: body ? 'POST' : 'GET', headers, body: JSON.stringify(body), signal: controller.signal
  })
  const data = await response.json()
  if (!response.ok || ['REJECTED','NOT_SENT','FAILED'].includes(data.status)) {
    const detail = data.message || data.reason || (data.detail && JSON.stringify(data.detail))
    throw new Error([data.error_code, data.status || response.status, detail || data.run_id].filter(Boolean).join(' · '))
  }
  return data
}

function feedback(text = '', ok = false) {
  $('#feedback').textContent = text
  $('#feedback').className = ok ? 'good' : 'error'
  $('#suggestions').replaceChildren()
}

async function post(el, path, body, done) {
  const owner = session
  if (!owner?.ready || el.disabled) return
  el.disabled = true
  let received = false
  try {
    const data = await api(path, body)
    received = true
    if (session !== owner) return
    if (data.status === 'TIMEOUT_UNKNOWN') return unknown(path)
    if (data.status) log(path + ' · ' + data.status)
    done?.(data)
  } catch (error) {
    if (session !== owner) return
    log(path + ' · ' + error.message, true)
    if (path.startsWith('runs')) feedback(error.message)
    if (path.endsWith('/emergency') && error instanceof TypeError) unknown(path)
  } finally {
    if (session !== owner && path.endsWith('/emergency') && !received) unknown(path)
    el.disabled = false
    if (session === owner) refresh()
  }
}

function color(a) {
  if (!a.agent_online) return '#738698'
  if (!a.device_connected || a.conflict || a.control_state === 'DETACHED') return '#bb362b'
  if (a.reconciling || a.control_state === 'HOLDING' || a.telemetry_freshness !== 'FRESH') return '#b16a08'
  return a.control_state === 'ACTIVE' ? '#08786f' : '#2465ae'
}

function createCard(id) {
  const card = $('#card').content.firstElementChild.cloneNode(true)
  const find = selector => card.querySelector(selector)
  const path = 'agents/' + id + '/'
  find('strong').textContent = id
  for (const el of card.querySelectorAll('[data-action]')) {
    el.onclick = () => {
      const scope = find('select').value
      const body = {scope, action: el.dataset.action}
      if (scope === 'TASK') {
        if (!agents[id].active_run_id) return log(id + ' · 当前无授权任务', true)
        body.run_id = agents[id].active_run_id
      }
      post(el, path + 'emergency', body)
    }
  }
  find('.resume').onclick = e => post(e.currentTarget, path + 'resume', {})
  find('.clear').onclick = e => post(e.currentTarget, path + 'clear-conflict', {})
  const check = element('input')
  check.type = 'checkbox'
  check.value = id
  check.onchange = () => feedback()
  const label = element('label')
  const name = element('span', id)
  label.append(check, name)
  $('#participants').append(label)
  $('#cards').append(card)
  cards.set(id, {card, find, check, name, label})
}

function updateCard(id, a) {
  if (!cards.has(id)) createCard(id)
  const item = cards.get(id)
  const {find, check, name} = item
  const reason = !a.agent_online ? '离线' : a.reconciling ? '清理中' : a.conflict ? '冲突' : ''
  check.disabled = !!reason
  if (reason && check.checked) {
    check.checked = false
    feedback()
  }
  name.textContent = reason ? id + '（' + reason + '）' : id
  find('.state').textContent = a.control_state
  find('.state').style.color = color(a)
  find('.health').textContent = [a.agent_online ? '代理在线' : '代理离线',
    a.device_connected ? '设备已连接' : '设备断开', a.telemetry_freshness].join(' · ')
  find('.epoch').textContent = a.context_epoch
  find('.flags').textContent = (a.reconciling ? '清理中' : '空闲') + ' · ' + (a.conflict ? '身份冲突' : '无冲突')
  find('.caps').textContent = a.effective_capabilities.join('  ·  ') || '暂无能力'
  find('.clear').hidden = !a.conflict
  find('.resume').disabled = !a.agent_online || a.control_state !== 'HOLDING'
  find('.resume').textContent = a.control_state === 'DETACHED' ? '禁止恢复' : 'Resume'
  const primitives = a.installed_packages.filter(p => p.kind === 'primitive')
  const key = JSON.stringify(primitives)
  if (item.key === key) return
  item.key = key
  find('.primitives').replaceChildren()
  for (const p of primitives) {
    const enabled = p.active_as_primitive
    const row = element('div', '', 'row')
    const capability = p.provided_capabilities[0]
    row.title = p.package_id + ' · ' + p.version
    row.append(capability + (enabled ? ' · 已启用' : ' · 已停用'),
      button(enabled ? '停用' : '启用', el => post(el, 'agents/' + id + '/primitives',
        {package_id:p.package_id, capability, version:p.version, enabled:!enabled})))
    find('.primitives').append(row)
  }
}

function telemetry() {
  const ctx = $('canvas').getContext('2d')
  ctx.setTransform(2,0,0,2,0,0)
  ctx.clearRect(0,0,500,320)
  for (let i = -6; i <= 6; i++) {
    ctx.fillStyle = i ? '#e1eaef' : '#a4b8c5'
    ctx.fillRect(250 + i*40, 0, 1, 320)
    ctx.fillRect(0, 160 + i*40, 500, 1)
  }
  ctx.fillStyle = '#51687c'
  ctx.font = '12px monospace'
  ctx.textAlign = 'left'
  ctx.fillText('N ↑', 258, 18)
  ctx.fillText('E →', 466, 151)
  ctx.fillText('0', 238, 176)
  let index = 0
  for (const [id, a] of Object.entries(agents)) {
    const p = a.telemetry?.enu_pose
    const {find} = cards.get(id)
    find('.pose').textContent = [p?.x_e_m,p?.y_n_m,p?.z_rel_m].map(fmt).join(' / ') + ' m'
    find('.power').textContent = fmt(a.telemetry?.battery_percent) + '% · ' + fmt(a.rtt_ms) + ' ms'
    if (!p) continue
    const x = 250 + p.x_e_m*8, y = 160 - p.y_n_m*8
    ctx.fillStyle = color(a)
    ctx.beginPath()
    ctx.arc(x,y,6,0,Math.PI*2)
    ctx.fill()
    ctx.textAlign = 'center'
    ctx.font = 'bold 14px monospace'
    const above = index++ % 2 === 0
    ctx.fillText(id, x, y + (above ? -27 : 24))
    ctx.font = '12px monospace'
    ctx.fillText('z ' + fmt(p.z_rel_m) + ' m', x, y + (above ? -12 : 40))
  }
}

function runRow(run) {
  const row = element('div', '', 'row')
  row.append([run.package_id,run.decision_mode,run.status,run.run_id].filter(Boolean).join(' · '))
  if (['RUNNING','STARTING'].includes(run.status)) {
    row.append(button('停止', el => post(el, 'runs/' + encodeURIComponent(run.run_id) + '/stop', {})))
  }
  return row
}

function render(state) {
  agents = state.agents
  for (const [id, item] of cards) {
    if (!agents[id]) {
      item.card.remove()
      item.label.remove()
      cards.delete(id)
    }
  }
  for (const [id, agent] of Object.entries(agents)) updateCard(id, agent)
  $('#count').textContent = Object.values(agents).filter(a => a.agent_online).length + ' / ' + cards.size + ' 在线'
  telemetry()
  current = state.current_main_run
  const services = Object.values(state.active_services)
  // 忽略静默计时等未展示字段，避免周期快照折叠已展开的节点结果。
  const key = JSON.stringify([current,services], (k,v) => k === 'silent_duration_ms' ? undefined : v)
  if (key === previousRuns) return
  previousRuns = key
  const open = $('#run details')?.open && $('#run').dataset.id === current?.run_id
  $('#run').replaceChildren('暂无主任务')
  if (current) {
    const instances = Object.entries(current.instances).map(([host, item]) => host + ' ' + item.status)
    const success = current.result?.business_success ?? '未上报'
    $('#run').dataset.id = current.run_id
    const details = element('details')
    details.open = !!open
    details.append(element('summary', 'node_results · ' + Object.keys(current.node_results).length + ' 个节点'),
      element('pre', JSON.stringify(current.node_results, null, 2)))
    $('#run').replaceChildren(runRow(current), element('div', instances.join(' · ')),
      element('div', 'business_success = ' + success), details)
  }
  $('#services').replaceChildren(services.length ? '' : '暂无服务')
  for (const service of services) {
    const row = runRow(service)
    row.prepend(Object.keys(service.instances).join(', ') + ' · ')
    $('#services').append(row)
  }
}

function showCheck(data) {
  if (data.ok) return feedback('预检通过', true)
  const message = [data.error_code, data.message, data.agent_id, data.capability].filter(Boolean).join(' · ')
  feedback(message)
  log(message, true)
  for (const s of data.suggested_actions || []) {
    const service = s.action === 'run.start'
    const path = service ? 'runs' : 'agents/' + s.agent_id + '/primitives'
    const body = service ? {package_id:s.package_id, agent_ids:[s.agent_id]} :
      {package_id:s.package_id, capability:s.capability, version:s.version, enabled:true}
    const row = element('div', '', 'row')
    row.append(s.agent_id + ' 缺少 ' + s.capability + ' → ' + s.package_id,
      button(service ? '确认启动服务' : '确认启用原语', el => post(el, path, body, () => {
        row.remove()
        $('#feedback').textContent = '已执行建议，请重新预检'
        $('#feedback').className = 'good'
      })))
    $('#suggestions').append(row)
  }
}

function submit(check) {
  const agent_ids = [...cards].filter(([, c]) => c.check.checked && !c.check.disabled).map(([id]) => id)
  const package_id = $('#package').value
  if (!package_id || !agent_ids.length) return feedback('请选择算法包并勾选参与设备')
  feedback()
  post(check ? $('#check') : $('#start'), check ? 'runs/preflight' : 'runs',
    {package_id, agent_ids}, check ? showCheck : () => feedback())
}

async function refresh(packages = false) {
  const owner = session
  if (!owner?.ready) return
  const seq = ++owner.seq
  try {
    if (packages || !$('#package').options.length) {
      const list = (await api('packages')).packages.filter(p => p.kind !== 'primitive')
      if (owner !== session) return
      const select = $('#package'), previous = select.value
      select.replaceChildren(...list.map(p => new Option(p.package_id + ' · ' + (p.manifest.decision_mode || p.kind), p.package_id)))
      if (list.some(p => p.package_id === previous)) select.value = previous
    }
    const data = await api('state')
    if (owner === session && seq === owner.seq) render(data)
  } catch (error) {
    if (owner === session) log(error.message, true)
  }
}

function disconnect() {
  const old = session
  session = null
  clearInterval(old?.timer)
  old?.controller.abort()
  old?.ws.close()
  $('#url').disabled = $('#token').disabled = false
  $('#connect').textContent = '连接'
  $('#socket').className = ''
  $('#socket').textContent = '未连接'
  $('#refresh').disabled = $('fieldset').disabled = true
  $('#cards').replaceChildren('连接 Ground 后查看设备')
  $('#participants').replaceChildren()
  $('#package').replaceChildren()
  $('#run').textContent = $('#services').textContent = '未连接'
  $('#count').textContent = ''
  previousRuns = null
  cards.clear()
  agents = {}
  feedback()
  telemetry()
}

function connect() {
  if (session) return disconnect()
  try {
    const address = new URL($('#url').value)
    if (!['http:', 'https:'].includes(address.protocol) || !$('#token').value) throw Error('请填写 HTTP(S) 地址与 Token')
    const url = address.origin
    const ws = new WebSocket(url.replace(/^http/, 'ws') + '/ws/ui')
    const owner = session = {url, ws, token:$('#token').value, controller:new AbortController(), seq:0}
    $('#url').disabled = $('#token').disabled = true
    $('#socket').textContent = '连接中'
    $('#connect').textContent = '断开'
    ws.onopen = () => ws.send(owner.token)
    ws.onclose = e => {
      if (session !== owner) return
      disconnect()
      log('WebSocket 断开 ' + e.code + (e.code === 1008 ? ' · 请核对 Token 和 Origin' : ''), true)
    }
    ws.onmessage = e => {
      if (session !== owner) return
      const {msg_type, payload} = JSON.parse(e.data)
      if (msg_type === 'ui.snapshot') {
        owner.ready = true
        $('#socket').textContent = 'WS 已连接'
        $('#socket').className = 'live'
        $('#refresh').disabled = $('fieldset').disabled = false
        $('#cards').replaceChildren()
        $('#events').replaceChildren()
        payload.recent_events.slice(-100).forEach(eventLine)
        render(payload)
        refresh(true)
        owner.timer = setInterval(refresh, 1500)
      } else if (msg_type === 'ui.telemetry_batch') {
        for (const [id, batch] of Object.entries(payload)) {
          if (agents[id]) Object.assign(agents[id], {telemetry:batch.sample, rtt_ms:batch.rtt_ms})
        }
        telemetry()
      } else if (msg_type === 'ui.event') {
        eventLine(payload)
        refresh()
      }
    }
  } catch (error) {
    log(error.message, true)
  }
}

$('#connect').onclick = connect
$('#refresh').onclick = () => refresh(true)
$('#package').onchange = () => feedback()
$('#check').onclick = () => submit(true)
$('#start').onclick = () => submit(false)
telemetry()
if (location.origin === 'http://127.0.0.1:5173') connect()
