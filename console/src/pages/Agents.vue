<template>
  <div class="page">
    <PageHeader icon="bot" eyebrow="Operations · 执行体" title="执行体" subtitle="本机已注册的 AI 执行体：启停、登录态与 CDP 通道集中查看。" />

    <div class="agent-toolbar">
      <button @click="load" class="tool-refresh">↻ 刷新</button>
      <span v-if="updated" class="tool-meta">更新于 {{ updated }}</span>
      <div class="tool-stats">
        <span><b>{{ nRun }}</b> 运行</span>
        <span><b>{{ agents.length }}</b> 注册</span>
        <span>默认 <b>{{ defName }}</b></span>
      </div>
    </div>

    <details class="login-tip">
      <summary>首次接入 / 登录说明</summary>
      <p>
        第一次使用：点卡片里的「启动 / 打开」把应用打开 → 在应用内登录你自己的账号
        （机器人舱不会代为登录，也不保存账号密码）→ 回到本页刷新。
        任务失败时先看错误提示：登录墙、模型失效、额度不足都有对应指引。
      </p>
    </details>

    <div v-if="loading" class="glass p-5"><el-skeleton :rows="6" animated /></div>
    <div v-else-if="error" class="glass p-5">
      <el-alert type="error" :title="error" show-icon />
    </div>
    <div v-else class="agent-grid">
      <article v-for="a in agents" :key="a.name" class="agent-card">
        <header class="agent-head">
          <span class="dot" :class="a.status?.running ? 'g' : (a.enabled ? 'y' : 'gy')"></span>
          <div class="agent-name">
            <b>{{ labelFor(a) }}</b>
            <small>{{ a.driver }}</small>
          </div>
          <span v-if="a.default" class="default-pill">默认</span>
          <label class="route-toggle">
            <input type="checkbox" :checked="a.enabled"
                   @change="doEnabled(a.name, $event.target.checked)" /> 参与路由
          </label>
        </header>

        <div class="agent-state">
          <span class="state-pill" :class="a.status?.running ? 'on' : 'off'">进程 {{ a.status?.running ? '✓' : '✗' }}</span>
          <span class="state-pill" :class="a.status?.cdp ? 'on' : 'off'">CDP {{ a.status?.cdp ? '✓' : '✗' }}</span>
          <span class="state-pill" :class="a.status?.visible ? 'on' : 'off'">可见 {{ a.status?.visible ? '✓' : '✗' }}</span>
          <span v-if="a.busy" class="busy-pill">● 执行中</span>
        </div>

        <p class="agent-desc">{{ a.description || '—' }}</p>

        <div v-if="a.latest_task" class="recent">
          <div class="recent-head"><span>最近任务</span><span>{{ relTime(a.latest_task.ts) }}</span></div>
          <div class="recent-prompt" :title="prettyText(a.latest_task.prompt)">{{ prettyText(a.latest_task.prompt) }}</div>
          <div class="recent-result">
            <span class="dot" :class="dotSm(a.latest_task.status)"></span>
            <span :title="prettyText(a.latest_task.reply)">{{ prettyText(a.latest_task.reply) || statusLabel(a.latest_task.status) }}</span>
          </div>
        </div>
        <div v-else class="recent recent-empty">
          <span>暂无任务记录</span>
          <small v-if="a.status?.running">若应用停在登录页，请先在应用内登录</small>
        </div>

        <details v-if="hasDetails(a)" class="agent-details">
          <summary>详情 · 模型 / 健康 / 本机会话</summary>
          <div v-if="a.model_prefix" class="detail-line">模型档 <b>{{ a.model_prefix }}</b></div>
          <div v-if="(a.models || []).length" class="mini-chips">
            <span v-for="m in (a.models || []).slice(0, 6)" :key="m" class="mini-chip">{{ m }}</span>
          </div>
          <div class="mini-chips">
            <span v-if="a.health" class="mini-chip" :class="a.health.ok ? 'ok' : 'bad'">
              健康 {{ a.health.ok ? '✓' : '✗' }}{{ a.health.code ? ' · ' + a.health.code : '' }}
            </span>
            <span v-if="a.checkin" class="mini-chip" :class="a.checkin.ok ? 'ok' : 'warn'">
              今日签到 {{ a.checkin.already ? '✓ 已签' : (a.checkin.ok ? '✓' : '✗') }}
              <span v-if="a.checkin.via"> · {{ a.checkin.via }}</span>
            </span>
          </div>
          <div v-if="scanFor(a.name).sessions.length" class="session-list">
            <div class="session-head">
              本机会话 {{ scanFor(a.name).total }}
              <span v-if="scanFor(a.name).live_ids.length">{{ scanFor(a.name).live_ids.length }} 活跃</span>
            </div>
            <div v-for="s in scanFor(a.name).sessions.slice(0, 3)" :key="s.id" class="session-row">
              <span class="dot" :class="s.live ? 'g' : s.phase === 'done' ? 'gy' : 'y'"></span>
              <span class="session-title" :title="s.title">{{ s.title }}</span>
              <span class="session-time">{{ relTime(s.updated) }}</span>
            </div>
          </div>
        </details>

        <footer class="agent-actions">
          <button @click="doCheckin(a.name)" :disabled="ops[a.name] === 'checkin'" class="act checkin">
            {{ ops[a.name] === 'checkin' ? '签到中…' : '签到' }}
          </button>
          <button @click="doStart(a.name)" :disabled="ops[a.name] === 'start'" class="act start">
            {{ ops[a.name] === 'start' ? '启动中…' : '▶ 启动 / 打开' }}
          </button>
          <button @click="doStop(a.name)" :disabled="ops[a.name] === 'stop'" class="act stop">
            {{ ops[a.name] === 'stop' ? '停止中…' : '■ 停止' }}
          </button>
        </footer>
      </article>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted } from 'vue'
import { ElMessage } from 'element-plus'
import PageHeader from '../components/PageHeader.vue'
import { api } from '../api.js'
import { relTime } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { maskPaths } from '../utils/text.js'

const agents = ref([])
const loading = ref(true)
const error = ref('')
const ops = ref({})
const updated = ref('')
const scan = ref({ agents: [] })

const nRun = computed(() => agents.value.filter(a => a.status?.running).length)
const defName = computed(() => {
  const a = agents.value.find(x => x.default)
  return a ? labelFor(a) : '—'
})

function labelFor(a) {
  return agentLabel(a.name)
}

function scanFor(name) {
  return (scan.value.agents || []).find(a => a.agent === name.toLowerCase())
    || { sessions: [], total: 0, live_ids: [] }
}

function hasDetails(a) {
  return Boolean(a.model_prefix || (a.models || []).length || a.health || a.checkin
    || scanFor(a.name).sessions.length)
}

function prettyText(s) {
  return maskPaths(s).replace(/\s+/g, ' ').trim()
}

let pollTimer = null
onMounted(() => {
  load()
  loadScan()
  pollTimer = setInterval(() => {
    if (!document.hidden) {
      load(true)
      loadScan()
    }
  }, 10000)
})
onUnmounted(() => { if (pollTimer) clearInterval(pollTimer) })

async function loadScan() {
  try {
    const r = await fetch('/api/agents-scan?n=6')
    if (r.ok) scan.value = await r.json()
  } catch { /* 扫描失败不影响主视图 */ }
}

async function load(silent = false) {
  if (!silent) {
    loading.value = true
    error.value = ''
  }
  try {
    const r = await api.agentsOverview()
    agents.value = (r.agents || []).sort((a, b) =>
      (b.default ? 1 : 0) - (a.default ? 1 : 0) || a.name.localeCompare(b.name))
    updated.value = new Date().toLocaleTimeString('zh-CN',
      { hour: '2-digit', minute: '2-digit', second: '2-digit' })
  } catch (e) {
    if (!silent) error.value = String(e)
  } finally {
    if (!silent) loading.value = false
  }
}

async function doStart(name) {
  ops.value[name] = 'start'
  let msg = ''
  try {
    const r = await api.agentStart(name)
    msg = r.message || r.state || '已启动'
    if (msg.includes('已就绪') || msg.includes('running')) msg += ' ✓'
  } catch (e) {
    msg = '失败: ' + String(e).slice(0, 80)
  }
  ops.value[name] = ''
  ElMessage({ message: `${labelFor({ name })} 启动: ${msg}`,
              type: msg.includes('失败') ? 'error' : 'success' })
  setTimeout(() => load(true), 1500)
}

async function doStop(name) {
  ops.value[name] = 'stop'
  let msg = ''
  try {
    const r = await api.agentStop(name)
    msg = r.message || (r.stopped ? '已停止' : '当前无运行回合')
  } catch (e) {
    msg = '失败: ' + String(e).slice(0, 80)
  }
  ops.value[name] = ''
  ElMessage({ message: `${labelFor({ name })} 停止: ${msg}`,
              type: msg.includes('失败') ? 'error' : 'info' })
  setTimeout(() => load(true), 1500)
}

async function doCheckin(name) {
  ops.value[name] = 'checkin'
  try {
    const r = await fetch(`/api/checkin/${name}`)
    const d = await r.json()
    const res = d.result || {}
    if (res.ok) {
      const bits = []
      if (res.already) bits.push('已签')
      if (res.reward) bits.push(`+${res.reward}`)
      if (res.credit) bits.push(`+${res.credit}`)
      if (res.streak) bits.push(`连${res.streak}`)
      ElMessage({ message: `${labelFor({ name })} 签到: ${bits.join(' ') || res.note || '完成'}`,
                  type: 'success' })
    } else {
      ElMessage({ message: `${labelFor({ name })} 签到: ${res.err || res.note || '失败'}`,
                  type: 'warning' })
    }
  } catch (e) {
    ElMessage({ message: `${labelFor({ name })} 签到失败: ${String(e).slice(0, 80)}`,
                type: 'error' })
  }
  ops.value[name] = ''
  setTimeout(() => load(true), 2000)
}

async function doEnabled(name, enabled) {
  let msg = ''
  try {
    const r = await api.agentEnabled(name, enabled)
    msg = r.message || (enabled ? '已参与路由' : '已停用路由')
  } catch (e) {
    msg = '失败: ' + String(e).slice(0, 80)
  }
  ElMessage({ message: `${labelFor({ name })} 路由: ${msg}`,
              type: msg.includes('失败') ? 'error' : 'success' })
  setTimeout(() => load(true), 800)
}

function dotSm(s) {
  if (s === 'done') return 'g'
  if (s === 'failed') return 'r'
  return 'y'
}

function statusLabel(s) {
  return {
    confirm: '待确认', pending: '排队中', dispatching: '派发中',
    running: '执行中', awaiting_input: '等待指令', paused: '已暂停',
    done: '完成', failed: '失败', cancelled: '已取消'
  }[s] || s
}
</script>

<style scoped>
.agent-toolbar {
  display: flex;
  align-items: center;
  gap: 12px;
  margin: -6px 0 12px;
}
.tool-refresh {
  padding: 5px 9px;
  border: 1px solid var(--border);
  border-radius: 7px;
  color: var(--fg-muted);
  font-size: 12px;
  transition: var(--t);
}
.tool-refresh:hover { color: var(--fg); border-color: var(--border-strong); }
.tool-meta { color: var(--fg-faint); font-size: 11px; }
.tool-stats {
  margin-left: auto;
  display: flex;
  gap: 18px;
  color: var(--fg-dim);
  font-size: 11.5px;
}
.tool-stats b { color: var(--fg); font-weight: 600; }

.login-tip {
  margin: 0 0 16px;
  padding: 9px 12px;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: rgb(var(--ink) / 0.025);
  color: var(--fg-dim);
  font-size: 11.5px;
  line-height: 1.7;
}
.login-tip summary { cursor: pointer; color: var(--fg-muted); }
.login-tip p { margin: 7px 0 0; }

.agent-grid {
  display: grid;
  grid-template-columns: repeat(auto-fill, minmax(320px, 1fr));
  gap: 14px;
}
.agent-card {
  display: flex;
  flex-direction: column;
  min-height: 300px;
  padding: 17px 18px 14px;
  border: 1px solid var(--border);
  border-radius: 13px;
  background: var(--bg-card);
  box-shadow: var(--shadow-panel);
}
.agent-head { display: flex; align-items: center; gap: 9px; }
.agent-name { display: flex; align-items: baseline; gap: 7px; min-width: 0; }
.agent-name b { font-size: 13.5px; font-weight: 600; color: var(--fg); }
.agent-name small { color: var(--fg-faint); font: 10px var(--mono); }
.default-pill {
  padding: 2px 6px;
  border: 1px solid var(--accent-line);
  border-radius: 4px;
  color: var(--accent);
  background: var(--accent-fill);
  font-size: 9.5px;
}
.route-toggle {
  margin-left: auto;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  color: var(--fg-dim);
  font-size: 10.5px;
  cursor: pointer;
}
.route-toggle input { accent-color: var(--accent); }
.agent-state { display: flex; flex-wrap: wrap; gap: 5px; margin-top: 11px; }
.state-pill {
  padding: 2px 6px;
  border: 1px solid var(--border-faint);
  border-radius: 4px;
  color: var(--fg-faint);
  font: 10px var(--mono);
}
.state-pill.on { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 28%, transparent); background: var(--ok-soft); }
.state-pill.off { color: var(--fg-faint); }
.busy-pill { color: var(--accent); font-size: 10.5px; }
.agent-desc {
  margin: 10px 0 0;
  min-height: 34px;
  color: var(--fg-muted);
  font-size: 11.5px;
  line-height: 1.55;
}
.recent {
  margin-top: 11px;
  padding: 9px 10px;
  border: 1px solid var(--border-faint);
  border-radius: 8px;
  background: rgb(var(--ink) / 0.025);
}
.recent-head { display: flex; color: var(--fg-faint); font-size: 10px; }
.recent-head span:last-child { margin-left: auto; }
.recent-prompt {
  margin-top: 4px;
  overflow: hidden;
  color: var(--fg-muted);
  font-size: 11.5px;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.recent-result { display: flex; align-items: center; gap: 5px; margin-top: 4px; min-width: 0; color: var(--fg-dim); font-size: 10.5px; }
.recent-result span:last-child { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.recent-empty { display: flex; align-items: baseline; gap: 8px; color: var(--fg-faint); font-size: 11px; }
.recent-empty small { color: var(--fg-faint); font-size: 10px; }
.agent-details { margin-top: 9px; color: var(--fg-dim); font-size: 10.5px; }
.agent-details summary { cursor: pointer; color: var(--fg-faint); }
.agent-details summary:hover { color: var(--fg-muted); }
.detail-line { margin-top: 7px; }
.detail-line b { color: var(--fg-muted); font-weight: 500; }
.mini-chips { display: flex; flex-wrap: wrap; gap: 4px; margin-top: 6px; }
.mini-chip {
  padding: 2px 5px;
  border: 1px solid var(--border-faint);
  border-radius: 4px;
  color: var(--fg-faint);
  font-size: 9.5px;
}
.mini-chip.ok { color: var(--ok); border-color: color-mix(in srgb, var(--ok) 25%, transparent); }
.mini-chip.bad { color: var(--bad); border-color: color-mix(in srgb, var(--bad) 25%, transparent); }
.mini-chip.warn { color: var(--warn); border-color: color-mix(in srgb, var(--warn) 25%, transparent); }
.session-list { margin-top: 8px; padding-top: 7px; border-top: 1px solid var(--border-faint); }
.session-head { color: var(--fg-faint); font-size: 10px; }
.session-head span { margin-left: 6px; color: var(--ok); }
.session-row { display: flex; align-items: center; gap: 5px; margin-top: 5px; min-width: 0; }
.session-title { overflow: hidden; color: var(--fg-muted); text-overflow: ellipsis; white-space: nowrap; }
.session-time { margin-left: auto; color: var(--fg-faint); white-space: nowrap; }
.agent-actions { display: flex; gap: 6px; margin-top: auto; padding-top: 13px; border-top: 1px solid var(--border-faint); }
.act {
  padding: 5px 8px;
  border: 1px solid var(--border-faint);
  border-radius: 6px;
  font-size: 10.5px;
  transition: var(--t);
}
.act:hover { border-color: var(--border-strong); }
.act.checkin { color: var(--accent); background: var(--accent-fill); }
.act.start { color: var(--ok); background: var(--ok-soft); }
.act.stop { margin-left: auto; color: var(--bad); background: var(--bad-soft); }
</style>
