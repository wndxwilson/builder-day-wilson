import {HZ, MAX_FRAMES, brickOffset} from './task.mjs'
import { createView } from './view.js'
import {appendFrame, clearOldFrames, discardFrames, newNonce, readFrames} from './recording.mjs'

const $ = id => document.getElementById(id)
const movement = new Set(['KeyW','KeyS','KeyA','KeyD','KeyQ','KeyE'])
const keys = new Set()
const clicks = []
const touch = matchMedia('(pointer:coarse)').matches
const reducedMotion = matchMedia('(prefers-reduced-motion: reduce)')

async function checkDatabase() {
  try {
    const response = await fetch('/healthz', {cache: 'no-store', signal: AbortSignal.timeout(10000)})
    if (!response.ok || (await response.json()).status !== 'ready') throw new Error('Unavailable')
    $('database-status').textContent = 'Database: connected'
    $('database-status').dataset.state = 'connected'
  } catch {
    $('database-status').textContent = 'Database: unavailable'
    $('database-status').dataset.state = 'unavailable'
  }
}
checkDatabase()
setInterval(checkDatabase, 30000)

let render, state, run, inFlight, camera, worker, reply, nonce
let ready = false, saving = false, pendingSave = false, size = 0
const checkpoint = 'brickshift-active-run-v1'
if (!localStorage.getItem(checkpoint) && sessionStorage.getItem(checkpoint)) {
  localStorage.setItem(checkpoint, sessionStorage.getItem(checkpoint))
  sessionStorage.removeItem(checkpoint)
}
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
function physics(message) {
  return new Promise((resolve, reject) => {
    reply = {resolve, reject}
    worker.postMessage(message)
  })
}

function createWorker() {
  worker = new Worker(new URL('./physics-worker.mjs', import.meta.url), {type:'module'})
  worker.onmessage = ({data}) => {
    const request = reply
    reply = null
    if (data.error) request.reject(new Error(data.error))
    else request.resolve(data)
  }
  worker.onerror = () => {
    const failure = new Error('Physics worker stopped. Reload to recover your run.')
    loadFailed = true
    ready = false
    error = failure.message
    reply?.reject(failure)
    reply = null
    pause()
  }
  return physics({type:'init'})
}
function hint() {
  if (error) return error
  if (saving) return 'Saving your completed recording…'
  if (pendingSave) return 'Your placement is recorded. Retry to save it.'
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
  $('launch').hidden = Boolean(nonce) || active
  $('launch').disabled = starting || saving || (!ready && !loadFailed)
  $('launch').textContent = loadFailed ? 'Retry' : starting ? 'Starting…' : 'Start playing'
  $('start').hidden = !$('launch').hidden
  $('start').disabled = starting || saving || (!ready && !loadFailed)
  $('start').textContent = loadFailed ? 'Retry' : starting ? 'Starting…' : saving ? 'Saving…' : pendingSave ? 'Retry save' : active ? 'Pause' :
    saved || expired ? 'Record again' : nonce ? 'Resume' : 'Record run'
  const status = loadFailed ? 'Unavailable' : !ready ? 'Loading' : saving ? 'Saving' : pendingSave ? 'Unsaved' : saved ? 'Saved' : expired ? 'Ended' : active ? 'Recording' :
    nonce ? 'Paused' : demo.length && !reducedMotion.matches ? 'Demo' : 'Ready'
  if ($('phase').textContent !== status) $('phase').textContent = status
  $('phase').classList.toggle('record',active)
  $('hint').textContent = hint()
  $('saving-notice').hidden = !saving
  $('touch-pad').hidden = !touch || !active
  $('restart').hidden = !nonce || saved || expired || saving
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

function applyPose(result) {
  seq = result.seq
  state = result.state
  const seconds = Math.floor(seq / HZ)
  $('timer').textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0')
  pendingSave = state.won && !saved
  expired = seq >= MAX_FRAMES && !state.won
  camera = render(state, !pendingSave && !expired && !saved)
  if (pendingSave || expired) pause()
  else paint()
}

async function finish() {
  if (saving || !pendingSave) return
  saving = true
  error = ''
  paint()
  try {
    const open = () => api('run', {nonce})
    const ticket = navigator.locks ? await navigator.locks.request('brickshift-first-run', open) : await open()
    if (run && run !== ticket.run) throw new Error('Restore the browser session that started this upload.')
    run = ticket.run
    localStorage.setItem(checkpoint, JSON.stringify({nonce, run}))
    if (!ticket.saved) {
      const {body} = await readFrames(nonce, true)
      let response
      const deadline = Date.now() + 120000
      while (true) {
        response = await fetch('/api/finish/' + nonce, {method:'POST', body, signal:AbortSignal.timeout(900000)})
        if (![429, 503].includes(response.status) || Date.now() >= deadline) break
        const seconds = Number(response.headers.get('Retry-After')) || 2
        await new Promise(resolve => setTimeout(resolve, Math.min(Math.max(seconds, 1) * 1000, deadline - Date.now())))
      }
      const result = await response.json()
      if (!response.ok || !result.saved || result.run !== run) {
        throw new Error(result.error || 'Could not confirm the save in this browser.')
      }
    }
    saved = true
    pendingSave = false
    $('saved-video').href = '/api/episode/' + run + '/mp4'
    $('saved-parquet').href = '/api/episode/' + run + '/parquet'
    $('receipt').hidden = false
    localStorage.removeItem(checkpoint)
    await discardFrames(nonce)
    void refreshCollection()
  } catch (e) {
    error = e.message + (saved ? '' : ' Your recording is kept in this tab. Retry save.')
  } finally {
    saving = false
    paint()
  }
}

function takeMouse() {
  const viewport = $('viewport')
  viewport.focus({preventScroll:true})
  if (!touch && viewport.requestPointerLock) {
    try { viewport.requestPointerLock()?.catch(() => {}) } catch {}
  }
}

async function openRun(restart) {
  const previous = !restart && JSON.parse(localStorage.getItem(checkpoint) || 'null')
  const next = previous?.nonce || newNonce()
  const log = await readFrames(next)
  let pose = await physics({type:'reset', offset:brickOffset(next)})
  if (log.controls.length) pose = await physics({type:'step', controls:log.controls})
  const old = nonce
  nonce = next
  run = previous?.run || null
  size = log.bytes
  saved = false
  demo = []
  localStorage.setItem(checkpoint, JSON.stringify({nonce, run}))
  applyPose(pose)
  $('receipt').hidden = true
  if (old && old !== next) await discardFrames(old)
}

async function start(restart = false) {
  if (starting || saving || !ready) return
  starting = true
  error = ''
  const ticket = ++attempt
  takeMouse()
  paint()
  try {
    if (inFlight) await inFlight
    if (ticket !== attempt || document.hidden) return
    if (!nonce || restart || saved || expired) await openRun(restart || saved || expired)
    if (ticket !== attempt || document.hidden || saved || expired) return
    if (pendingSave) { await finish(); return }
    active = true
    lastStep = performance.now() - 1000/HZ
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
  else if (pendingSave) void finish()
  else if (active) pause()
  else void start()
}
$('launch').onclick = toggleRun
$('start').onclick = toggleRun

async function tick() {
  const command = {
    forward: Number(keys.has('KeyW')) - Number(keys.has('KeyS')),
    turn: Number(keys.has('KeyD')) - Number(keys.has('KeyA')),
    lift: Number(keys.has('KeyQ')) - Number(keys.has('KeyE')),
    dy: Math.max(-800,Math.min(800,dy)), claw: clicks.shift() ?? null
  }
  dy = 0
  try {
    size += await appendFrame(nonce, seq, command, camera, size)
    applyPose(await physics({type:'step', controls:[command]}))
    if (pendingSave) await finish()
  } catch (e) {
    error = e.message
    pause()
  }
}

function frame(now) {
  if (active && !inFlight && !starting && now-lastStep >= 1000/HZ) {
    lastStep = Math.max(lastStep + 1000/HZ, now - 1000/HZ)
    inFlight = tick().finally(() => { inFlight = null })
  } else if (!nonce && !starting && demo.length && !document.hidden && !reducedMotion.matches) {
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
function pauseMenu() {
  suspend()
  if (nonce && !saved && !expired && !saving && !$('discard').open && !$('details').open) $('discard').showModal()
}
document.addEventListener('pointerlockchange',() => {
  const locked = document.pointerLockElement === $('viewport')
  if (locked && !active && !starting) document.exitPointerLock()
  else if (!locked && capture && (active || starting)) pauseMenu()
  capture = locked
})
document.addEventListener('keydown',e => {
  if (e.code === 'Escape' && (active || starting)) { e.preventDefault(); pauseMenu(); return }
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
    for (const format of ['mp4', 'parquet']) {
      const link = $(format)
      const episode = saved ? run : dash.latest_media && dash.latest
      link.hidden = !episode
      if (episode) link.href = '/api/episode/' + episode + '/' + format
    }
  } catch (e) { $('mine').textContent = e.message }
}
$('help').onclick = showDetails
$('close-details').onclick = () => $('details').close()
$('restart').onclick = () => { $('details').close(); $('discard').showModal() }
$('cancel-restart').onclick = () => { $('discard').close(); void start() }
$('confirm-restart').onclick = () => { $('discard').close(); void start(true) }

async function boot() {
  try {
    const activeNonce = JSON.parse(localStorage.getItem(checkpoint) || 'null')?.nonce
    const [data] = await Promise.all([api('model'), createWorker(), clearOldFrames(activeNonce)])
    render = createView($('scene'),$('wrist-view'),data.model)
    state = data.state
    render(state)
    if (localStorage.getItem(checkpoint)) {
      await openRun(false)
      if (pendingSave) void finish()
    }
    ready = true
  } catch (e) {
    loadFailed = true
    error = 'Could not open the workcell. '+e.message
  }
  paint()
  if (!ready) return
  requestAnimationFrame(frame)
  // The pre-start motion is unscored and uses the same two cameras as the run.
  if (!reducedMotion.matches) {
    try {
      const frames = await api('tutorial')
      if (!nonce) demo = frames
      paint()
    } catch {}
  }
}
void refreshCollection()
void boot()
if (location.hash === '#leaderboard') void showDetails()
