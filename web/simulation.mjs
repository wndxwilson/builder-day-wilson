import loadMujoco from './vendor/mujoco.mjs'

import {HZ, MAX_FRAMES} from './task.mjs'
const HOME = [-.18792114, -1.07805730, 1.15505842, .90299078, Math.PI / 2, 1]
const JOINTS = ['shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll', 'gripper']
const clamp = (v, low, high) => Math.min(high, Math.max(low, v))
const vec = (array, index, size = 3) => array.subarray(index * size, (index + 1) * size)
const dot = (a, b) => a[0]*b[0] + a[1]*b[1] + a[2]*b[2]
const diff = (a, b) => [a[0]-b[0], a[1]-b[1], a[2]-b[2]]
const cross = (a, b) => [a[1]*b[2]-a[2]*b[1], a[2]*b[0]-a[0]*b[2], a[0]*b[1]-a[1]*b[0]]

export async function createWorld(xml, options = {}) {
  const mj = await loadMujoco(options)
  mj.FS.writeFile('workcell.xml', xml)
  const model = mj.MjModel.mj_loadXML('workcell.xml')
  mj.FS.unlink('workcell.xml')
  return new World(mj, model)
}

class World {
  constructor(mj, model) {
    this.mj = mj
    this.m = model
    this.d = new mj.MjData(model)
    this.work = new mj.MjData(model)
    const id = (type, name) => mj.mj_name2id(model, mj.mjtObj['mjOBJ_' + type].value, name)
    this.joints = JOINTS.map(name => id('JOINT', name))
    this.qpos = this.joints.map(i => model.jnt_qposadr[i])
    this.servos = JOINTS.map(name => id('ACTUATOR', name))
    this.range = this.joints.map((j, i) => {
      const a = this.servos[i]
      return [Math.max(model.jnt_range[2*j], model.actuator_ctrlrange[2*a]),
              Math.min(model.jnt_range[2*j+1], model.actuator_ctrlrange[2*a+1])]
    })
    this.site = id('SITE', 'fps_tip')
    this.grip = id('BODY', 'gripper')
    this.brick = id('BODY', 'brick')
    this.bin = id('BODY', 'bin')
    this.shape = id('GEOM', 'brick_shape')
    this.floor = id('GEOM', 'bin_floor')
    const far = id('GEOM', 'bin_far'), left = id('GEOM', 'bin_left')
    this.bounds = [model.geom_pos[3*far]-model.geom_size[3*far],
                   model.geom_pos[3*left+1]-model.geom_size[3*left+1]]
    const free = id('JOINT', 'brick_free')
    this.brickQ = model.jnt_qposadr[free]
    this.brickV = model.jnt_dofadr[free]
    this.weld = id('EQUALITY', 'assist')
    this.camera = id('CAMERA', 'fps_wrist')
    this.visible = Array.from({length:model.ngeom}, (_, i) => i).filter(i => [0,2].includes(model.geom_group[i]))
    this.substeps = Math.round(1 / (HZ * model.opt.timestep))
  }

  reset(offset) {
    const {mj, m, d} = this
    mj.mj_resetData(m, d)
    this.target = HOME.slice()
    this.qpos.forEach((q, i) => { d.qpos[q] = d.ctrl[this.servos[i]] = HOME[i] })
    d.qpos[this.brickQ] += offset[0]
    d.qpos[this.brickQ+1] += offset[1]
    this.held = this.closed = this.picked = this.released = this.won = this.limited = false
    this.settled = this.seq = 0
    this.integrate(180)
  }

  integrate(n) {
    for (let i = 0; i < n; i++) this.mj.mj_step(this.m, this.d)
    this.mj.mj_forward(this.m, this.d)
  }

  tipAt(q) {
    this.qpos.forEach((address, i) => { this.work.qpos[address] = q[i] })
    this.mj.mj_kinematics(this.m, this.work)
    return vec(this.work.site_xpos, this.site)
  }

  translate(q, reach, lift) {
    const tip = this.tipAt(q)
    const normal = vec(this.work.xaxis, this.joints[1])
    const radial = [normal[1], -normal[0], 0]
    const scale = .1 / (HZ * Math.max(1, Math.hypot(reach, lift)))
    const goal = [dot(radial, tip) + scale*reach, tip[2] + scale*lift]
    for (let n = 0; n < 12; n++) {
      const p = this.tipAt(q)
      const dx = goal[0] - dot(radial, p), dz = goal[1] - p[2]
      if (Math.hypot(dx, dz) < 2e-6) return true
      // The translational Jacobian of a hinge is axis × (tip − anchor).
      const [s, e] = this.joints.slice(1, 3).map(j =>
        cross(vec(this.work.xaxis, j), diff(p, vec(this.work.xanchor, j))))
      const a = dot(radial, s), b = dot(radial, e), c = s[2], d = e[2]
      const xx = a*a + b*b + 1e-7, xz = a*c + b*d, zz = c*c + d*d + 1e-7
      const det = xx*zz - xz*xz
      const u = (zz*dx - xz*dz)/det, v = (xx*dz - xz*dx)/det
      q[1] = clamp(q[1] + clamp(a*u+c*v, -.12, .12), ...this.range[1])
      q[2] = clamp(q[2] + clamp(b*u+d*v, -.12, .12), ...this.range[2])
    }
    return false
  }

  move({forward, turn, lift, dy}) {
    const q = this.target.slice()
    const pan = q[0] + turn/HZ, tilt = q[3] + dy*.0026
    q[0] = clamp(pan, ...this.range[0])
    q[3] = clamp(tilt, ...this.range[3])
    this.limited = q[0] !== pan || q[3] !== tilt
    if ((forward || lift) && !this.translate(q, forward, lift)) {
      q[1] = this.target[1]
      q[2] = this.target[2]
      this.limited = true
    }
    if (this.tipAt(q)[2] < .009) { this.limited = true; return }
    this.target = q
    this.servos.slice(0, 5).forEach((a, i) => { this.d.ctrl[a] = q[i] })
  }

  near() {
    return Math.hypot(...diff(vec(this.d.site_xpos, this.site), vec(this.d.xpos, this.brick))) < .021
  }

  claw(action) {
    const {d, m} = this
    if (action === 'open') {
      d.ctrl[this.servos[5]] = 1
      this.closed = false
      if (this.held) {
        this.held = false
        this.released = true
        this.settled = 0
        d.eq_active[this.weld] = 0
      }
    } else if (action === 'close' && !this.closed) {
      this.closed = true
      d.ctrl[this.servos[5]] = -.12
      if (!this.near()) return
      const r = vec(d.xmat, this.grip, 9)
      const p = diff(vec(d.xpos, this.brick), vec(d.xpos, this.grip))
      const [w,x,y,z] = vec(d.xquat, this.grip, 4)
      const [a,b,c,f] = vec(d.xquat, this.brick, 4)
      m.eq_data.set([0,1,2].map(i => r[i]*p[0]+r[3+i]*p[1]+r[6+i]*p[2]), 11*this.weld+3)
      m.eq_data.set([w*a+x*b+y*c+z*f, w*b-x*a-y*f+z*c,
                     w*c+x*f-y*a-z*b, w*f-x*c+y*b-z*a], 11*this.weld+6)
      d.eq_active[this.weld] = 1
      this.held = this.picked = true
      this.released = false
      this.settled = 0
    }
  }

  inside() {
    const p = diff(vec(this.d.xpos, this.brick), vec(this.d.xpos, this.bin))
    const rotation = vec(this.d.xmat, this.brick, 9), size = vec(this.m.geom_size, this.shape)
    return this.bounds.every((bound, axis) =>
      Math.abs(p[axis]) + size.reduce((sum, s, j) => sum + s*Math.abs(rotation[3*axis+j]), 0) <= bound)
  }

  landed() {
    const contacts = this.d.contact
    try {
      for (let i = 0; i < contacts.size(); i++) {
        const contact = contacts.get(i)
        const a = contact.geom1, b = contact.geom2
        contact.delete()
        if ((a === this.shape && b === this.floor) || (b === this.shape && a === this.floor)) return true
      }
      return false
    } finally { contacts.delete() }
  }

  step({forward = 0, turn = 0, lift = 0, dy = 0, claw = null}) {
    if (this.won || this.seq >= MAX_FRAMES) throw new Error('This run has ended.')
    if (forward || turn || lift || dy) this.move({forward, turn, lift, dy})
    if (claw) this.claw(claw)
    this.integrate(this.substeps)
    const v = this.d.qvel.subarray(this.brickV, this.brickV+6)
    const atRest = this.released && this.inside() && Math.hypot(...v.subarray(0,3)) < .025 &&
                   Math.hypot(...v.subarray(3)) < .6 && this.landed()
    this.settled = atRest ? this.settled+1 : 0
    this.won = this.settled >= 6
    this.seq++
  }

  observation() {
    return {joints:this.qpos.map(i => this.d.qpos[i]), tip:[...vec(this.d.site_xpos, this.site)],
            brick:[...this.d.qpos.subarray(this.brickQ, this.brickQ+7)], held:this.held, closed:this.closed}
  }

  state() {
    const d = this.d
    return {geoms:this.visible.map(i => [...vec(d.geom_xpos, i), ...vec(d.geom_xmat, i, 9)]),
            camera:[...vec(d.cam_xpos, this.camera), ...vec(d.cam_xmat, this.camera, 9)],
            near:this.near(), closed:this.closed, held:this.held, picked:this.picked,
            inside:this.inside(), won:this.won, limited:this.limited}
  }
}
