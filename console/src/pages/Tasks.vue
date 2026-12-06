<template>
  <div class="page">
    <PageHeader icon="tasks" eyebrow="Operations · 任务" title="任务中心" subtitle="全生命周期可见 · 控制面 · 分叉待选" />
    <div class="flex gap-2 mb-5 flex-wrap">
      <button v-for="t in tabs" :key="t.key" @click="cur = t.key"
              class="px-3 py-1.5 rounded-lg text-sm transition-all"
              :class="cur === t.key ? 'bg-cyan-500/15 text-cyan-400 border border-cyan-500/30'
                      : 'text-white/50 hover:text-white/80 border border-transparent'">
        {{ t.label }} <span class="ml-1 text-xs opacity-60">{{ counts[t.key] || 0 }}</span>
      </button>
      <button @click="load" class="ml-auto px-3 py-1.5 rounded-lg text-sm
              text-white/40 hover:text-white/70 transition-all">↻ 刷新</button>
    </div>

    <!-- 新建任务: 对话式派发(参考 Manus/Devin 任务框形态, 2026-12-04)
         走统一闸门: preflight/隔离/意图分类全生效; 异步受理即时回执 -->
    <div class="composer glass mb-3">
      <div class="composer-row">
        <span class="composer-spark">✦</span>
        <textarea ref="composerEl" v-model="newText" rows="2" enterkeyhint="send"
                  placeholder="描述你的任务…例如:帮我把 wb_tasks 目录按类型整理,并生成一份清单文件"
                  class="composer-input" @keydown.enter.exact.prevent="doDispatch"></textarea>
      </div>
      <div class="composer-foot">
        <select v-model="newAgent" class="agent-chip"
                :class="{ active: newAgent }" title="选择执行体;默认=按任务自动路由">
          <option value="">自动路由</option>
          <option v-for="a in agentList" :key="a" :value="a">{{ agentLabel(a) }}</option>
        </select>
        <select v-if="effortOpts.length" v-model="newEffort" class="agent-chip"
                :class="{ active: newEffort }" :title="effortTitle">
          <option value="">推理·自动</option>
          <option v-for="o in effortOpts" :key="o.v" :value="o.v">{{ o.l }}</option>
        </select>        <span class="composer-note">回车发送 · 交给最适合的执行体</span>
        <button @click="doDispatch" :disabled="!newText.trim() || dispatching"
                class="send-btn">
          {{ dispatching ? '受理中…' : '发送 ➤' }}</button>
      </div>
      <div v-if="dispatchMsg" class="composer-msg"
           :class="dispatchOk ? 'ok' : 'bad'">
        <router-link v-if="dispatchOk && lastTaskId" :to="'/tasks'"
                     @click="openLast(lastTaskId)" class="msg-link">{{ dispatchMsg }}</router-link>
        <template v-else>{{ dispatchMsg }}</template>
      </div>
    </div>
    <!-- 快速开始(输入为空时显示) -->
    <div v-if="!newText.trim()" class="quick-row mb-4">
      <span class="quick-label">快速开始:</span>
      <button v-for="e in examples" :key="e.label" class="quick-chip"
              @click="newText = e.text; cur = 'running'">{{ e.label }}</button>
    </div>

    <div v-if="loading" class="glass p-5"><el-skeleton :rows="5" animated /></div>
    <div v-else-if="error" class="glass p-5">
      <el-alert type="error" :title="error" show-icon />
    </div>
    <div v-else-if="!filtered.length" class="empty-state glass">
      <span class="empty-mark" aria-hidden="true">✦</span>
      <b>{{ emptyText[cur] }}</b>
      <p>{{ emptyHint[cur] }}</p>
      <div class="empty-actions">
        <button class="empty-primary" @click="focusComposer">发一个任务</button>
        <button v-if="cur !== 'done' && counts.done" class="empty-ghost"
                @click="cur = 'done'">查看历史 {{ counts.done }}</button>
        <button v-if="cur !== 'running' && counts.running" class="empty-ghost"
                @click="cur = 'running'">进行中 {{ counts.running }}</button>
      </div>
    </div>
    <div v-else class="space-y-2">
      <div v-for="t in filtered" :key="t.task_id + t.ts"
           class="task-card glass" @click="openConv(t)">
        <!-- 头行: 状态胶囊 + 自动标题 + agent/时间 -->
        <div class="tc-head">
          <span class="st-pill" :class="'st-' + t.status">
            <i v-if="['running','dispatching'].includes(t.status)" class="st-dot"></i>
            {{ statusLabel(t.status) }}</span>
          <span class="tc-title" :title="maskPaths(t.prompt)">{{ taskTitle(t) }}</span>
          <!-- C2 内联审批: confirm/pending 卡上直接裁决 -->
          <template v-if="['confirm','pending'].includes(t.status)">
            <button @click.stop="doConfirm(t.task_id, true)" title="确认执行"
                    class="tc-act ok">✓ 执行</button>
            <button @click.stop="doConfirm(t.task_id, false)" title="拒绝关闭"
                    class="tc-act bad">✖ 拒绝</button>
          </template>
          <span class="tc-meta">
            <span class="agent-chip2">{{ agentLabel(t.agent) }}</span>
            <span v-if="t.effort" class="effort-chip"
                  :title="'推理强度 ' + t.effort">{{ effortLabel(t.effort) }}</span>
            <span v-if="['running','dispatching'].includes(t.status)"
                  class="tc-elapsed" :title="'开单 ' + fmtClock(t.ts)">
              {{ liveElapsed(t.ts) }}</span>
            <span v-else>{{ fmtTs(t.ts) }}</span>
          </span>
        </div>
        <!-- 次要行: 最近回复预览(单行) / 错误码 + 人话指引 -->
        <div v-if="t.error_code" class="tc-sub">
          <span class="text-red-400">{{ t.error_label || t.error_code }}</span>
          <span class="text-white/30">·</span>
          <span class="truncate" :title="maskPaths(t.error_hint || t.reply)">
            {{ maskPaths(t.error_hint) || maskPaths(t.reply).slice(0, 100) }}</span>
        </div>
        <div v-else-if="t.reply" class="tc-sub"
             @click.stop="expanded[t.task_id] = !expanded[t.task_id]">
          {{ maskPaths(t.reply).slice(0, 110) }}
          <span v-if="t.reply.length > 110 && !expanded[t.task_id]"
                class="text-cyan-400/50">…</span>
        </div>
        <!-- 次要行: task_id + 模型(最弱化) -->
        <div class="tc-id" :title="t.task_id">
          {{ t.task_id }}<span v-if="t.model"> · {{ t.model }}</span>
        </div>
        <!-- hover 操作(运行/暂停/重派) -->
        <div class="tc-ops">
          <button v-if="['running','dispatching'].includes(t.status)"
                  @click.stop="doControl(t.task_id, 'stop')"
                  class="tc-btn bad">■ 停止</button>
          <button v-if="['running','dispatching'].includes(t.status)"
                  @click.stop="doControl(t.task_id, 'pause')"
                  class="tc-btn">⏸ 暂停</button>
          <button v-if="t.status === 'paused'"
                  @click.stop="doControl(t.task_id, 'resume')"
                  class="tc-btn ok">▶ 继续</button>
          <button v-if="['failed','cancelled'].includes(t.status)"
                  @click.stop="doRedeliver(t)"
                  class="tc-btn">↻ 重派</button>
        </div>
        <!-- fork 跟进输入(需要用户裁决时内嵌) -->
        <div v-if="t.status === 'awaiting_input'" class="tc-follow"
             @click.stop>
          <input v-model="fuText[t.task_id]" type="text" placeholder="回复它的问题,或输入跟进指令…"
                 class="tc-follow-input"
                 @keyup.enter="doFollowUp(t.task_id)" />
          <button @click="doFollowUp(t.task_id)"
                  :disabled="!fuText[t.task_id]?.trim()"
                  class="send-btn" style="padding: 5px 14px;">回复</button>
        </div>
        <!-- 展开的完整回复 -->
        <div v-if="expanded[t.task_id] && t.reply" class="tc-full"
             @click.stop>
          <div class="conv-md" v-html="renderMd(maskPaths(t.reply))"></div>
        </div>
        <!-- 任务过程工作区(参考 Manus/Devin 任务详情: 过程 stepper + 对话流) -->
        <div v-if="convOpen[t.task_id]" class="ws mt-3 rounded-xl
             bg-black/20 border border-white/10 p-4 space-y-4 max-h-[520px] overflow-y-auto"
             @click.stop>
          <div class="ws-head">
            <span class="ws-title">{{ taskTitle(t) }}</span>
            <span class="st-pill" :class="'st-' + t.status">{{ statusLabel(t.status) }}</span>
            <span class="ws-close" @click="convOpen[t.task_id] = false">✕</span>
          </div>
          <!-- 过程 stepper: 受理 → 派发 → 执行 → 结果 -->
          <div class="ws-steps">
            <div class="ws-step done">
              <span class="ws-node">✓</span>
              <span class="ws-label">受理<small>{{ fmtClock(t.created_ts || t.ts) }}</small></span>
            </div>
            <i class="ws-line done"></i>
            <div class="ws-step" :class="t.agent ? 'done' : ''">
              <span class="ws-node">{{ t.agent ? '✓' : '·' }}</span>
              <span class="ws-label">派发<small>{{ t.agent ? agentLabel(t.agent) : '待路由' }}</small></span>
            </div>
            <i class="ws-line" :class="t.turns ? 'done' : 'idle'"></i>
            <div class="ws-step"
                 :class="t.turns ? 'done' : (['running','dispatching'].includes(t.status) ? 'active' : '')">
              <span class="ws-node">{{ t.turns ? '✓' : (['running','dispatching'].includes(t.status) ? '◌' : '·') }}</span>
              <span class="ws-label">执行<small>{{ t.turns ? t.turns + ' 轮' :
                    (['running','dispatching'].includes(t.status) ? liveElapsed(t.ts) : '未开始') }}</small></span>
            </div>
            <i class="ws-line" :class="terminal(t.status) ? 'done' : 'idle'"></i>
            <div class="ws-step" :class="terminal(t.status) ? ['failed'].includes(t.status) ? 'bad' : 'done' : (t.status === 'awaiting_input' ? 'active' : '')">
              <span class="ws-node">{{ terminal(t.status) ? (t.status === 'failed' ? '✗' : '✓') : (t.status === 'awaiting_input' ? '?' : '·') }}</span>
              <span class="ws-label">结果<small>{{ terminal(t.status) ? fmtClock(t.updated_ts) :
                    (t.status === 'awaiting_input' ? '等你指令' : '进行中') }}</small></span>
            </div>
          </div>
          <!-- 对话流 -->
          <div class="ws-chat">
            <div class="flex justify-end">
              <div class="max-w-[80%] px-3 py-2 rounded-2xl rounded-br-sm
                          bg-cyan-500/15 border border-cyan-500/25 text-sm text-white/85
                          whitespace-pre-wrap">{{ maskPaths(t.prompt) || '(无文本)' }}</div>
            </div>
            <div class="flex justify-start">
              <div v-if="t.reply" class="max-w-[85%] px-3 py-2 rounded-2xl rounded-bl-sm
                          bg-white/5 border border-white/10 text-sm text-white/75
                          conv-md" v-html="renderMd(t.reply)"></div>
              <div v-else class="px-3 py-2 text-xs text-white/30">
                {{ ['done'].includes(t.status) ? '(无回复文本)' : '执行中…' }}
              </div>
            </div>
            <div v-if="t.follow_ups_queued" class="text-[10px] text-amber-400/60 pl-1">
              ↳ {{ t.follow_ups_queued }} 条跟进指令排队中,将自动续发
            </div>
          </div>
        </div>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import PageHeader from '../components/PageHeader.vue'
import { api } from '../api.js'
import { relTime, dur, fmtClock } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { maskPaths } from '../utils/text.js'

const tabs = [
  { key: 'confirm', label: '待确认' },
  { key: 'running', label: '进行中' },
  { key: 'fork', label: '需你选择' },
  { key: 'paused', label: '已暂停' },
  { key: 'done', label: '历史' },
]
const cur = ref('confirm')
const tasks = ref([])
const loading = ref(true)
const error = ref('')
const fuText = ref({})
const expanded = ref({})
const convOpen = ref({})
// 新建任务投递(2026-12-02; v2 2026-12-04 对话式+异步受理)
const newText = ref('')
const newAgent = ref('')
const newEffort = ref('')
const dispatching = ref(false)
const composerEl = ref(null)

// 各执行体推理档位(2026-12-05 逐端实测, 与 NewTask 同一份口径):
//   豆包=独立五档 / Qoder=档位即强度 / WB=原生三档;
//   Trae·CB·抖音=无独立档位(实测: 控件不存在或被账号态禁用) → 显式空数组,
//   不再回落到"低/中/高"假档位芯片。
const EFFORT_OPTS = {
  doubao: [
    { v: 'low', l: '低' }, { v: 'medium', l: '中' },
    { v: 'high', l: '高' }, { v: 'ultra', l: '极高' },
    { v: 'max', l: '最高' }
  ],
  workbuddy: [
    { v: 'low', l: '快速 0.15x' },
    { v: 'medium', l: '均衡 0.50x' },
    { v: 'high', l: '极致 1.00x' }
  ],
  qoder: [
    { v: 'low', l: '低·经济' }, { v: 'medium', l: '中·快速' },
    { v: 'high', l: '高·极致' }
  ],
  trae: [],
  codebuddy: [],
  douyin: [],
  doubaox: []
}
const effortOpts = computed(() =>
  Object.prototype.hasOwnProperty.call(EFFORT_OPTS, newAgent.value)
    ? EFFORT_OPTS[newAgent.value]
    : [
    { v: 'low', l: '低' },
    { v: 'medium', l: '中' },
    { v: 'high', l: '高' }
  ])
const effortTitle = computed(() =>
  newAgent.value === 'doubao' ? '豆包独立推理强度五档'
  : newAgent.value === 'workbuddy' ? 'WB 原生推理档位(快速/均衡/极致)'
  : newAgent.value === 'qoder' ? 'Qoder 档位即强度(免费账号模型失效暂不可切)'
  : '该执行体无独立推理开关, 由模型档位承载; 派发时尽力映射')
// 档位清单变空时清掉残留选择, 避免隐藏芯片仍把 effort 发出去
watch(effortOpts, (opts) => { if (!opts.length) newEffort.value = '' })
const dispatchMsg = ref('')
const dispatchOk = ref(false)
const lastTaskId = ref('')
const agentList = ['workbuddy', 'codebuddy', 'trae', 'qoder', 'doubao',
  'doubaox', 'openai-compat']
// 快速开始示例(参考主流任务框: 空态给可点的样例, 降低白屏焦虑)
const examples = [
  { label: '写文件', text: '在 wb_tasks 目录创建 notes.md,写 3 条今日工作笔记,完成后报出文件路径和行数。' },
  { label: '快速问答', text: '用执行体回答:128 乘以 4 等于几?只回答数字' },
  { label: '目录整理', text: '列出 wb_tasks/landing 目录下的文件,按修改时间排序,只报文件名。' },
  { label: '长任务', text: '写入数字 1 到 20 每行一个,每写 5 个停 3 秒,写完报总行数。' },
]

async function doDispatch() {
  const text = newText.value.trim()
  if (!text || dispatching.value) return
  dispatching.value = true
  dispatchMsg.value = ''
  try {
    // v2: 服务端异步受理, 立即返回 task_id; 执行进度轮询跟踪
    const r = await api.dispatch(text, newAgent.value || undefined,
                                 newEffort.value || undefined)
    dispatchOk.value = !!r.get_ok !== false && r.ok !== false
    lastTaskId.value = r.task_id || ''
    dispatchMsg.value = dispatchOk.value
      ? ('已受理 ' + (r.task_id || '') + ' — 执行中, 下方自动跟踪')
      : (r.message || '受理失败')
    if (dispatchOk.value) {
      newText.value = ''
      cur.value = 'running'          // 直接切到进行中, 用户看到任务起步
      setTimeout(() => load(true), 800)
      setTimeout(() => load(true), 3000)
    }
  } catch (e) {
    dispatchOk.value = false
    dispatchMsg.value = String(e).slice(0, 120)
  } finally { dispatching.value = false }
}

function openLast(tid) {
  const t = tasks.value.find(x => x.task_id === tid)
  if (t) openConv(t)
}

// C3 自动刷新(5s, 页面不可见时暂停 — 照 EXECUTION-PLAN M2-C3)
let pollTimer = null
function startPolling() {
  if (pollTimer) return
  pollTimer = setInterval(() => {
    if (!document.hidden) load(true)
  }, 5000)
}
function stopPolling() {
  if (pollTimer) { clearInterval(pollTimer); pollTimer = null }
}
onMounted(() => { load(); startPolling() })
onUnmounted(stopPolling)

// C1 轻量 markdown(转义优先, 支持代码块/行内码/粗体/换行 — 零依赖)
function escapeHtml(s) {
  return s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
}
function renderMd(src) {
  if (!src) return ''
  const esc = escapeHtml(src)
  const blocks = []
  // 代码块先摘出
  const withCode = esc.replace(/```(\w*)\n([\s\S]*?)```/g, (_, lang, code) => {
    blocks.push('<pre class="bg-black/40 rounded-lg p-2 my-1 overflow-x-auto'
                + ' text-xs font-mono text-cyan-200/90">'
                + code.replace(/\n$/, '') + '</pre>')
    return '\u0000CB' + (blocks.length - 1) + '\u0000'
  })
  const inline = withCode
    .replace(/`([^`\n]+)`/g,
             '<code class="bg-white/10 rounded px-1 text-cyan-200/90">$1</code>')
    .replace(/\*\*([^*\n]+)\*\*/g, '<strong class="text-white/90">$1</strong>')
    .replace(/\n/g, '<br/>')
  return inline.replace(/\u0000CB(\d+)\u0000/g, (_, i) => blocks[+i])
}

function openConv(t) {
  convOpen.value[t.task_id] = !convOpen.value[t.task_id]
}

// C2 内联审批
async function doConfirm(taskId, ok) {
  try {
    const r = await api.confirmTask(taskId, ok)
    ElMessage({ message: (r && r.message) || (ok ? '已确认执行' : '已拒绝'), type: 'success' })
  } catch (e) { ElMessage({ message: '操作失败: ' + String(e).slice(0, 80), type: 'error' }) }
  setTimeout(() => load(true), 800)
}

// A13 失败重派
async function doRedeliver(t) {
  try {
    const r = await api.redeliver(t.task_id, t.agent || undefined)
    ElMessage({ message: '已重派: ' + (r.new_task_id || ''), type: 'success' })
  } catch (e) { ElMessage({ message: '重派失败: ' + String(e).slice(0, 80), type: 'error' }) }
  setTimeout(() => load(true), 1500)
}

const filtered = computed(() => {
  if (cur.value === 'confirm')
    return tasks.value.filter(t => ['confirm', 'pending'].includes(t.status))
  if (cur.value === 'fork')
    return tasks.value.filter(t => t.status === 'awaiting_input' && t.fork_pending)
  if (cur.value === 'paused')
    return tasks.value.filter(t => t.status === 'paused')
  if (cur.value === 'running')
    // v2 修复(2026-12-04): 与 counts.running 对齐, awaiting_input 也列出
    // (此前计数含 awaiting 但列表排除 → 任务"隐形", 计 19 条实际看不到)
    return tasks.value.filter(t => ['running', 'dispatching', 'awaiting_input'].includes(t.status))
  return tasks.value.filter(t => ['done', 'failed', 'cancelled'].includes(t.status))
})

const counts = computed(() => ({
  confirm: tasks.value.filter(t => ['confirm','pending'].includes(t.status)).length,
  fork: tasks.value.filter(t => t.status === 'awaiting_input' && t.fork_pending).length,
  running: tasks.value.filter(t => ['running','dispatching','awaiting_input'].includes(t.status)).length,
  paused: tasks.value.filter(t => t.status === 'paused').length,
  done: tasks.value.filter(t => ['done','failed','cancelled'].includes(t.status)).length,
}))

const emptyText = {
  confirm: '没有需要确认的任务', fork: '没有需要你选择的分叉任务',
  running: '没有正在执行的任务', paused: '没有暂停的任务',
  done: '还没有已完成的任务'
}
const emptyHint = {
  confirm: '新任务会先停在这里，等你确认执行；也可以直接在看板里批准。',
  fork: '执行体需要你补充信息时，会出现在这里。',
  running: '从上方输入框派发任务，进度会在这里实时更新。',
  paused: '暂停的任务会保留在这里，随时可以继续。',
  done: '完成、失败和取消的任务会归档在这里。'
}
function focusComposer() {
  window.scrollTo({ top: 0, behavior: 'smooth' })
  setTimeout(() => composerEl.value?.focus(), 120)
}

function dotClass(s) {
  if (s === 'done') return 'g'
  if (s === 'failed') return 'r'
  if (['running','awaiting_input','confirm','pending','paused'].includes(s)) return 'y'
  return 'gy'
}
function statusLabel(s) {
  return { confirm:'待确认', pending:'排队中', dispatching:'派发中',
           running:'执行中', awaiting_input:'等待指令', paused:'已暂停',
           done:'完成', failed:'失败', cancelled:'已取消' }[s] || s
}
// 自动标题(参考 Manus/Devin 会话卡): 剥模板前缀, 取第一行, 截 28 字
function taskTitle(t) {
  let s = maskPaths(t.prompt).trim()
  s = s.replace(/^(协助开发任务|实际任务|接力任务|快速任务)[:：]\s*/i, '')
  s = s.replace(/^(用|让)\s*\S+\s*(回答|执行)[:：]\s*/i, '')
  s = s.split('\n')[0]
  return s.length > 30 ? s.slice(0, 30) + '…' : (s || t.task_id)
}
function statusColor(s) {
  if (s === 'done') return 'text-emerald-400'
  if (s === 'failed') return 'text-red-400'
  if (['running','awaiting_input'].includes(s)) return 'text-cyan-400'
  if (s === 'paused') return 'text-amber-400'
  return 'text-white/40'
}
// 统一格式化层(fmt.js): 页面不再自写时间/时长/数字口径
function fmtTs(ts) {
  return relTime(ts)
}
// 运行中任务实时已运行时长(5s 轮询刷新; 过程管理可视化, 2026-12-04)
function liveElapsed(ts) {
  if (!ts) return ''
  return dur(Date.now() / 1000 - ts)
}
// 终态判定(过程 stepper 用)
function terminal(s) {
  return ['done', 'failed', 'cancelled'].includes(s)
}
// 推理强度中文标签(M-7, 去 emoji 双主题适配)
function effortLabel(e) {
  return { low: '低', medium: '中', high: '高',
           ultra: '极高', max: '最高' }[e] || e
}

async function doFollowUp(taskId) {
  const text = (fuText.value[taskId] || '').trim()
  if (!text) return
  try { await api.followUp(taskId, text); fuText.value[taskId] = '' } catch(e) {}
  setTimeout(load, 1000)
}

async function doControl(taskId, op) {
  try {
    if (op === 'stop') { const r = await api.stopTask(taskId); ElMessage({ message: (r && r.message) || '停止指令已发', type: r && r.stopped ? 'success' : 'info' }) }
    else if (op === 'pause') { const r = await api.pauseTask(taskId); ElMessage({ message: (r && r.message) || '已暂停', type: 'info' }) }
    else if (op === 'resume') { const r = await api.resumeTask(taskId); ElMessage({ message: (r && r.message) || '已继续', type: 'success' }) }
  } catch (e) { ElMessage({ message: '操作失败: ' + String(e).slice(0, 80), type: 'error' }) }
  setTimeout(load, 1500)
}

async function load(silent = false) {
  if (!silent) { loading.value = true; error.value = '' }
  try {
    const r = await api.tasks()
    tasks.value = (r.tasks || []).sort((a, b) => (b.ts || 0) - (a.ts || 0))
  } catch(e) { if (!silent) error.value = String(e) }
  finally { if (!silent) loading.value = false }
}
</script>

<style scoped>
/* ---- 会话卡(参考 Manus/Devin 任务列表, 2026-12-04) ---- */
.task-card {
  padding: 12px 16px;
  cursor: pointer;
  transition: border-color 0.15s ease, background 0.15s ease;
}
.task-card:hover {
  border-color: var(--border-strong);
  background: rgb(var(--ink) / 0.03);
}
.tc-head {
  display: flex;
  align-items: center;
  gap: 10px;
  min-width: 0;
}
.st-pill {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 5px;
  font-size: 10.5px;
  padding: 2px 9px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
  color: var(--fg-dim);
  font-family: var(--mono);
}
.st-dot {
  width: 5px;
  height: 5px;
  border-radius: 50%;
  background: var(--fg);
  animation: stpulse 1.2s ease-in-out infinite;
}
@keyframes stpulse {
  0%, 100% { opacity: 1; }
  50% { opacity: 0.3; }
}
.st-running, .st-dispatching {
  color: var(--fg);
  border-color: var(--border-strong);
  background: var(--bg-active);
}
.st-awaiting_input {
  color: var(--warn);
  border-color: var(--border);
  background: var(--warn-soft);
}
.st-done {
  color: var(--ok);
  border-color: var(--border);
  background: var(--ok-soft);
}
.st-failed {
  color: var(--bad);
  border-color: var(--border);
  background: var(--bad-soft);
}
.st-cancelled, .st-paused, .st-pending, .st-confirm {
  color: rgb(var(--ink) / 0.45);
}
.tc-title {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-meta {
  flex: none;
  display: flex;
  align-items: center;
  gap: 8px;
  font-size: 11px;
  color: rgb(var(--ink) / 0.35);
}
.tc-elapsed {
  font-family: var(--mono);
  color: var(--fg);
  background: var(--bg-hover);
  border: 1px solid var(--border-strong);
  border-radius: 99px;
  padding: 1px 8px;
  font-size: 10px;
}
.agent-chip2 {
  font-family: var(--mono);
  font-size: 10px;
  padding: 1px 8px;
  border-radius: 99px;
  border: 1px solid var(--border-faint);
  color: var(--fg-dim);
}
.effort-chip {
  font-size: 10px;
  padding: 1px 8px;
  border-radius: 99px;
  border: 1px solid var(--border);
  background: var(--bg-hover);
  color: var(--fg-muted);
}
.tc-sub {
  margin-top: 6px;
  padding-left: 2px;
  font-size: 11.5px;
  line-height: 1.6;
  color: rgb(var(--ink) / 0.4);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.tc-id {
  margin-top: 4px;
  font-family: var(--mono);
  font-size: 9.5px;
  color: rgb(var(--ink) / 0.22);
  cursor: default;
}
.tc-ops {
  position: absolute;
  right: 14px;
  bottom: 12px;
  display: none;
  gap: 6px;
}
.task-card {
  position: relative;
}
.task-card:hover .tc-ops {
  display: flex;
}
.tc-btn {
  font-size: 10.5px;
  padding: 3px 10px;
  border-radius: 7px;
  background: rgb(var(--ink) / 0.05);
  border: 1px solid var(--border-faint);
  color: rgb(var(--ink) / 0.6);
}
.tc-btn:hover { color: var(--fg); }
.tc-btn.bad:hover { color: var(--bad); border-color: var(--border); }
.tc-btn.ok:hover { color: var(--ok); border-color: var(--border); }
.tc-act {
  flex: none;
  font-size: 10.5px;
  padding: 3px 10px;
  border-radius: 7px;
}
.tc-act.ok {
  background: var(--ok-soft);
  color: var(--ok);
  border: 1px solid var(--border);
}
.tc-act.bad {
  background: var(--bad-soft);
  color: var(--bad);
  border: 1px solid var(--border);
}
.tc-follow {
  margin-top: 9px;
  display: flex;
  gap: 8px;
}
.tc-follow-input {
  flex: 1;
  padding: 6px 12px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--warn-soft);
  color: var(--fg);
  font-size: 12px;
  outline: none;
}
.tc-follow-input:focus {
  border-color: var(--border-strong);
}
.tc-full {
  margin-top: 9px;
  padding: 10px 12px;
  border-radius: 10px;
  background: rgb(var(--shade) / 0.22);
  border: 1px solid var(--border-faint);
  font-size: 12px;
  line-height: 1.7;
  color: rgb(var(--ink) / 0.7);
  max-height: 320px;
  overflow-y: auto;
}

/* ---- 任务过程工作区(Manus/Devin 式 stepper + 对话流) ---- */
.ws-head {
  display: flex;
  align-items: center;
  gap: 10px;
}
.ws-title {
  flex: 1;
  min-width: 0;
  font-size: 13.5px;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.ws-close {
  cursor: pointer;
  color: rgb(var(--ink) / 0.35);
  padding: 2px 6px;
}
.ws-close:hover { color: var(--fg); }
.ws-steps {
  display: flex;
  align-items: center;
  gap: 6px;
  padding: 10px 12px;
  border-radius: 10px;
  background: rgb(var(--shade) / 0.18);
  border: 1px solid var(--border-faint);
  overflow-x: auto;
}
.ws-step {
  display: flex;
  align-items: center;
  gap: 7px;
  flex: none;
}
.ws-node {
  width: 20px;
  height: 20px;
  border-radius: 50%;
  border: 1px solid var(--border);
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 10px;
  color: var(--fg-faint);
  flex: none;
}
.ws-step.done .ws-node {
  background: var(--ok-soft);
  border-color: var(--border);
  color: var(--ok);
}
.ws-step.active .ws-node {
  border-color: var(--border-strong);
  color: var(--fg);
  animation: stpulse 1.2s ease-in-out infinite;
}
.ws-step.bad .ws-node {
  background: var(--bad-soft);
  border-color: var(--border);
  color: var(--bad);
}
.ws-label {
  display: flex;
  flex-direction: column;
  font-size: 11px;
  color: var(--fg-muted);
  line-height: 1.3;
}
.ws-label small {
  font-size: 9.5px;
  color: var(--fg-faint);
  font-family: var(--mono);
}
.ws-line {
  flex: 1;
  min-width: 14px;
  height: 1px;
  background: var(--border-faint);
}
.ws-line.done { background: var(--border); }
.ws-chat {
  display: flex;
  flex-direction: column;
  gap: 8px;
}

/* ---- 对话式派发框(参考 Manus/Devin 任务框, 2026-12-04) ---- */
.composer {
  border-radius: 14px;
  padding: 12px 14px 10px;
}
.composer:focus-within {
  border-color: var(--accent-line);
  box-shadow: 0 0 0 3px var(--accent-fill);
}
.composer-row {
  display: flex;
  gap: 10px;
  align-items: flex-start;
}
.composer-spark {
  flex: none;
  color: var(--accent);
  font-size: 15px;
  margin-top: 4px;
}
.composer-input {
  flex: 1;
  min-height: 44px;
  resize: none;
  border: 0;
  outline: none;
  background: transparent;
  color: var(--fg);
  font-size: 13.5px;
  line-height: 1.6;
  font-family: inherit;
}
.composer-input::placeholder {
  color: var(--fg-faint);
}
.composer-foot {
  display: flex;
  align-items: center;
  gap: 10px;
  margin-top: 6px;
  padding-top: 8px;
  border-top: 1px solid var(--border-faint);
}
.agent-chip {
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg-muted);
  font-size: 11px;
  padding: 4px 10px;
  border-radius: 99px;
  outline: none;
  cursor: pointer;
}
.agent-chip.active {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-fill);
}
.composer-note {
  font-size: 10.5px;
  color: var(--fg-faint);
}
.send-btn {
  margin-left: auto;
  padding: 6px 18px;
  border-radius: 10px;
  font-size: 12.5px;
  background: var(--accent);
  color: var(--on-accent);
  border: 1px solid var(--accent-line);
  font-weight: 600;
  transition: background var(--t), border-color var(--t);
}
.send-btn:hover:not(:disabled) {
  background: var(--accent-hover);
}
.send-btn:disabled {
  color: var(--fg-faint);
  background: var(--bg-elev);
  border-color: var(--border);
  font-weight: 400;
}
.composer-msg {
  margin-top: 8px;
  font-size: 11.5px;
}
.composer-msg.ok { color: var(--ok); }
.composer-msg.bad { color: var(--bad); }
.msg-link {
  color: inherit;
  text-decoration: none;
  cursor: pointer;
}
/* 快速开始示例 chips */
.quick-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.quick-label {
  font-size: 11px;
  color: rgb(var(--ink) / 0.35);
}
.quick-chip {
  font-size: 11.5px;
  padding: 4px 12px;
  border-radius: 99px;
  border: 1px dashed rgb(var(--ink) / 0.15);
  color: rgb(var(--ink) / 0.55);
  background: transparent;
  transition: all 0.15s ease;
}
.quick-chip:hover {
  border-color: var(--border-strong);
  color: var(--fg);
  border-style: solid;
}

/* 空态: 给出下一步动作, 不让页面只剩一句灰字 */
.empty-state {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: 48px 24px;
  text-align: center;
}
.empty-mark {
  width: 42px;
  height: 42px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
  margin-bottom: 4px;
  border-radius: 12px;
  color: var(--accent);
  background: var(--accent-fill);
  border: 1px solid var(--accent-line);
  font-size: 17px;
}
.empty-state b {
  font-size: 14px;
  font-weight: 600;
  color: var(--fg);
}
.empty-state p {
  max-width: 430px;
  margin: 0;
  font-size: 12px;
  line-height: 1.7;
  color: var(--fg-dim);
}
.empty-actions {
  display: flex;
  flex-wrap: wrap;
  justify-content: center;
  gap: 8px;
  margin-top: 10px;
}
.empty-primary,
.empty-ghost {
  padding: 6px 14px;
  border-radius: 8px;
  font-size: 12px;
  cursor: pointer;
}
.empty-primary {
  color: var(--on-accent);
  background: var(--accent);
  border: 1px solid var(--accent-line);
  font-weight: 600;
}
.empty-ghost {
  color: var(--fg-muted);
  background: transparent;
  border: 1px solid var(--border);
}
.empty-ghost:hover {
  color: var(--fg);
  border-color: var(--border-strong);
}
</style>
