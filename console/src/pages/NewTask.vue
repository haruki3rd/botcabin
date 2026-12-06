<template>
  <div class="page newtask">
    <!-- 氛围光(高端控制台通用: 顶部一点冷色环境光, 不抢内容) -->
    <div class="ambient" aria-hidden="true"></div>

    <!-- 居中英雄区(Manus 首页形态): 创建就是这一页的全部 -->
    <div class="hero">
      <div class="hero-greet">
        <span class="hero-mark" aria-hidden="true">✦</span>
        <h1>今天要做什么？</h1>
        <p class="hero-sub">描述任务，自动交给最合适的执行体；执行过程实时可见。</p>
      </div>

      <div class="hero-composer" :class="{ focus: focused }">
        <textarea ref="ta" v-model="text" rows="4" autofocus
                  placeholder="例如：帮我把 wb_tasks 目录按类型整理，并生成一份清单文件…"
                  @focus="focused = true" @blur="focused = false"
                  @keydown.enter.exact.prevent="doDispatch"></textarea>
        <div class="hc-foot">
          <select v-model="agent" class="agent-chip" :class="{ active: agent }"
                  title="默认=按任务自动路由到最合适的执行体">
            <option value="">自动路由</option>
            <option v-for="a in agentList" :key="a" :value="a">{{ agentLabel(a) }}</option>
          </select>
          <select v-model="model" class="agent-chip" :class="{ active: model }"
                  :title="modelTitle" v-if="catalog.length">
            <option value="">模型·自动</option>
            <option v-for="m in catalog" :key="m.id" :value="m.id">
              {{ m.display }} · {{ m.credits || '—' }} · {{ fmtCtx(m.context) }}
            </option>
          </select>
          <select v-if="effortOpts.length" v-model="effort" class="agent-chip" :class="{ active: effort }"
                  :title="effortTitle">
            <option value="">推理·自动</option>
            <option v-for="o in effortOpts" :key="o.v" :value="o.v">{{ o.l }}</option>
          </select>
          <span class="hc-hint">回车发送 · 也可从语音入口下发</span>
          <button class="send" :disabled="!text.trim() || dispatching"
                  @click="doDispatch">
            <span>{{ dispatching ? '受理中…' : '发送' }}</span>
            <span class="send-arrow" aria-hidden="true">➤</span>
          </button>
        </div>
        <div v-if="msg" class="hc-msg" :class="ok ? 'ok' : 'bad'">{{ msg }}</div>
      </div>

      <!-- 示例卡(2×2, 点卡片填入) -->
      <div class="ex-head">
        <span>快速开始</span>
        <em>点击填入，确认后发送</em>
      </div>
      <div class="ex-grid">
        <button v-for="e in examples" :key="e.label" class="ex-card"
                @click="quickSend(e)">
          <span class="ex-icon"><AppIcon :name="e.icon" :size="18" /></span>
          <span class="ex-body">
            <span class="ex-title">{{ e.label }}</span>
            <span class="ex-desc">{{ e.desc }}</span>
          </span>
          <span class="ex-arrow">→</span>
        </button>
      </div>

      <!-- 受理成功态: 引导去跟踪 -->
      <div v-if="lastTaskId" class="done-strip">
        ✓ 已受理 <b>{{ lastTaskId }}</b> —
        <router-link to="/tasks" class="go">去任务中心实时跟踪 →</router-link>
      </div>

      <!-- 最近任务(快捷回访) -->
      <div v-if="recent.length" class="recent">
        <div class="recent-head">
          <span>最近任务</span>
          <router-link to="/tasks" class="recent-more">全部记录 →</router-link>
        </div>
        <router-link v-for="t in recent" :key="t.task_id" to="/tasks"
                     class="recent-row">
          <span class="dot" :class="dotCls(t.status)"></span>
          <span class="r-title">{{ title(t) }}</span>
          <span class="r-agent">{{ agentLabel(t.agent) }}</span>
          <span class="r-time">{{ relTime(t.updated_ts || t.ts) }}</span>
        </router-link>
      </div>
    </div>
  </div>
</template>

<script setup>
// 新建任务独立页(2026-12-05): 与任务中心分离 —— 创建是专注的英雄体验
// (Manus 首页形态), 管理归任务中心。派发走同一异步受理通道。
// v2 视觉(2026-12-05): 高级感比例 —— 真垂直居中/880px 画布/30px 问候/
// 20px 圆角 composer/氛围光/示例卡悬浮感。派发逻辑不变。
import { ref, computed, onMounted, watch } from 'vue'
import { api } from '../api.js'
import AppIcon from '../components/AppIcon.vue'
import { relTime } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { maskPaths } from '../utils/text.js'

const text = ref('')
const agent = ref('')
const effort = ref('')
const model = ref('')
const focused = ref(false)
const catalogs = ref({})

// 模型目录(catalog 驱动, magpie CN_MODELS schema 对齐):
// 每模型 上下文窗口/支持推理档/计费倍率/免费标记
const catalog = computed(() => catalogs.value[agent.value] || [])
const fmtCtx = c => c >= 1000000 ? (c / 1000000).toFixed(0) + 'M'
  : c >= 1000 ? Math.round(c / 1000) + 'k' : String(c || '')
const modelTitle = computed(() => catalog.value.length
  ? '该执行体的模型目录(上下文窗口 · 计费倍率)'
  : '该执行体暂无模型目录, 由路由自动选档')

// effort 选项按执行体+模型动态(per-model efforts, M-8/M-10 实测):
//   豆包=独立五档 / WB=原生三档(快速0.15x/均衡0.50x/极致1.00x, 实测切换成功)
//   Qoder=档位即强度 / Trae·CB=无档位(模型自带)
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
  ]
}
// 无独立推理档位的执行体(2026-12-05 实测): 显式空清单 → 不渲染档位芯片,
// 也不回落到"低/中/高"假档位; 派发不传 effort。
const NO_EFFORT = new Set(['trae', 'codebuddy', 'douyin', 'doubaox'])
const effortOpts = computed(() => {
  if (NO_EFFORT.has(agent.value)) return []
  if (EFFORT_OPTS[agent.value]) return EFFORT_OPTS[agent.value]
  // 选了具体模型且目录标了 efforts → 按模型档出
  const m = catalog.value.find(x => x.id === model.value)
  if (m && m.efforts && m.efforts.length) {
    const L = { none: '不思考', low: '低', medium: '中',
                high: '高', ultra: '极高', max: '最高',
                xhigh: '超高' }
    return m.efforts.filter(x => x !== 'none').map(x => ({ v: x, l: L[x] || x }))
      .concat(m.efforts.includes('none')
        ? [{ v: 'none', l: '不思考' }] : [])
  }
  return [
    { v: 'low', l: '低' },
    { v: 'medium', l: '中' },
    { v: 'high', l: '高' }
  ]
})
const effortTitle = computed(() =>
  agent.value === 'doubao' ? '豆包独立推理强度五档(全部模型支持)'
  : agent.value === 'workbuddy' ? 'WB 原生推理档位(快速/均衡/极致, 实测可切换)'
  : agent.value === 'qoder' ? 'Qoder 档位即强度'
  : NO_EFFORT.has(agent.value) ? '该执行体无独立推理档位(模型自带思考)'
  : '按所选模型支持的推理档; 不支持时自动向下收敛')
// 档位清单变空时清掉残留选择, 避免隐藏芯片仍把 effort 发出去
watch(effortOpts, (opts) => { if (!opts.length) effort.value = '' })
const dispatching = ref(false)
const msg = ref('')
const ok = ref(false)
const lastTaskId = ref('')
const recent = ref([])
const ta = ref(null)
const agentList = ['workbuddy', 'codebuddy', 'trae', 'qoder', 'doubao',
  'doubaox', 'openai-compat']

const examples = [
  { icon: 'file', label: '写文件', desc: '生成笔记、清单、报告，完成后报出路径',
    text: '在 wb_tasks 目录创建 notes.md,写 3 条今日工作笔记,完成后报出文件路径和行数。' },
  { icon: 'spark', label: '快速问答', desc: '算术、事实类问题，通常几秒返回',
    text: '用执行体回答:128 乘以 4 等于几?只回答数字' },
  { icon: 'folder', label: '目录整理', desc: '列目录、分类梳理、重命名建议',
    text: '列出 wb_tasks/landing 目录下的文件,按修改时间排序,只报文件名。' },
  { icon: 'clock', label: '长任务', desc: '分步执行，过程在任务中心实时可见',
    text: '写入数字 1 到 20 每行一个,每写 5 个停 3 秒,写完报总行数。' },
]

async function doDispatch() {
  const t = text.value.trim()
  if (!t || dispatching.value) return
  dispatching.value = true
  msg.value = ''
  try {
    const r = await api.dispatch(t, agent.value || undefined,
                                 effort.value || undefined,
                                 model.value || undefined)
    ok.value = !!r.get_ok !== false && r.ok !== false
    if (ok.value) {
      lastTaskId.value = r.task_id || ''
      msg.value = '已受理,执行进度可在任务中心跟踪'
      text.value = ''
      loadRecent()
    } else {
      msg.value = r.message || '受理失败'
    }
  } catch (e) {
    ok.value = false
    msg.value = String(e).slice(0, 120)
  } finally { dispatching.value = false }
}

function quickSend(e) {
  text.value = e.text
  ta.value && ta.value.focus()
}

async function loadRecent() {
  try {
    const r = await api.tasks()
    recent.value = (r.tasks || []).slice(0, 5)
  } catch { /* 空态即可 */ }
  // 模型目录
  try {
    const r2 = await fetch('/api/models')
    if (r2.ok) {
      const j = await r2.json()
      catalogs.value = Object.fromEntries(
        Object.entries(j.agents || {})
          .map(([k, v]) => [k, v.catalog || []]))
    }
  } catch { /* 目录缺席时模型下拉隐藏 */ }
}

function title(t) {
  let s = maskPaths(t.prompt).trim()
  s = s.replace(/^(协助开发任务|实际任务|接力任务|快速任务)[:：]\s*/i, '')
  return (s.split('\n')[0]).slice(0, 30) || t.task_id
}
function dotCls(s) {
  if (s === 'done') return 'g'
  if (s === 'failed') return 'r'
  return 'y'
}

onMounted(loadRecent)
</script>

<style scoped>
.newtask {
  position: relative;
  display: flex;
  justify-content: center;
  min-height: calc(100vh - 64px);
}
/* 氛围光: 顶部中央一抹香槟铜环境光, 与品牌色一致 */
.ambient {
  position: absolute;
  inset: 0;
  pointer-events: none;
  background:
    radial-gradient(620px 320px at 50% -10%,
      var(--accent-fill), transparent 70%),
    radial-gradient(760px 420px at 86% 10%,
      var(--accent-soft), transparent 72%);
}
.hero {
  position: relative;
  width: 100%;
  max-width: 880px;
  padding: clamp(44px, 7vh, 80px) 24px 64px;
  display: flex;
  flex-direction: column;
}
.hero-greet {
  text-align: center;
  margin-bottom: 28px;
}
.hero-mark {
  width: 44px;
  height: 44px;
  margin: 0 auto 14px;
  display: flex;
  align-items: center;
  justify-content: center;
  border-radius: 14px;
  color: var(--accent);
  background: var(--accent-fill);
  border: 1px solid var(--accent-line);
  box-shadow: 0 0 0 6px var(--accent-fill);
  font-size: 18px;
}
.hero-greet h1 {
  font-size: 34px;
  font-weight: 700;
  letter-spacing: -0.03em;
  color: var(--fg);
  margin: 0 0 10px;
}
.hero-sub {
  font-size: 13.5px;
  color: var(--fg-dim);
}
/* composer: 品牌卡片面 + 聚焦铜线, 不再用半透明玻璃 */
.hero-composer {
  border: 1px solid var(--border);
  border-radius: var(--r-lg);
  background: var(--bg-card);
  padding: 18px 20px 12px;
  box-shadow: var(--shadow-panel);
  transition: border-color var(--t), box-shadow var(--t);
}
.hero-composer.focus {
  border-color: var(--accent-line);
  box-shadow: 0 0 0 3px var(--accent-fill), var(--shadow-panel);
}
.hero-composer textarea {
  width: 100%;
  border: 0;
  outline: none;
  background: transparent;
  resize: none;
  color: var(--fg);
  font-size: 15px;
  line-height: 1.75;
  font-family: inherit;
  min-height: 118px;
}
.hero-composer textarea::placeholder {
  color: var(--fg-faint);
}
.hc-foot {
  display: flex;
  align-items: center;
  gap: 8px;
  margin-top: 12px;
  padding-top: 11px;
  border-top: 1px solid var(--border-faint);
}
.agent-chip {
  border: 1px solid var(--border);
  background: var(--bg-elev);
  color: var(--fg-muted);
  font-size: 11.5px;
  padding: 6px 12px;
  border-radius: 99px;
  outline: none;
  cursor: pointer;
  transition: border-color var(--t), color var(--t), background var(--t);
}
.agent-chip:hover {
  border-color: var(--border-strong);
  color: var(--fg);
}
.agent-chip option {
  background: var(--bg-elev);
  color: var(--fg);
}
.agent-chip.active {
  color: var(--accent);
  border-color: var(--accent-line);
  background: var(--accent-fill);
}
.hc-hint {
  flex: 1;
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  text-align: right;
  font-size: 10.5px;
  color: var(--fg-faint);
}
.send {
  flex: none;
  display: inline-flex;
  align-items: center;
  gap: 8px;
  padding: 9px 20px;
  border-radius: 10px;
  font-size: 13px;
  font-weight: 600;
  color: var(--on-accent);
  border: 1px solid var(--accent-line);
  background: var(--accent);
  cursor: pointer;
  box-shadow: 0 1px 0 rgb(255 255 255 / 0.14) inset;
  transition: background var(--t), border-color var(--t), transform var(--t);
}
.send:hover:not(:disabled) {
  background: var(--accent-hover);
  border-color: var(--accent-hover);
  transform: translateY(-1px);
}
.send:active:not(:disabled) { transform: translateY(0); }
.send:disabled {
  color: var(--fg-faint);
  background: var(--accent-fill);
  border-color: var(--accent-line);
  box-shadow: none;
  cursor: default;
}
.send-arrow { font-size: 11px; opacity: 0.9; }
.hc-msg {
  margin-top: 9px;
  font-size: 12px;
}
.hc-msg.ok { color: var(--ok); }
.hc-msg.bad { color: var(--bad); }
/* 快速开始 */
.ex-head {
  display: flex;
  align-items: baseline;
  justify-content: space-between;
  margin: 26px 0 10px;
}
.ex-head span {
  font-size: 10.5px;
  letter-spacing: 0.08em;
  color: var(--fg-dim);
}
.ex-head em {
  font-style: normal;
  font-size: 10px;
  color: var(--fg-faint);
}
.ex-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
.ex-card {
  display: flex;
  align-items: center;
  gap: 13px;
  text-align: left;
  padding: 15px 16px;
  border-radius: var(--r);
  border: 1px solid var(--border);
  background: var(--bg-elev);
  transition: border-color var(--t), background var(--t),
              transform var(--t), box-shadow var(--t);
}
.ex-card:hover {
  border-color: var(--accent-line);
  background: var(--bg-hover);
  transform: translateY(-1px);
  box-shadow: var(--shadow-panel);
}
.ex-icon {
  flex: none;
  width: 38px;
  height: 38px;
  border-radius: 10px;
  display: flex;
  align-items: center;
  justify-content: center;
  font-size: 17px;
  color: var(--accent);
  background: var(--accent-fill);
  border: 1px solid var(--accent-line);
}
.ex-body {
  flex: 1;
  min-width: 0;
  display: flex;
  flex-direction: column;
  gap: 2px;
}
.ex-title { font-size: 13px; color: var(--fg); font-weight: 600; }
.ex-desc { font-size: 11px; color: var(--fg-dim); }
.ex-arrow {
  flex: none;
  color: var(--fg-faint);
  font-size: 14px;
  transition: color var(--t), transform var(--t);
}
.ex-card:hover .ex-arrow {
  color: var(--accent);
  transform: translateX(3px);
}
/* 受理成功条 */
.done-strip {
  margin-top: 16px;
  padding: 12px 16px;
  border-radius: var(--r);
  border: 1px solid var(--border);
  background: var(--ok-soft);
  font-size: 12.5px;
  color: var(--ok);
}
.done-strip b { font-family: var(--mono); font-weight: 600; }
.go { color: var(--accent); text-decoration: none; margin-left: 4px; }
/* 最近任务 */
.recent {
  margin-top: 36px;
  padding-top: 16px;
  border-top: 1px solid var(--border-faint);
}
.recent-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  margin-bottom: 6px;
  font-size: 10.5px;
  letter-spacing: 0.08em;
  color: var(--fg-dim);
}
.recent-more {
  color: var(--fg-faint);
  font-size: 10.5px;
  text-decoration: none;
}
.recent-more:hover { color: var(--accent); }
.recent-row {
  display: flex;
  align-items: center;
  gap: 11px;
  padding: 9px 12px;
  border-radius: 9px;
  text-decoration: none;
  font-size: 12.5px;
  transition: background var(--t);
}
.recent-row:hover { background: var(--bg-hover); }
.r-title {
  flex: 1;
  min-width: 0;
  color: var(--fg-muted);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.r-agent {
  font-family: var(--mono);
  font-size: 10.5px;
  color: var(--fg-faint);
}
.r-time { font-size: 11px; color: var(--fg-faint); }
.dot { width: 6px; height: 6px; border-radius: 50%; flex: none; }
.dot.g { background: var(--ok); }
.dot.y { background: var(--warn); }
.dot.r { background: var(--bad); }
@media (max-width: 720px) {
  .hero { padding: 40px 16px 48px; }
  .hero-greet h1 { font-size: 28px; }
  .ex-grid { grid-template-columns: 1fr; }
  .hc-hint { display: none; }
  .hc-foot { flex-wrap: wrap; }
  .send { width: 100%; justify-content: center; }
}
</style>
