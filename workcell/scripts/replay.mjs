// Verify a submitted input log with exactly the same engine and controller as the browser.
import {readFileSync} from 'node:fs'
import {gunzipSync} from 'node:zlib'
import {once} from 'node:events'
import {createWorld} from '../web/simulation.mjs'
import {HZ} from '../web/task.mjs'

const [scene, x, y] = process.argv.slice(2)
const wasmBinary = gunzipSync(readFileSync(new URL('../web/vendor/mujoco.wasm.gz', import.meta.url)))
const world = await createWorld(readFileSync(scene, 'utf8'), {wasmBinary})
world.reset([Number(x), Number(y)])
let raw = ''
for await (const chunk of process.stdin) raw += chunk
const controls = JSON.parse(raw)
async function write(row) {
  if (!process.stdout.write(JSON.stringify(row) + '\n')) await once(process.stdout, 'drain')
}
await write({initial:world.observation(), bin_xyz:[...world.d.xpos.subarray(3*world.bin, 3*world.bin+3)],
             engine_version:world.mj.mj_versionString()})
for (const input of controls) {
  if (world.won) process.exit(2)
  world.step(input)
  await write({t:world.seq/HZ, input, action:[...world.d.ctrl], observation:world.observation()})
}
if (!world.won) process.exitCode = 2
