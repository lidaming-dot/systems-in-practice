'use strict'

// Each view can be reproduced by a single command. The server owns the rules.
const chapters = [
  {
    "id": "teaching", "topic": "教学评阅", "title": "学生没作答，还是少了一页？",
    "guide": "让第二页在传输中遗失，再调出完整答案。比较留白、缺证与正常作答三种结果。",
    "path": ["missing", "complete"]
  },
  {
    "id": "office", "topic": "办公助手", "title": "回执丢了，重试会多记一笔吗？",
    "guide": "先生成确认单，让登记成功但回执丢失。用同一编号重试两次，对照登记数和回执。",
    "path": ["prepare", "lose", "retry", "retry"]
  },
  {
    "id": "lab", "topic": "岗位交接", "title": "换岗后，旧页面还能提交吗？",
    "guide": "审批通过后撤销再恢复。重放过期审批，最后用旧页面验证，观察两个版本号。",
    "path": ["apply", "approve", "revoke", "restore", "stale", "check"]
  },
  {
    "id": "reader", "topic": "交互教材", "title": "翻页后，上一页的语音才到。",
    "guide": "先翻页，再收到两个旧回调。让本页动画和语音依次就绪，计时后暂停并保存。",
    "path": ["next", "late", "late", "motion", "voice", "tick", "pause", "save"]
  },
  {
    "id": "training", "topic": "培训作业", "title": "截止前一秒提交，断线了怎么办？",
    "guide": "确认上传的练习，再把时间推到截止前一秒。模拟提交后超时，过了截止点仍用原号重试。",
    "path": ["upload", "confirm", "near", "timeout", "close", "retry"]
  },
  {
    "id": "weather", "topic": "观测采集", "title": "刚到的温度，一定是此刻的吗？",
    "guide": "中断后补传同批，再恢复实时观测。最后送达一条更早的记录，核对实时栏和历史计数。",
    "path": ["pause", "backfill", "duplicate", "recover", "late"]
  },
  {
    "id": "reports", "topic": "文档迁移", "title": "两份附件同名，怎样避免串单？",
    "guide": "改坏一份样本后修复，让首次写入中断。用原批次重试并逐件核对，观察事务回滚的范围。",
    "path": ["corrupt", "repair", "interrupt", "retry", "verify"]
  }
]
const byId = id => document.getElementById(id)
const elem = (name, text) => {
  const el = document.createElement(name)
  if (text !== undefined) el.textContent = text
  return el
}
const indexLabel = n => String(n + 1).padStart(2, '0')
const route = (entry, events = []) => '#' + [entry.id, ...events].join('/')
const picture = (el, entry) => { el.dataset.page = entry.id }
const catalog = byId('catalog')
const sheet = byId('case')
const problem = byId('problem')
const table = byId('workbench')
const pathBlock = byId('route')
const back = byId('back')
const choice = byId('moves')
const undo = byId('undo')
const reset = byId('reset')
const step = byId('step')
const sample = byId('sample')
let serial = 0
let active = null
let controller
let current = []
let proposed = []
let locked = false

function buildIndex() {
  picture(byId('plate'), chapters[0])
  chapters.forEach((entry, i) => {
    const link = elem('a')
    link.href = route(entry)
    const art = elem('span')
    art.className = 'picture'
    picture(art, entry)
    const topic = elem('span', indexLabel(i) + '　' + entry.topic)
    topic.className = 'eyebrow'
    const copy = elem('span')
    copy.append(topic, elem('strong', entry.title))
    const arrow = elem('span', '↗')
    arrow.className = 'arrow'
    arrow.setAttribute('aria-hidden', 'true')
    link.append(art, copy, arrow)
    for (const name of ['pointerenter', 'focus']) {
      link.addEventListener(name, () => picture(byId('plate'), entry))
    }
    byId('chapters').append(link)
  })
}

function view(entry, events, state) {
  table.hidden = false
  pathBlock.hidden = false
  problem.hidden = true
  byId('phase').textContent = state.state
  byId('summary').textContent = state.summary
  byId('facts').replaceChildren(...state.facts.map(pair => {
    const row = elem('div')
    row.append(elem('dt', pair.name), elem('dd', pair.value))
    return row
  }))
  const focusOnAction = choice.contains(document.activeElement)
  const last = focusOnAction ? document.activeElement.dataset.key : ''
  const follows = events.every((id, index) => entry.path[index] === id)
  const suggestion = follows ? entry.path[events.length] : null
  choice.replaceChildren(...state.actions.map(action => {
    const button = elem('button', action.label)
    button.type = 'button'
    button.dataset.key = action.id
    button.className = action.id === suggestion ? 'pill primary' : 'pill'
    button.addEventListener('click', () => change(events.concat(action.id)))
    return button
  }))
  if (!state.actions.length) choice.append(elem('p', '本轮已结束。可退一步，或重置实验。'))
  byId('events').replaceChildren(...state.timeline.slice().reverse().map(event => elem('li', event)))
  undo.disabled = !events.length
  reset.disabled = !events.length
  const progress = follows && events.length < entry.path.length ? events.length : 0
  proposed = entry.path.slice(0, progress + 1)
  sample.disabled = follows && events.length === entry.path.length
  sample.textContent = sample.disabled ? '参考路径已完成' : '重放完整路径'
  step.textContent = progress ? '走第 ' + (progress + 1) + ' 步' : events.length ? '从第一步走起' : '走第一步'
  byId('command').textContent = ['python', 'run.py', 'demo', entry.id, ...events].join(' ')
  if (focusOnAction) {
    const next = [...choice.children].find(button => button.dataset.key === last) ||
      choice.querySelector('.primary') || byId('phase')
    next.focus({ preventScroll: true })
  }
}

async function refresh() {
  const [name, ...events] = location.hash.slice(1).split('/')
  const entry = chapters.find(chapter => chapter.id === name)
  const round = ++serial
  if (controller) controller.abort()
  locked = false
  const changed = entry !== active
  active = entry
  current = events
  sheet.hidden = !entry
  back.hidden = !entry
  catalog.hidden = Boolean(entry)
  document.title = entry ? entry.topic + ' · 工程手记' : '工程手记'
  byId('waiting').hidden = true
  if (!entry) {
    if (changed) {
      window.scrollTo(0, 0)
      catalog.querySelector('h1').focus({ preventScroll: true })
    }
    return
  }
  if (changed) {
    const i = chapters.indexOf(entry)
    const previous = chapters[(i + chapters.length - 1) % chapters.length]
    const next = chapters[(i + 1) % chapters.length]
    byId('topic').textContent = indexLabel(i) + '　/　' + entry.topic
    byId('question').textContent = entry.title
    byId('guide').textContent = entry.guide
    byId('previous').href = route(previous)
    byId('previous').textContent = '←　' + previous.topic
    byId('next').href = route(next)
    byId('next').textContent = next.topic + '　→'
    picture(byId('illustration'), entry)
    pathBlock.open = false
    table.hidden = true
    pathBlock.hidden = true
    window.scrollTo(0, 0)
    byId('question').focus({ preventScroll: true })
  }
  locked = true
  problem.hidden = true
  sheet.setAttribute('aria-busy', 'true')
  const request = new AbortController()
  controller = request
  const indicator = setTimeout(() => {
    if (serial === round && changed) byId('waiting').hidden = false
  }, 240)
  const timer = setTimeout(() => request.abort(), 7500)
  try {
    if (events.length > 64 || !events.every(event => /^[a-z_]{1,36}$/.test(event))) {
      throw new Error('操作路径不完整或已超过 64 步，请回到起点。')
    }
    const response = await fetch('/api/demo', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ id: entry.id, events }),
      signal: request.signal
    })
    const result = await response.json()
    if (serial !== round) return
    if (!response.ok) throw new Error(result.error || '请求未完成，请重试。')
    view(entry, events, result)
  } catch (error) {
    if (serial !== round) return
    table.hidden = true
    pathBlock.hidden = true
    problem.hidden = false
    byId('reason').textContent = error instanceof TypeError || request.signal.aborted
      ? '演示服务没有响应。请在终端重新运行 python run.py，使用新地址。'
      : error.message
  } finally {
    clearTimeout(timer)
    clearTimeout(indicator)
    if (serial === round) {
      locked = false
      byId('waiting').hidden = true
      sheet.removeAttribute('aria-busy')
    }
  }
}

function change(events) {
  if (locked || !active) return
  const target = route(active, events)
  if (location.hash === target) return
  locked = true
  location.hash = target
}
undo.addEventListener('click', () => change(current.slice(0, -1)))
reset.addEventListener('click', () => change([]))
byId('restart').addEventListener('click', () => {
  if (current.length) change([])
  else refresh()
})
byId('retry').addEventListener('click', refresh)
step.addEventListener('click', () => change(proposed))
sample.addEventListener('click', () => change(active.path))
window.addEventListener('hashchange', refresh)
buildIndex()
refresh()
