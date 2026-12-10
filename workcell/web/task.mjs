export const HZ = 25
export const MAX_FRAMES = HZ * 600
export function brickOffset(nonce) {
  return [(parseInt(nonce.slice(-4,-2),16) % 41 - 30) / 1000,
          (parseInt(nonce.slice(-2),16) % 61 - 25) / 1000]
}
