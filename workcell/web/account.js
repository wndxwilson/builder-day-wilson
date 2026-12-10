const el=id=>document.getElementById(id)
let signup=true
function mode(create){
  signup=create;el('submit').textContent=create?'Create account':'Sign in'
  el('swap').textContent=create?'Sign in instead':'Create an account'
  const password=el('member').elements.password
  password.minLength=create?8:1;password.autocomplete=create?'new-password':'current-password'
  el('intro').textContent=create?'Keep your current demos under a name you can use on another device.':'Sign in to access the demos saved on your named account.'
}
async function request(path,body){
  const response=await fetch('/api/'+path,body?{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)}:{})
  const data=await response.json()
  if(!response.ok)throw new Error(data.error||'Could not complete the request.')
  return data
}
el('swap').onclick=()=>mode(!signup)
el('member').onsubmit=async e=>{
  e.preventDefault();el('submit').disabled=true
  try{const f=e.target.elements;await request(signup?'signup':'login',{handle:f.handle.value.trim(),password:f.password.value});location.assign('/')}
  catch(err){el('notice').textContent=err.message}
  finally{el('submit').disabled=false}
}
el('logout').onclick=async()=>{try{await request('logout',{});location.assign('/')}catch(err){el('notice').textContent=err.message}}
mode(true)
try{
  const {user}=await request('dashboard')
  if(user && !user.name.startsWith('Guest-')){
    el('heading').textContent=user.name;el('intro').textContent='Your placements and downloads are saved to this player account.'
    el('member').hidden=true;el('logout').hidden=false
  }
}catch(err){el('notice').textContent=err.message}
