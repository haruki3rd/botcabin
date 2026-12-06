// 统一 API 层:管理台全部数据来源(数据契约见 CONSOLE-UI-PRODUCT-PLAN §五)
async function get(path) {
  const r = await fetch(path)
  if (!r.ok) throw new Error(`HTTP ${r.status}: ${path}`)
  return r.json()
}

async function post(path, body) {
  const r = await fetch(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Requested-With': 'xiaozhi-local' },
    body: JSON.stringify(body || {})
  })
  if (!r.ok) throw new Error(`HTTP ${r.status}: ${path}`)
  return r.json()
}

export const api = {
  // 状态与首页
  status: () => get('/api/status'),
  selfcheck: () => get('/api/selfcheck'),
  repair: (item) => post('/api/repair', { item }),
  // 任务
  tasks: (params = {}) => {
    const q = new URLSearchParams(params).toString()
    return get('/api/tasks' + (q ? '?' + q : ''))
  },
  taskStatus: (task_id) => post('/api/tasks/status', { task_id }),
  followUp: (task_id, text) => post('/api/follow_up', { task_id, text }),
  redeliver: (task_id, agent) => post('/api/tasks/redeliver', { task_id, agent }),
  confirmTask: (id, ok) => post('/api/tasks/confirm', { id, ok }),
  dispatch: (text, agent, effort, model) =>
    post('/api/tasks/dispatch', { text, agent, effort, model }),
  // 控制面 (2026-11-30)
  stopTask: (task_id) => post('/api/tasks/control', { op: 'stop', task_id }),
  pauseTask: (task_id) => post('/api/tasks/control', { op: 'pause', task_id }),
  resumeTask: (task_id) => post('/api/tasks/control', { op: 'resume', task_id }),
  // 执行体
  agentsOverview: () => get('/api/agents-overview'),
  agentEnabled: (agent, enabled) => post('/api/agents/enabled', { agent, enabled }),
  agentStart: (agent) => post(`/api/agents/${agent}/start`),
  agentStop: (agent) => post(`/api/agents/${agent}/stop`),
  agentHealth: () => get('/api/agent_health'),
  models: () => get('/api/models'),
  // 会话与用量
  usage: (days = 7) => get(`/api/usage?days=${days}`),
  sessions: (params = {}) => {
    const q = new URLSearchParams(params).toString()
    return get('/api/sessions' + (q ? '?' + q : ''))
  },
  // 插件
  plugins: () => get('/api/plugins'),
  pluginImport: (manifest) => post('/api/plugins/import', { manifest }),
  pluginToggle: (name, enabled) => post('/api/plugins/toggle', { name, enabled }),
  pluginScan: (extraExes) => post('/api/plugins/scan', extraExes ? { extra_exes: extraExes } : {}),
  pluginImportBatch: (manifests) => post('/api/plugins/import_batch', { manifests }),
  // onboard
  onboardReport: () => get('/api/onboard/report'),
  onboardRun: (full = false) => post('/api/onboard/run', { full }),
  // 设置/接入(2026-12-04 设置页真实化)
  status: () => get('/api/status'),
  pair: (code) => post('/api/pair', { code }),
  startDaemon: () => post('/api/start', {}),
  autostart: (enabled) => post('/api/autostart', { enabled }),
  // 手动接入点(ws/wss, 或纯 token): 服务端会做一次真实握手测试
  saveEndpoint: (endpoint) => post('/api/save', { endpoint }),
  // 诊断
  netdiag: () => get('/api/netdiag'),
  installVerify: () => get('/api/install_verify'),
  logsTail: (n = 200) => get(`/api/logs/tail?n=${n}`)
}
