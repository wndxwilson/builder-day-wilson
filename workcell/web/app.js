import { createView } from './view.js'

const $ = id => document.getElementById(id)
const movement = new Set(['KeyW','KeyS','KeyA','KeyD','KeyQ','KeyE'])
const keys = new Set()
const clicks = []
const touch = matchMedia('(pointer:coarse)').matches
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)')

let render, state, run, inFlight, retry
let active = false, starting = false, saved = false, expired = false
let seq = 0, dy = 0, capture = false, attempt = 0, lastStep = 0
let demo = [], demoIndex = -1, demoTime = 0, lastFrame = 0
let error = '', loadFailed = false

for (let i = 0; i < 14; i++) {
  const spark = document.createElement('i')
  spark.style.setProperty('--angle', (i * 360 / 14) + 'deg')
  spark.style.setProperty('--reach', (i % 2 ? 88 : 112) + 'px')
  $('sparks').append(spark)
}

let collectionRequest = 0
async function refreshCollection() {
  const request = ++collectionRequest
  try {
    const dashboard = await api('dashboard')
    if (request === collectionRequest) $('brick-count').textContent = dashboard.mine?.demos ?? 0
  } catch {
    if (request === collectionRequest) $('brick-count').textContent = '—'
  }
}

async function api(path, data) {
  const options = data === undefined ? {signal: AbortSignal.timeout(30000)} : {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(data),
    signal: AbortSignal.timeout(20000)
  }
  const response = await fetch('/api/' + path, options)
  if (!response.ok) {
    const result = await response.json().catch(() => null)
    const message = result?.error || `Workcell request failed (HTTP ${response.status}). Try again.`
    throw Object.assign(new Error(message), {status: response.status})
  }
  return response.json()
}
// Keep one command outstanding. HTTP can replay its sequence if the socket closes.
let channel = null
function openChannel() {
  if (channel || !window.WebSocket) return
  const protocol = location.protocol === 'https:' ? 'wss:' : 'ws:'
  try {
    const socket = new WebSocket(`${protocol}//${location.host}/api/control`)
    channel = socket
    socket.addEventListener('close', () => {
      if (channel === socket) channel = null
    }, {once: true})
  } catch {
    // The browser can disable sockets. HTTP accepts the same frames.
  }
}
async function sendFrame(command) {
  const socket = channel
  if (!socket || socket.readyState !== WebSocket.OPEN) return api('step', command)
  let timer
  try {
    const reply = await new Promise((resolve, reject) => {
      socket.onmessage = event => resolve(event.data)
      socket.onclose = () => reject(new Error('Control connection closed.'))
      timer = setTimeout(() => reject(new Error('Frame timed out.')), 3500)
      socket.send(JSON.stringify(command))
    })
    const result = JSON.parse(reply)
    if (result.error) throw Object.assign(new Error(result.error), {status: result.status})
    return result
  } catch (e) {
    if (e.status) throw e
    socket.close()
    if (channel === socket) channel = null
    return api('step', command)
  } finally {
    clearTimeout(timer)
    socket.onmessage = socket.onclose = null
  }
}
function hint() {
  if (error) return error
  if (saved) return 'Brick collected. Demonstration saved.'
  if (expired) return 'The ten-minute run has ended. Start a fresh recording.'
  if (!active) return 'Place the orange brick in the blue box.'
  if (state.held && state.inside) return touch ? 'Tap Release over the box.' : 'Right-click to release over the box.'
  if (state.held) return 'Lift the brick and move it over the blue box.'
  if (state.picked && state.inside) return 'Let the brick settle in the box.'
  if (state.closed) return 'Open the gripper and line up with the brick.'
  if (state.near) return touch ? 'Tap Grip to pick up the brick.' : 'Left-click to pick up the brick.'
  return touch ? 'Reach toward the brick and lower the gripper.' : 'W to reach. E to lower. Mouse ↑↓ to tilt.'
}

function paint() {
  $('launch').hidden = Boolean(run) || active
  $('launch').disabled = starting || (!render && !loadFailed)
  $('launch').textContent = loadFailed ? 'Retry' : starting ? 'Starting…' : 'Start recording'
  $('start').hidden = !$('launch').hidden
  $('start').disabled = starting || (!render && !loadFailed)
  $('start').textContent = loadFailed ? 'Retry' : starting ? 'Starting…' : active ? 'Pause' :
    saved || expired ? 'Record again' : run ? 'Resume' : 'Record run'
  const status = loadFailed ? 'Unavailable' : !render ? 'Loading' : saved ? 'Saved' : expired ? 'Ended' : active ? 'Recording' :
    run ? 'Paused' : demo.length && !reducedMotion.matches ? 'Demo' : 'Ready'
  if ($('phase').textContent !== status) $('phase').textContent = status
  $('phase').classList.toggle('record',active)
  $('hint').textContent = hint()
  $('touch-pad').hidden = !touch || !active
  $('restart').hidden = !run || saved || expired
  $('download').hidden = !saved
  if (saved) $('download').href = '/api/episode/' + run
}

function pause() {
  active = false
  keys.clear()
  clicks.length = 0
  dy = 0
  if (document.pointerLockElement === $('viewport')) document.exitPointerLock()
  paint()
}

function accept(result) {
  if (result.saved && (!saved || run !== result.run)) void refreshCollection()
  run = result.run
  const seconds = Math.floor(result.elapsed || 0)
  $('timer').textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0')
  seq = result.seq
  state = result.state
  $('receipt').hidden = !result.saved
  saved = result.saved
  expired = Boolean(result.expired)
  render(state)
  if (saved || expired) pause()
  else paint()
}

function takeMouse() {
  const viewport = $('viewport')
  viewport.focus({preventScroll:true})
  if (!touch && viewport.requestPointerLock) {
    try { viewport.requestPointerLock()?.catch(() => {}) } catch {}
  }
}

async function start(restart = false) {
  if (starting || !render) return
  const ticket = ++attempt
  const request = {restart: restart || saved || expired, run}
  starting = true
  error = ''
  takeMouse()
  paint()
  try {
    if (inFlight) await inFlight
    if (ticket !== attempt || document.hidden) return
    const open = () => api('run', request)
    const result = !run && navigator.locks ? await navigator.locks.request('brickshift-first-run', open) : await open()
    if (retry && (retry.run !== result.run || retry.seq !== result.seq)) retry = null
    accept(result)
    if (ticket !== attempt || document.hidden || saved || expired) return
    active = true
    lastStep = 0
    if (result.control_websocket) openChannel()
  } catch (e) {
    error = e.message
    pause()
  } finally {
    starting = false
    if (!active) pause()
    else paint()
  }
}

function toggleRun() {
  if (loadFailed) location.reload()
  else if (active) pause()
  else void start()
}
$('launch').onclick = toggleRun
$('start').onclick = toggleRun

async function tick() {
  const command = retry ?? {
    run, seq,
    forward: Number(keys.has('KeyW')) - Number(keys.has('KeyS')),
    turn: Number(keys.has('KeyD')) - Number(keys.has('KeyA')),
    lift: Number(keys.has('KeyQ')) - Number(keys.has('KeyE')),
    dy: Math.max(-800,Math.min(800,dy)), claw: clicks.shift() ?? null
  }
  if (!retry) dy = 0
  try {
    const result = await sendFrame(command)
    retry = null
    accept(result)
  } catch (e) {
    retry = command
    if (e.status === 409 || e.status === 401) {
      retry = null
      channel?.close()
      channel = null
      if (e.status === 401) run = null
    }
    error = e.message
    pause()
  }
}

function frame(now) {
  if (active && !inFlight && !starting && now-lastStep >= 39) {
    lastStep = now
    inFlight = tick().finally(() => { inFlight = null })
  } else if (!run && !starting && demo.length && !document.hidden && !reducedMotion.matches) {
    demoTime += lastFrame ? Math.min(now-lastFrame,100) : 0
    const index = Math.floor(demoTime/76) % demo.length
    if (index !== demoIndex) {
      demoIndex = index
      const pose = demo[index].state
      render(pose)
      if (!error) $('hint').textContent = touch
        ? pose.won ? 'Brick in the box!' : pose.held ? 'Lift and turn over the box, then tap Release.' : pose.picked ? 'Let the brick settle.' : 'Use Reach and Lower, then tap Grip.'
        : demo[index].caption
    }
  }
  lastFrame = now
  requestAnimationFrame(frame)
}

function suspend() {
  if (starting) attempt++
  pause()
}
document.addEventListener('pointerlockchange',() => {
  const locked = document.pointerLockElement === $('viewport')
  if (locked && !active && !starting) document.exitPointerLock()
  else if (!locked && capture) suspend()
  capture = locked
})
document.addEventListener('keydown',e => {
  if (e.code === 'Escape' && (active || starting)) { suspend(); return }
  if (!active && !starting && e.code === 'Space' && e.target===document.body && !$('details').open && !$('discard').open) {
    e.preventDefault()
    if (!e.repeat) toggleRun()
  }
  if (active && movement.has(e.code)) { e.preventDefault(); keys.add(e.code) }
})
document.addEventListener('keyup',e => keys.delete(e.code))
$('viewport').onmousemove = e => { if (active) dy += e.movementY }
$('viewport').onmousedown = e => {
  if (active && [0,2].includes(e.button)) { e.preventDefault(); clicks.push(e.button===0?'close':'open') }
}
$('viewport').oncontextmenu = e => e.preventDefault()
window.addEventListener('blur',suspend)
document.addEventListener('visibilitychange',() => { if (document.hidden) suspend() })

const pad = $('touch-pad')
pad.onpointerdown = e => {
  const button = e.target.closest('button')
  if (!button || !active) return
  e.preventDefault()
  button.setPointerCapture(e.pointerId)
  if (button.dataset.key) keys.add(button.dataset.key)
  else if (button.dataset.jaw) clicks.push(button.dataset.jaw)
  else dy += Number(button.dataset.tilt)
}
pad.onlostpointercapture = e => keys.delete(e.target.dataset.key)

async function showDetails() {
  suspend()
  if (!$('details').open) $('details').showModal()
  try {
    const dash = await api('dashboard')
    $('leaders').replaceChildren(...dash.leaders.map(player => {
      const item = document.createElement('li')
      item.value = player.rank
      item.textContent = player.handle+' · '+player.demos
      return item
    }))
    $('mine').textContent = dash.mine ? 'Your saved demos: '+dash.mine.demos : 'Your first saved run earns one point.'
    $('dataset').hidden = !dash.latest
    $('contributions').hidden = !dash.contributions
    $('contributions').href = dash.latest ? '/contributions.html?run=' + encodeURIComponent(dash.latest) : '/contributions.html'
    $('member-settings').hidden = !dash.account_login
  } catch (e) { $('mine').textContent = e.message }
}
$('help').onclick = showDetails
$('member-settings').onclick = async () => {
  try {
    const {openAccount} = await import('./account.js')
    await openAccount($('account-panel'),api)
  } catch (e) { $('mine').textContent = e.message }
}
$('close-details').onclick = () => $('details').close()
$('restart').onclick = () => { $('details').close(); $('discard').showModal() }
$('cancel-restart').onclick = () => $('discard').close()
$('confirm-restart').onclick = () => { $('discard').close(); void start(true) }

async function boot() {
  try {
    const data = await api('model')
    render = createView($('scene'),$('wrist-view'),data.model)
    state = data.state
    render(state)
  } catch (e) {
    loadFailed = true
    error = 'Could not open the workcell. '+e.message
  }
  paint()
  if (!render) return
  requestAnimationFrame(frame)
  // The pre-start motion is unscored and uses the same two cameras as the run.
  try { demo = await api('tutorial'); paint() } catch {}
}
void refreshCollection()
void boot()
if (location.hash === '#account' || location.hash === '#leaderboard') {
  void showDetails().then(() => {
    if (location.hash === '#account' && !$('member-settings').hidden) $('member-settings').click()
  })
}
