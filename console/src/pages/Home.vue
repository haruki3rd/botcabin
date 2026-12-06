<template>
  <div class="page">
<PageHeader
      icon="home"
      eyebrow="Overview · 概览"
      title="首页"
      subtitle="任务吞吐、执行体在线状态与最近会话 —— 一屏读完本机运行情况。"
    >
      <template #meta>
        <span class="chip">窗口 · 7D</span>
        <span class="pill" :class="agents.length ? 'ok' : ''">
          <i class="live"></i>{{ agents.length }} 个执行体
        </span>
      </template>
    </PageHeader>

    <!-- KPI:一条外框、四格切分,数字统一白色,只有健康度带语义色 -->
    <section class="stat-strip">
      <KpiCard
        v-for="c in cards"
        :key="c.key"
        :label="c.label"
        :value="c.value"
        :unit="c.unit"
        :hint="c.hint"
        :badge="c.badge"
        :icon="c.icon"
        :tone="c.tone"
      />
    </section>

    <!-- 主体:左侧线程列表 + 右侧详情/执行体(T3 双栏骨架) -->
    <div class="home-grid">
      <section class="panel threads">
        <div class="panel-head">
          <div class="ph-l">
            <span class="panel-title">最近会话</span>
            <span class="count">{{ sessions.length }}</span>
          </div>
          <router-link to="/usage" class="panel-link">
            全部<AppIcon name="arrow" :size="11" />
          </router-link>
        </div>

        <div class="panel-body flush thread-list">
          <template v-if="loading">
            <div v-for="n in 4" :key="'sk-s' + n" class="th-sk">
              <span class="sk" :style="{ width: 40 + n * 6 + '%' }"></span>
              <span class="sk" style="width: 72%; height: 8px"></span>
            </div>
          </template>

          <template v-else-if="sessions.length">
            <button
              v-for="(s, i) in sessions"
              :key="s.task_id + '-' + i"
              class="thread"
              :class="{ 'is-on': i === sel }"
              type="button"
              @click="sel = i"
            >
              <span class="dot" :class="s.ok ? 'g' : 'r'"></span>
              <span class="th-main">
                <span class="th-line">
                  <b class="th-agent">{{ agentLabel(s.agent) }}</b>
                  <span class="th-dur">{{ fmtDur(s.seconds) }}</span>
                </span>
                <span class="th-prompt">{{ threadTitle(s) }}</span>
              </span>
              <span class="th-time">{{ hhmm(s.ts) }}</span>
            </button>
          </template>

          <div v-else class="empty">
            <b>还没有会话</b>
            从新建任务或语音入口下发第一句话，这里会出现线程记录。
          </div>
        </div>

        <div class="thread-foot">
          <span>仅本机</span>
          <i class="sep"></i>
          <span>不上传</span>
        </div>
      </section>

      <div class="right-col">
        <!-- 会话详情 -->
        <section class="panel detail">
          <div class="panel-head">
            <div class="ph-l">
              <span class="panel-title">会话详情</span>
              <span v-if="cur" class="count">{{ cur.task_id }}</span>
            </div>
            <span v-if="cur" class="pill" :class="cur.ok ? 'ok' : 'warn'">
              {{ cur.ok ? '成功' : '失败' }}
            </span>
          </div>

          <div v-if="cur" class="detail-body">
            <p class="d-prompt">{{ threadTitle(cur) }}</p>

            <div class="kv">
              <div class="kv-cell">
                <span class="k">执行体</span>
                <span class="v">{{ agentLabel(cur.agent) }}</span>
              </div>
              <div class="kv-cell">
                <span class="k">耗时</span>
                <span class="v">{{ fmtDur(cur.seconds) }}</span>
              </div>
              <div class="kv-cell">
                <span class="k">结束于</span>
                <span class="v">{{ hhmm(cur.ts) }}</span>
              </div>
              <div class="kv-cell">
                <span class="k">任务号</span>
                <span class="v ell">{{ cur.task_id || '—' }}</span>
              </div>
            </div>

            <!-- 耗时对比:一条 8 点折线,全部取自最近会话的 seconds -->
            <div v-if="sessions.length > 1" class="spark">
              <div class="spark-head">
                <span class="micro mid">DURATION · LAST {{ sessions.length }}</span>
                <span class="spark-stats">
                  <span>MAX {{ maxSeconds }}s</span>
                  <i class="sep"></i>
                  <span>AVG {{ avgSeconds }}s</span>
                </span>
              </div>
              <svg
                class="spark-svg"
                viewBox="0 0 100 30"
                preserveAspectRatio="none"
                role="img"
                aria-label="最近会话耗时走势"
                @click="pickSpark"
              >
                <path :d="sparkArea" fill="var(--accent-fill)" stroke="none" />
                <path
                  :d="sparkLine"
                  fill="none"
                  stroke="var(--accent)"
                  stroke-width="1"
                  stroke-linejoin="round"
                  vector-effect="non-scaling-stroke"
                />
                <line
                  :x1="activeX"
                  :x2="activeX"
                  y1="0"
                  y2="30"
                  stroke="var(--fg-faint)"
                  stroke-width="1"
                  vector-effect="non-scaling-stroke"
                />
              </svg>
              <div class="spark-axis">
                <span>{{ hhmm(sessions[sessions.length - 1].ts) }}</span>
                <span class="axis-hint">点击折线切换线程</span>
                <span>{{ hhmm(sessions[0].ts) }}</span>
              </div>
            </div>

            <div class="d-foot">
              <span class="micro">仅本机 · 未上传</span>
              <router-link to="/tasks" class="d-link">
                在任务中心打开
                <AppIcon name="arrow" :size="12" />
              </router-link>
            </div>
          </div>

          <div v-else class="empty">
            <b>未选择会话</b>
            点击左侧任意线程查看明细。
          </div>
        </section>

        <!-- 执行体状态 -->
        <section class="panel exec">
          <div class="panel-head">
            <div class="ph-l">
              <span class="panel-title">执行体状态</span>
              <span class="count">{{ agents.length }} 已注册</span>
            </div>
            <router-link to="/agents" class="panel-link">
              管理<AppIcon name="arrow" :size="11" />
            </router-link>
          </div>

          <div v-if="loading" class="exec-body">
            <div v-for="n in 3" :key="'sk-a' + n" class="sk-row">
              <span class="sk" style="width: 22%"></span>
              <span class="sk" style="width: 10%; margin-left: auto"></span>
              <span class="sk" style="width: 14%"></span>
            </div>
          </div>

          <div v-else-if="agents.length" class="exec-body">
            <div class="tbl exec-tbl">
              <div class="tbl-head">
                <span>EXECUTOR</span>
                <span>STATE</span>
                <span>CDP</span>
                <span class="r">7D</span>
                <span class="r">RATE</span>
              </div>
              <div v-for="a in agents" :key="a.name" class="tbl-row">
                <span class="cell-name">{{ agentLabel(a.name) }}</span>
                <span class="ex-state">
                  <i class="dot" :class="a.status && a.status.running ? 'g' : 'r'"></i>
                  {{ a.status && a.status.running ? '运行中' : '空闲' }}
                </span>
                <span>
                  <span class="chip" :class="a.status && a.status.cdp ? 'chip-ok' : 'chip-off'">
                    {{ a.status && a.status.cdp ? 'CDP' : 'OFF' }}
                  </span>
                </span>
                <span class="cell-num">{{ loadOf(a.name).tasks ?? '—' }}</span>
                <span class="r ex-rate">
                  <span class="cell-num">{{ rateOf(a.name) }}</span>
                  <span class="meter" :class="rateTone(loadOf(a.name).ok_rate)">
                    <i :style="{ width: pctOf(loadOf(a.name).ok_rate) + '%' }"></i>
                  </span>
                </span>
              </div>
            </div>
          </div>

          <div v-else class="empty">
            <b>还没有注册执行体</b>
            在「执行体」页接入第一个。
          </div>
        </section>
      </div>
    </div>
  </div>
</template>

<script setup>
import { ref, onMounted, computed } from 'vue'
import { api } from '../api.js'
import PageHeader from '../components/PageHeader.vue'
import KpiCard from '../components/KpiCard.vue'
import AppIcon from '../components/AppIcon.vue'
import { num as fmtNum, dur as fmtDur, pct as fmtPct } from '../utils/fmt.js'
import { agentLabel } from '../utils/agents.js'
import { maskPaths } from '../utils/text.js'

const loading = ref(true)
const usage = ref({})
const recent = ref({})
const ov = ref({})
const sel = ref(0)

const agents = computed(() => ov.value.agents || [])
const sessions = computed(() => (recent.value.sessions || []).slice(0, 8))
const cur = computed(() => sessions.value[sel.value] || null)

// 执行体 7 日负载:与 usage.agents 同名对齐,取不到就留空
const loadMap = computed(() => {
  const m = {}
  for (const a of usage.value.agents || []) m[a.agent] = a
  return m
})
const loadOf = name => loadMap.value[name] || {}
const rateOf = name => {
  const r = loadOf(name).ok_rate
  return r === undefined || r === null ? '—' : Math.round(r * 100) + '%'
}
const pctOf = v => Math.min(100, Math.max(0, Math.round((Number(v) || 0) * 100)))
const rateTone = v => {
  const n = (Number(v) || 0) * 100
  if (n >= 95) return 'is-ok'
  if (n >= 80) return ''
  return 'is-warn'
}

// 会话无文本时用任务号尾段做可区分标题，避免列表重复“未记录描述”
function threadTitle(s) {
  if (!s) return '—'
  if (s.prompt) return maskPaths(s.prompt)
  const tail = String(s.task_id || '').split('-').filter(Boolean).slice(-1)[0]
  return tail ? `任务 #${tail}` : '未记录任务描述'
}

const pad = n => String(n).padStart(2, '0')
// ts 兼容 秒级时间戳 / 毫秒时间戳 / ISO 字符串
function hhmm(ts) {
  if (ts === undefined || ts === null || ts === '') return '—'
  let d = new Date(typeof ts === 'number' && ts < 1e12 ? ts * 1000 : ts)
  if (Number.isNaN(d.getTime())) return '—'
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`
}

// 耗时走势:最大值取最近会话,缺数据时保底 1s 避免除零
const maxSeconds = computed(() =>
  Math.max(1, ...sessions.value.map(s => Math.round(s.seconds || 0)))
)
const avgSeconds = computed(() => {
  const n = sessions.value.length
  if (!n) return 0
  return Math.round(sessions.value.reduce((a, s) => a + (s.seconds || 0), 0) / n)
})
// sessions 为新→旧;折线按时间正序绘制,所以先反转
const sparkPts = computed(() => {
  const n = sessions.value.length
  return [...sessions.value].reverse().map((s, i) => ({
    x: n <= 1 ? 50 : (i / (n - 1)) * 100,
    y: Math.max(4, 30 - (Math.round(s.seconds || 0) / maxSeconds.value) * 26)
  }))
})
const sparkLine = computed(() =>
  sparkPts.value.map((p, i) => `${i ? 'L' : 'M'}${p.x.toFixed(2)} ${p.y.toFixed(2)}`).join(' ')
)
const sparkArea = computed(() => `${sparkLine.value} L100 30 L0 30 Z`)
const activeX = computed(() => sparkPts.value[sessions.value.length - 1 - sel.value]?.x ?? 0)
function pickSpark(e) {
  const r = e.currentTarget.getBoundingClientRect()
  const n = sessions.value.length
  if (n < 2) return
  const ratio = (e.clientX - r.left) / r.width
  const idx = Math.min(n - 1, Math.max(0, Math.round(ratio * (n - 1))))
  sel.value = n - 1 - idx
}

const stats = computed(() => {
  const list = usage.value.agents || []
  const total = usage.value.total || 0
  const okSum = list.reduce((s, a) => s + (a.ok || 0), 0)
  const freeSum = list.reduce((s, a) => s + (a.free || 0), 0)
  const creditSum = list.reduce((s, a) => s + (a.credit_sum || 0), 0)
  return {
    total,
    okSum,
    freeSum,
    creditSum,
    successRate: total ? Math.round((okSum / total) * 100) : null,
    freeRatio: total ? Math.round((freeSum / total) * 100) : null,
    avgCredit: total ? creditSum / total : 0
  }
})

// 统一格式化层(fmt.js): num/credits/pct 全站同口径, 本页不再自写
const fmt = fmtNum

// 所有数值来自既有字段派生,不新增接口
const cards = computed(() => {
  const s = stats.value
  return [
    {
      key: 'total',
      label: '总单量',
      value: fmt(s.total),
      unit: '',
      hint: '近 7 天 · 全部执行体',
      badge: '7D',
      icon: 'pulse',
      tone: ''
    },
    {
      key: 'rate',
      label: '成功率',
      value: s.successRate === null ? '—' : s.successRate,
      unit: s.successRate === null ? '' : '%',
      hint: s.total ? `${s.okSum} OK · ${s.total - s.okSum} FAIL` : '本窗口暂无任务',
      badge: '',
      icon: 'check',
      tone: s.successRate === null ? '' : 'is-ok'
    },
    {
      key: 'free',
      label: '免费单',
      value: fmt(s.freeSum),
      unit: '',
      hint: s.total ? `占总单量 ${s.freeRatio}%` : '—',
      badge: '',
      icon: 'spark',
      tone: ''
    },
    {
      key: 'credit',
      label: '总消耗',
      value: (s.creditSum || 0).toFixed(2),
      unit: '',
      hint: s.total ? `均 ${s.avgCredit.toFixed(2)} / 单` : '—',
      badge: '',
      icon: 'coins',
      tone: ''
    }
  ]
})

onMounted(async () => {
  try {
    usage.value = await api.usage(7)
    recent.value = await api.sessions({ limit: 8 })
    ov.value = await api.agentsOverview()
  } catch (e) {
    /* 三态由各面板自行呈现 */
  }
  loading.value = false
})
</script>

<style scoped>
/* 双栏工作区:铺满首屏剩余高度,视口大时不出现"卡片浮在黑底上"的松散感 */
.home-grid {
  display: grid;
  grid-template-columns: 316px minmax(0, 1fr);
  gap: 12px;
  align-items: start;
  min-height: 440px;
}

/* ---------------- 线程列表 ---------------- */
.threads {
  display: flex;
  flex-direction: column;
  min-height: 0;
  align-self: stretch;
}
.thread-list {
  flex: 1;
  min-height: 0;
  overflow-y: auto;
}
/* 空态在列表区垂直居中,避免贴顶留一大片死白 */
.thread-list > .empty {
  height: 100%;
  display: flex;
  flex-direction: column;
  justify-content: center;
}
.thread {
  display: flex;
  align-items: flex-start;
  gap: 9px;
  width: 100%;
  padding: 9px 12px 10px 14px;
  border-bottom: 1px solid var(--border-faint);
  text-align: left;
  transition: background var(--t), box-shadow var(--t);
}
.thread:last-child {
  border-bottom: 0;
}
.thread .dot {
  margin-top: 6px;
}
.thread:hover {
  background: var(--bg-hover);
}
.thread.is-on {
  background: var(--bg-active);
  box-shadow: inset 2px 0 0 var(--accent);
}
.th-main {
  flex: 1;
  min-width: 0;
  display: block;
}
.th-line {
  display: flex;
  align-items: baseline;
  gap: 7px;
  min-width: 0;
}
.th-agent {
  font-family: var(--mono);
  font-size: 11px;
  font-weight: 500;
  letter-spacing: 0.01em;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.thread.is-on .th-agent {
  color: var(--accent);
}
.th-dur {
  font-family: var(--mono);
  font-size: 9px;
  color: var(--fg-faint);
}
.th-prompt {
  display: block;
  margin-top: 2px;
  font-size: 11.5px;
  line-height: 1.5;
  color: var(--fg-dim);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.thread.is-on .th-prompt {
  color: var(--fg-muted);
}
.th-time {
  flex: none;
  margin-top: 1px;
  font-family: var(--mono);
  font-size: 9px;
  letter-spacing: 0.02em;
  color: var(--fg-faint);
}
.th-sk {
  display: flex;
  flex-direction: column;
  gap: 6px;
  padding: 12px 14px;
  border-bottom: 1px solid var(--border-faint);
}
.thread-foot {
  display: flex;
  align-items: center;
  gap: 7px;
  height: 28px;
  flex: none;
  padding: 0 14px;
  border-top: 1px solid var(--border);
  background: var(--bg-elev);
  font-family: var(--mono);
  font-size: 9px;
  letter-spacing: 0.06em;
  color: var(--fg-faint);
}

/* ---------------- 右列 ---------------- */
.right-col {
  display: grid;
  gap: 12px;
  min-width: 0;
}
.detail-body {
  padding: 14px;
}
.d-prompt {
  font-size: 12.5px;
  line-height: 1.7;
  color: var(--fg);
  max-width: 88ch;
  overflow-wrap: anywhere;
}
.kv {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  margin-top: 14px;
  border: 1px solid var(--border);
  border-radius: var(--r-sm);
  overflow: hidden;
}
.kv-cell {
  display: flex;
  flex-direction: column;
  gap: 3px;
  min-width: 0;
  padding: 9px 11px;
  border-left: 1px solid var(--border);
}
.kv-cell:first-child {
  border-left: 0;
}
.k {
  font-size: 9px;
  letter-spacing: 0.01em;
  color: var(--fg-faint);
  white-space: nowrap;
}
.v {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--fg);
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.v.ell {
  font-size: 10px;
}
.d-foot {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  margin-top: 14px;
  padding-top: 12px;
  border-top: 1px solid var(--border-faint);
}
.d-link {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  height: 26px;
  padding: 0 9px;
  border: 1px solid var(--border);
  border-radius: 6px;
  background: var(--bg-elev);
  font-size: 11.5px;
  color: var(--fg-muted);
  transition: color var(--t), border-color var(--t), background var(--t);
}
.d-link:hover {
  color: var(--fg);
  border-color: var(--border-strong);
  background: rgb(var(--ink) / 0.045);
}
.d-link svg {
  color: var(--fg-faint);
}


/* 耗时走势:1px 折线 + 淡填充,竖线标记当前线程 */
.spark {
  margin-top: 14px;
}
.spark-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-bottom: 6px;
}
.spark-stats {
  display: inline-flex;
  align-items: center;
  gap: 7px;
  font-family: var(--mono);
  font-size: 9px;
  letter-spacing: 0.04em;
  color: var(--fg-faint);
}
.spark-svg {
  display: block;
  width: 100%;
  height: 38px;
  cursor: crosshair;
  border-bottom: 1px solid var(--border-faint);
}
.spark-axis {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  margin-top: 4px;
  font-family: var(--mono);
  font-size: 8.5px;
  letter-spacing: 0.04em;
  color: var(--fg-faint);
}
.axis-hint {
  color: #4a4a4a;
}

/* ---------------- 执行体:与 Usage 同一套表格语言 ---------------- */
.exec-body {
  padding: 0;
}
.exec-body .sk-row {
  padding: 0 14px;
}
.exec-tbl {
  --cols: minmax(110px, 1.5fr) 92px 54px 52px 100px;
}
.exec-tbl .tbl-head {
  position: static;
}
.ex-state {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-family: var(--mono);
  font-size: 9px;
  letter-spacing: 0.08em;
  color: var(--fg-dim);
  white-space: nowrap;
}
.ex-rate {
  display: inline-flex;
  align-items: center;
  gap: 8px;
  justify-self: end;
}

@media (max-width: 1180px) {
  .home-grid {
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto;
    min-height: 0;
  }
  .thread-list {
    max-height: 340px;
  }
}
@media (max-width: 760px) {
  .kv {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .kv-cell:nth-child(odd) {
    border-left: 0;
  }
  .kv-cell:nth-child(n + 3) {
    border-top: 1px solid var(--border);
  }
  .exec-tbl {
    --cols: minmax(100px, 1.4fr) 84px 50px 46px 92px;
  }
}
</style>