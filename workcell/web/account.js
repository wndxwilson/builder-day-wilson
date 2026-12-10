export async function openAccount(panel, api) {
  panel.hidden = false
  if (panel.childElementCount) { panel.querySelector('input,button')?.focus(); return }
  const {user, account_login} = await api('dashboard')
  if (!account_login) return
  const named = user && !user.name.startsWith('Guest-')
  const heading = document.createElement('h3')
  heading.textContent = named ? user.name : 'Player account'
  const notice = document.createElement('p')
  notice.setAttribute('role','status')
  panel.append(heading)
  if (named) {
    const logout = document.createElement('button')
    logout.textContent = 'Sign out'
    logout.onclick = async () => {
      try { await api('logout',{}); location.assign('/') }
      catch (e) { notice.textContent=e.message }
    }
    panel.append(logout,notice)
    return
  }
  const form = document.createElement('form')
  form.innerHTML = '<label>Player name<input name="handle" autocomplete="username" minlength="3" maxlength="24" required></label><label>Password<input name="password" type="password" maxlength="128" required></label><button type="submit"></button> <button type="button"></button>'
  const [submit,swap] = form.querySelectorAll('button')
  let create = true
  function showMode() {
    submit.textContent = create ? 'Create account' : 'Sign in'
    swap.textContent = create ? 'Sign in instead' : 'Create an account'
    form.elements.password.autocomplete = create ? 'new-password' : 'current-password'
    form.elements.password.minLength = create ? 8 : 1
  }
  swap.onclick = () => { create = !create; showMode() }
  form.onsubmit = async e => {
    e.preventDefault()
    submit.disabled = true
    try {
      await api(create?'signup':'login',{handle:form.elements.handle.value.trim(),password:form.elements.password.value})
      location.assign('/')
    } catch (e) { notice.textContent = e.message }
    finally { submit.disabled = false }
  }
  showMode()
  panel.append(form,notice)
  form.elements.handle.focus()
}
