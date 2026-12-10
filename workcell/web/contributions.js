import {createClient} from 'https://esm.sh/@supabase/supabase-js@2.49.1'
const el = id => document.getElementById(id)
let client, session
const candidate = new URLSearchParams(location.search).get('run')
if (candidate && /^[0-9a-f]{32}$/.test(candidate)) sessionStorage.setItem('brickshift-contribution-run',candidate)
async function checked(request) {
  const {data, error} = await request
  if (error) throw error
  return data
}
function onError(error) { el('status').textContent = error.message || 'Unable to load contributions.' }
async function reload() {
  session = (await checked(client.auth.getSession())).session
  const board = await checked(client.rpc('brickshift_leaderboard'))
  el('leaders').replaceChildren(...board.leaders.map(row => {
    const li = document.createElement('li')
    li.value = row.rank
    li.textContent = row.handle + ' — ' + row.demos + ' accepted, ' + row.minutes + ' min'
    return li
  }))
  el('standing').textContent = board.mine?.rank ? 'Your rank: #' + board.mine.rank : board.total + ' accepted demonstrations'
  el('session').hidden = false
  el('session').textContent = session ? 'Sign out' : 'Sign in with Google'
  el('runs').hidden = el('profile').hidden = !session
  el('status').textContent = ''
  el('send-run').hidden = !session || !sessionStorage.getItem('brickshift-contribution-run')
  if (!session) { el('history').replaceChildren(); el('handle').value = ''; return }
  const profile = await checked(client.from('brickshift_profiles').select('handle').maybeSingle())
  el('handle').value = profile?.handle || ''
  const rows = await checked(client.from('brickshift_runs').select('id,frames,status,rejection_reason,created_at').order('created_at',{ascending:false}).limit(100))
  el('history').replaceChildren(...rows.map(row => {
    const li = document.createElement('li')
    li.textContent = new Date(row.created_at).toLocaleString() + ' · ' + row.frames + ' frames · ' + row.status
    if (row.rejection_reason) li.append(' — ' + row.rejection_reason)
    if (row.status === 'ready') {
      const submit = document.createElement('button')
      submit.textContent = 'Submit run'
      submit.onclick = async () => {
        submit.disabled = true
        try { await checked(client.rpc('brickshift_submit_run',{p_id:row.id})); await reload() }
        catch (error) { onError(error); submit.disabled = false }
      }
      li.append(submit)
    }
    return li
  }))
  const queue = await checked(client.from('brickshift_captures').select('id,finished_at,error').order('created_at',{ascending:false}).limit(100))
  for (const job of queue.filter(job => !rows.some(row => row.id === job.id))) {
    const li = document.createElement('li')
    li.textContent = job.error || 'Preparing your camera recordings…'
    el('history').prepend(li)
  }
  if (!rows.length && !queue.length) el('history').textContent = 'No submissions yet.'
}
el('profile').querySelector('form').onsubmit = async e => {
  e.preventDefault()
  try {
    const existing = await checked(client.from('brickshift_profiles').select('handle').maybeSingle())
    const handle = el('handle').value.trim()
    await checked(existing ? client.from('brickshift_profiles').update({handle}).eq('user_id',session.user.id) : client.from('brickshift_profiles').insert({handle}))
    await reload()
  } catch (error) { onError(error) }
}
el('session').onclick = async () => {
  try {
    if (session) { await checked(client.auth.signOut()); await reload() }
    else await checked(client.auth.signInWithOAuth({provider:'google',options:{redirectTo:location.origin+'/contributions.html'}}))
  } catch (error) { onError(error) }
}
el('send-run').onclick = async () => {
  el('send-run').disabled = true
  try {
    const response = await fetch('/api/contributions/queue', {method:'POST',
      headers:{'Content-Type':'application/json', Authorization:'Bearer '+session.access_token},
      body:JSON.stringify({run:sessionStorage.getItem('brickshift-contribution-run')})})
    const result = await response.json()
    if (!response.ok) throw new Error(result.error || 'Unable to submit.')
    sessionStorage.removeItem('brickshift-contribution-run')
    history.replaceState(null,'','/contributions.html')
    await reload()
    el('status').textContent = 'Recording submitted. Refresh to see validation and rank.'
  } catch (error) { onError(error) } finally { el('send-run').disabled = false }
}
el('refresh').onclick = () => client && reload().catch(onError)
try {
  const response = await fetch('/api/contributions/config')
  if (!response.ok) throw new Error('Contributions are not configured on this host.')
  const {url,key} = await response.json()
  client = createClient(url,key,{auth:{flowType:'pkce'}})
  await reload()
} catch (error) { onError(error) }
