import { createView } from './view.js'

const $ = id => document.getElementById(id)
const keys = new Set(), clicks = []
const motionKeys = new Set(['KeyW','KeyS','KeyA','KeyD','KeyQ','KeyE'])
let dash=null, render=null, state=null, run=null, seq=0, saved=false, active=false, starting=false
let working=false, inFlight=null, retry=null, generation=0, dy=0, camera='bench'
let lesson=null, lessonStart=null, lessonIndex=-1, learning=false
let inputMode='free', lastTick=0, error='', forceNew=false
const video=$('demo-video')
let highlightsRun=null
const highlights=new Set()

function stopPreview(){
  video.pause()
  video.hidden=true
}
async function playPreview(){
  if(!video.getAttribute('src')) video.src='/demo.mp4'
  video.currentTime=0;video.hidden=false;paint()
  try{await video.play()}
  catch(e){if(e.name!=='AbortError'){stopPreview();paint()}}
}
video.onended=()=>{stopPreview();paint()}
video.onerror=()=>{stopPreview();paint()}

async function api(path, data) {
  const response=await fetch('/api/'+path, data===undefined
    ? {signal:AbortSignal.timeout(30000)}
    : {method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(data),signal:AbortSignal.timeout(20000)})
  const result=await response.json()
  if(!response.ok) throw Object.assign(new Error(result.error||'Request failed.'),{status:response.status})
  return result
}
// Keep one command outstanding. HTTP can replay its sequence if the socket closes.
let channel=null, pendingFrame=null
function closeChannel(){
  if(channel) channel.close()
  channel=null
}
function openChannel(){
  if(channel || !('WebSocket' in window)) return
  const socket=new WebSocket((location.protocol==='https:'?'wss://':'ws://')+location.host+'/api/control')
  channel=socket
  socket.onmessage=event=>{
    if(socket!==channel || !pendingFrame) return
    const pending=pendingFrame;pendingFrame=null
    clearTimeout(pending.timer)
    try{
      const value=JSON.parse(event.data)
      if(value.error) pending.reject(Object.assign(new Error(value.error),{status:value.status}))
      else pending.resolve(value)
    }catch(e){pending.reject(e)}
  }
  socket.onclose=()=>{
    if(socket===channel) channel=null
    if(pendingFrame?.socket===socket){
      const pending=pendingFrame;pendingFrame=null;clearTimeout(pending.timer)
      pending.reject(new Error('Control connection closed.'))
    }
  }
}
async function sendFrame(command){
  const socket=channel
  if(socket?.readyState!==1) return api('step',command)
  try{
    return await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>{closeChannel();reject(new Error('Frame timed out.'))},3500)
      pendingFrame={socket,resolve,reject,timer}
      socket.send(JSON.stringify(command))
    })
  }catch(e){
    if(e.status) throw e
    return api('step',command)
  }
}
function endLesson(){
  if(!learning) return
  learning=false; lessonStart=null;lessonIndex=-1;state=initial;draw()
}
function pause() {
  stopPreview()
  endLesson()
  active=false; keys.clear(); clicks.length=0; dy=0
  if(document.pointerLockElement) document.exitPointerLock()
  inputMode='free'
  paint()
}
function describe() {
  if(saved) return 'Placement verified. Your demonstration is saved.'
  if(state?.held && state.inside) return 'Over the bin. Right-click to release.'
  if(state?.held) return 'Press Q to lift, then turn right with D toward the bin.'
  if(state?.picked && !state.closed && state.inside) return 'Let the brick settle in the bin.'
  if(state?.closed) return 'Empty grasp. Right-click to reopen.'
  if(state?.near) return 'Brick in reach. Left-click to close.'
  if(state?.limited) return 'Motion limit. Reverse the input or raise the arm.'
  return 'W reaches toward the brick. E lowers the gripper.'
}
function paint() {
  const ready=!!(dash && render && state)
  $('start').disabled=!ready || starting
  $('start').textContent=!ready?'Loading robot…':starting?'Starting…':saved?'Play again':active?'Pause run':run?'Resume run':'Start a run'
  $('tutorial').hidden=!!run || starting
  const playing=learning || !video.hidden
  $('watch-label').textContent=playing?'Stop demo':'Watch demo'
  $('tutorial').setAttribute('aria-pressed',String(playing))
  $('phase').textContent=playing?'Demo replay':saved?'Saved':active?'Recording':run?'Paused':ready?'Ready':'Loading'
  $('phase').classList.toggle('record',active)
  $('jaw').textContent=state?.held?'Brick held':state?.closed?'Gripper closed':'Gripper open'
  $('jaw').hidden=!video.hidden
  $('cam-title').textContent=!video.hidden || camera==='bench'?'Workbench':'Wrist camera'
  document.querySelector('.cam-switch').hidden=!video.hidden
  $('clock').hidden=$('frames').hidden=!run
  $('frames').textContent=seq.toLocaleString()+' frames'
  const t=seq/25
  $('clock').textContent=String(Math.floor(t/60)).padStart(2,'0')+':'+(t%60).toFixed(1).padStart(4,'0')
  $('callout').hidden=!run && !learning
  $('callout').textContent=learning?(lesson?.[lessonIndex]?.caption??'Opening demonstration…'):describe()
  $('message').textContent=error || (active && inputMode==='relative' && !isTouch?'Keep the pointer over the workcell. Esc pauses.':'')
  $('run-actions').hidden=!run
  $('restart').hidden=saved
  $('download').hidden=!saved
  if(saved) $('download').href='/api/episode/'+run
  $('reticle').hidden=!video.hidden || camera!=='wrist'
  $('highlights').hidden=!saved || !highlights.size
  const phase=saved?3:state?.picked?2:state?.near||state?.closed?1:0
  Array.from($('stages').children).forEach((li,i)=>{
    li.classList.toggle('current',(!!run || learning) && i===phase)
    li.classList.toggle('done',(!!run || learning) && i<phase)
  })
}
function draw(){if(state && render) render(state,camera)}
function changeCamera(value){
  camera=value
  document.querySelectorAll('[data-cam]').forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.cam===value)))
  draw();paint()
}
function errorText(e){
  return e instanceof TypeError || e.name==='TimeoutError'?'Connection interrupted. Resume to retry the same frame.':e.message
}
function captureHighlight(){
  if(highlightsRun!==run){
    highlightsRun=run
    highlights.clear()
    $('snapshots').replaceChildren()
  }
  const label=saved?'Place':state.held?'Grip':state.near?'Reach':null
  const canvas=$('scene').querySelector('canvas')
  if(!label || !canvas || highlights.has(label) || !canvas.clientWidth) return
  const thumb=document.createElement('canvas')
  thumb.width=240;thumb.height=Math.round(240*canvas.height/canvas.width)
  thumb.getContext('2d').drawImage(canvas,0,0,thumb.width,thumb.height)
  const figure=document.createElement('figure'), caption=document.createElement('figcaption')
  const image=document.createElement('img')
  caption.textContent=label;image.alt=label+' in your recorded run'
  image.src=thumb.toDataURL('image/jpeg',.8)
  figure.append(image,caption);$('snapshots').append(figure)
  highlights.add(label)
}
function accept(result) {
  run=result.run; seq=result.seq; state=result.state; saved=result.saved
  if(saved) pause()
  draw();captureHighlight();paint()
}
async function dashboard(){
  dash=await api('dashboard')
  const mine=dash.mine
  $('account').textContent=dash.user?.name??'My demos'
  $('my-total').textContent=mine?.demos??0
  $('all-total').textContent=dash.total
  $('my-rank').textContent=mine?.demos?'Your rank is #'+mine.rank+' with '+mine.demos+' saved demos.':''
  $('rows').replaceChildren(...dash.leaders.map(row=>{
    const tr=document.createElement('tr')
    if(row.id===dash.user?.id) tr.className='you'
    for(const value of ['#'+row.rank,row.handle,row.demos,row.frames.toLocaleString()]){
      const td=document.createElement('td');td.textContent=value;tr.append(td)
    }
    return tr
  }))
  $('empty').hidden=!!dash.leaders.length
  $('profile-name').textContent=dash.user?.name??'Your demos'
  $('profile-stats').textContent=mine ? mine.demos+' saved demonstrations · '+mine.frames+' frames' : 'Your first successful placement will appear here.'
  $('account-settings').hidden=!dash.account_login
  $('profile-download').hidden=!dash.latest
  if(dash.latest) $('profile-download').href='/api/dataset'
  paint()
}
$('account').onclick=()=>{
  pause()
  $('profile').showModal()
}
document.querySelectorAll('.cross,.cross-cancel').forEach(b=>b.onclick=()=>b.closest('dialog').close())

const isTouch=matchMedia('(pointer:coarse)').matches
const pad=$('touch-pad')
pad.hidden=!isTouch
pad.addEventListener('pointerdown',e=>{
  const button=e.target.closest('button')
  if(!button || !active) return
  e.preventDefault();button.setPointerCapture(e.pointerId)
  if(button.dataset.key)keys.add(button.dataset.key)
  else if(button.dataset.jaw)clicks.push(button.dataset.jaw)
  else dy+=Number(button.dataset.tilt)
})
pad.addEventListener('lostpointercapture',e=>{if(e.target.dataset.key)keys.delete(e.target.dataset.key)})
function takeMouse(){
  const viewport=$('viewport')
  viewport.focus({preventScroll:true})
  inputMode='relative'
  if(isTouch || !viewport.requestPointerLock) return
  try {
    const result=viewport.requestPointerLock()
    result?.catch(()=>{if(active||starting){inputMode='relative';paint()}})
  } catch {inputMode='relative'}
}
async function start(restart=false){
  if(starting) return
  stopPreview()
  endLesson()
  starting=true;const ticket=++generation;error=''
  // Request capture directly inside the user gesture, before awaiting the simulator.
  takeMouse();paint()
  try{
    if(!render || !dash || !state){
      await startup
      if(!render || !dash || !state || ticket!==generation || document.hidden || $('workpage').hidden){
        pause();return
      }
    }
    if(inFlight) await inFlight
    if(!run || restart || saved || forceNew){
      const openRun=()=>api('run',{restart:restart||saved||forceNew})
      // Two first-time tabs must see the same browser session before starting.
      const result=!dash.user && navigator.locks
        ? await navigator.locks.request('brickshift-first-run',openRun)
        : await openRun()
      if(result.user.id!==dash.user?.id) await dashboard()
      retry=null;forceNew=false;accept(result)
      if(result.saved && !restart){starting=false;pause();await dashboard();return}
    }
    if(ticket!==generation || document.hidden || $('workpage').hidden){
      pause();return
    }
    active=true;lastTick=0;openChannel()
  }catch(e){error=errorText(e);pause()}
  finally{starting=false;paint()}
}
$('start').onclick=()=>{if(active){pause();return}void start()}
$('restart').onclick=()=>{pause();$('discard').showModal()}
$('confirm-restart').onclick=()=>{$('discard').close();void start(true)}
async function tick(){
  working=true
  const command=retry??{
    run,seq,forward:Number(keys.has('KeyW'))-Number(keys.has('KeyS')),
    turn:Number(keys.has('KeyD'))-Number(keys.has('KeyA')),
    lift:Number(keys.has('KeyQ'))-Number(keys.has('KeyE')),
    dy:Math.max(-800,Math.min(800,dy)),claw:clicks.shift()??null
  }
  if(!retry)dy=0
  const ticket=generation
  try{
    const result=await sendFrame(command)
    if(ticket!==generation) return
    retry=null;accept(result)
    if(result.saved) await dashboard()
  }catch(e){
    if(ticket!==generation) return
    if(e.status===409){forceNew=true;retry=null}
    else retry=command
    error=errorText(e);pause()
    if(e.status===401){run=null;retry=null;seq=0;state=initial;draw();await dashboard()}
  }finally{working=false}
}
$('tutorial').onclick=async()=>{
  if(!video.hidden){stopPreview();paint();return}
  if(learning){endLesson();paint();return}
  if(!render){void playPreview();return}
  learning=true;error='';paint()
  try{lesson??=await api('tutorial')}
  catch(e){endLesson();error=errorText(e);paint()}
}
function frame(now){
  if(learning && lesson){
    lessonStart??=now
    const index=Math.floor((now-lessonStart)/76)
    if(index>=lesson.length){endLesson();paint()}
    else if(index!==lessonIndex){
      lessonIndex=index;state=lesson[index].state;draw();paint()
    }
  }
  if(active && !working && !starting && now-lastTick>=39){
    lastTick=now;inFlight=tick()
  }
  requestAnimationFrame(frame)
}
document.addEventListener('pointerlockchange',()=>{
  if(document.pointerLockElement===$('viewport')){
    if(!active&&!starting){document.exitPointerLock();return}
    inputMode='locked'
  }else if(inputMode==='locked'){if(starting)generation++;pause()}
})
document.addEventListener('keydown',e=>{
  if(e.code==='Escape' && (active||starting)){if(starting)generation++;pause();return}
  if(!active)return
  if(e.code==='KeyC' && !e.repeat){changeCamera(camera==='bench'?'wrist':'bench');return}
  if(motionKeys.has(e.code)){e.preventDefault();keys.add(e.code)}
})
document.addEventListener('keyup',e=>keys.delete(e.code))
$('viewport').addEventListener('mousemove',e=>{if(active)dy+=e.movementY})
$('viewport').addEventListener('mousedown',e=>{
  if(active && !e.target.closest('button') && [0,2].includes(e.button)){
    e.preventDefault();clicks.push(e.button===0?'close':'open')
  }
})
$('viewport').oncontextmenu=e=>e.preventDefault()
$('viewport').addEventListener('mouseleave',()=>{if(active && inputMode==='relative' && !isTouch) pause()})
document.querySelectorAll('[data-cam]').forEach(b=>b.onclick=()=>changeCamera(b.dataset.cam))
function suspend(){if(starting)generation++;pause()}
window.addEventListener('blur',suspend)
document.addEventListener('visibilitychange',()=>{if(document.hidden)suspend()})
function bindPortal(play) {
  const input = $('cmd-input')
  const feedback = $('cmd-feedback')
  const preview = $('portal-video')

  function execute(value) {
    const command = value.trim().toLowerCase().replace(/^\//, '')
    feedback.textContent = ''
    switch (command) {
      case 'play':
        play()
        break
      case 'demo':
        preview.currentTime = 0
        preview.play().catch(() => { feedback.textContent = 'Press play on the bench camera to watch.' })
        preview.focus({preventScroll:true})
        preview.scrollIntoView?.({block:'nearest'})
        break
      case 'scores':
        location.hash = 'leaderboard'
        break
      default:
        feedback.textContent = command && command !== 'help'
          ? 'Unknown command. Try /play, /demo, or /scores.'
          : 'Choose /play, /demo, or /scores.'
    }
  }

  $('cmd-form').onsubmit = event => {
    event.preventDefault()
    input.select()
    execute(input.value)
  }
  document.querySelectorAll('[data-command]').forEach(button => {
    button.onclick = () => execute(button.dataset.command)
  })
}
function route(){
  const page = location.hash === '#leaderboard' ? 'leaderboard'
    : !location.hash || location.hash === '#portal' ? 'portal' : 'workcell'
  if(page!=='workcell') suspend()
  if(page!=='portal') $('portal-video').pause()
  document.body.dataset.page=page
  document.querySelector('meta[name="theme-color"]').content=page==='portal'?'#162326':'#fbf8f1'
  $('portalpage').hidden=page!=='portal'
  $('rankpage').hidden=page!=='leaderboard'
  $('workpage').hidden=page!=='workcell'
  for(const [item,name] of [[document.querySelector('.brand'),'portal'],[$('nav-rank'),'leaderboard'],[$('nav-work'),'workcell']]){
    if(name===page) item.setAttribute('aria-current','page')
    else item.removeAttribute('aria-current')
  }
  if(page==='leaderboard') dashboard().catch(e=>{$('empty').hidden=false;$('empty').textContent=errorText(e)})
  if(page==='workcell') draw()
}
bindPortal(() => {
  history.pushState(null,'','#workcell')
  route()
  if (!starting && !active) void start()
})
window.addEventListener('hashchange',route)
let initial=null
async function boot(){
  try{
    const [data]=await Promise.all([api('model'),dashboard()])
    initial=state=data.state
    render=createView($('scene'),data.model)
    draw();paint()
  }catch(e){error='Could not open the simulation. Use a desktop browser with WebGL 2, then reload. '+errorText(e);paint();$('start').textContent='Workcell unavailable'}
}
route();const startup=boot();requestAnimationFrame(frame)
if(!document.hidden && !matchMedia('(prefers-reduced-motion: reduce)').matches){
  if(!$('portalpage').hidden) $('portal-video').play().catch(()=>{})
  else if(!$('workpage').hidden) void playPreview()
}
