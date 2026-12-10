// Camera blobs live in IndexedDB so a paused or unsent run can survive a reload.
const DB_NAME = 'brickshift-recordings-v1'
const MAX_BYTES = 192 * 1024 * 1024
let database
function db() {
  if (!database) database = new Promise((resolve, reject) => {
    const open = indexedDB.open(DB_NAME, 1)
    open.onupgradeneeded = () => open.result.createObjectStore('frames')
    open.onsuccess = () => resolve(open.result)
    open.onerror = () => reject(open.error)
  })
  return database
}
const range = nonce => IDBKeyRange.bound([nonce, 0], [nonce, Number.MAX_SAFE_INTEGER])
async function transaction(mode, perform) {
  const tx = (await db()).transaction('frames', mode)
  return new Promise((resolve, reject) => {
    tx.oncomplete = () => resolve()
    tx.onabort = () => reject(tx.error || new Error('Local recording storage is unavailable.'))
    perform(tx.objectStore('frames'))
  })
}
export function newNonce() {
  const random = crypto.getRandomValues(new Uint8Array(10))
  return Date.now().toString(16).padStart(12, '0') + [...random].map(n => n.toString(16).padStart(2,'0')).join('')
}
export function clearOldFrames(activeNonce) {
  const cutoff = (Date.now() - 7*86400000).toString(16).padStart(12, '0')
  return transaction('readwrite', store => {
    const scan = store.openCursor(IDBKeyRange.upperBound([cutoff]))
    scan.onsuccess = () => {
      const cursor = scan.result
      if (!cursor) return
      if (cursor.key[0] !== activeNonce) cursor.delete()
      cursor.continue()
    }
  })
}
export function discardFrames(nonce) {
  return transaction('readwrite', store => store.delete(range(nonce)))
}
export async function appendFrame(nonce, seq, motion, camera, bytes) {
  const jpeg = await new Promise((resolve, reject) => camera.toBlob(
    blob => blob ? resolve(blob) : reject(new Error('Camera capture failed. Resume to retry.')), 'image/jpeg', .70))
  if (jpeg.size > 72*1024) throw new Error('Camera frame exceeds the recording limit.')
  const packet = new Blob([JSON.stringify({...motion, bytes:jpeg.size}) + '\n', jpeg])
  if (bytes + packet.size > MAX_BYTES) throw new Error('Recording size limit reached. Restart the run.')
  try {
    await transaction('readwrite', store => store.add({motion, packet}, [nonce, seq]))
  } catch (e) {
    if (e.name === 'ConstraintError') throw new Error('Another tab recorded this frame. Reload to resume it.')
    throw e
  }
  return packet.size
}
export async function readFrames(nonce, upload = false) {
  const parts = [], controls = []
  let bytes = 0
  await transaction('readonly', store => {
    const scan = store.openCursor(range(nonce))
    scan.onsuccess = () => {
      const cursor = scan.result
      if (!cursor) return
      const {motion, packet} = cursor.value
      bytes += packet.size
      if (upload) parts.push(packet)
      else controls.push(motion)
      cursor.continue()
    }
  })
  return {controls, bytes, body:upload ? new Blob(parts, {type:'application/octet-stream'}) : null}
}
