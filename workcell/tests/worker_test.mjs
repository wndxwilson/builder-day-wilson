// Exercise the physics module shared by the browser worker and the verifier.
import {strict as assert} from 'node:assert'
import {readFileSync} from 'node:fs'
import {gunzipSync} from 'node:zlib'
import {createWorld} from '../web/simulation.mjs'
import {MAX_FRAMES} from '../web/task.mjs'

const xml = readFileSync(process.argv[2], 'utf8')
const wasmBinary = gunzipSync(readFileSync(new URL('../web/vendor/mujoco.wasm.gz', import.meta.url)))
const world = await createWorld(xml, {wasmBinary})
const cmds = JSON.parse(readFileSync(0,'utf8'))
world.reset([0,0])
const initial = world.observation()
world.step({dy:25})
assert.ok(world.d.ctrl[3] > initial.joints[3])
world.reset([.005,-.01])
assert.ok(Math.abs(world.observation().brick[0] - initial.brick[0] - .005) < .0001)
for (let i = 0; i < 2; i++) {
  world.reset([0,0])
  assert.deepEqual(world.observation(), initial)
  for (const cmd of cmds) world.step(cmd)
  assert.ok(world.won && world.state().inside && !world.held)
  assert.throws(() => world.step({}))
}
world.reset([0,0])
world.seq = MAX_FRAMES-1
world.step({})
assert.throws(() => world.step({}))
