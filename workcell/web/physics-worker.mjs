import {createWorld} from './simulation.mjs'

let world
self.onmessage = async ({data}) => {
  try {
    if (data.type === 'init') {
      const response = await fetch('/api/physics')
      if (!response.ok) throw new Error('Could not load the collision model.')
      world = await createWorld(await response.text())
    } else if (data.type === 'reset') {
      world.reset(data.offset)
    } else {
      for (const input of data.controls) world.step(input)
    }
    self.postMessage({seq:world.seq, state:data.type === 'init' ? null : world.state()})
  } catch (e) { self.postMessage({error:String(e.message || e)}) }
}
