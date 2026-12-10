"""Native MuJoCo FPS task. Distances are meters, angles are radians, world Z is up."""
import base64
from pathlib import Path
import math
from threading import Lock
from weakref import WeakValueDictionary

import mujoco as mj
import numpy as np

ARM = ('shoulder_pan', 'shoulder_lift', 'elbow_flex', 'wrist_flex', 'wrist_roll')
JOINTS = (*ARM, 'gripper')
HZ = 25
# Wrist roll stays sideways while the operator controls wrist flex.
HOME = np.array([-.18792114, -1.07805730, 1.15505842, .90299078, math.pi / 2])
REACH_SPEED = .10  # m/s in the shoulder/elbow plane
PAN_SPEED = 1.0    # rad/s
WRIST_SENSITIVITY = .0026  # rad per vertical mouse unit
SCENE = Path(__file__).with_name('scene.xml')
_models = WeakValueDictionary()
_physics_lock = Lock()


def _runtime_model():
    with _physics_lock:
        model = _models.get(SCENE)
        if model is None:
            model = load_model()
            _models[SCENE] = model
        return model


def model_spec(*, export_camera=False):
    spec = mj.MjSpec.from_file(str(SCENE))
    grip = spec.body('gripper')
    grip.add_site(name='fps_tip', pos=[0.008, 0, -0.088], size=[0.002, 0, 0], group=4)
    # Mount the camera a quarter turn around the claw to keep the tabletop upright.
    eye = np.array([.020, -.060, .030])
    z_axis = eye - [.008, 0, -.088]
    z_axis /= np.linalg.norm(z_axis)
    right = np.cross([0., -1., 0.], z_axis)
    right /= np.linalg.norm(right)
    grip.add_camera(name='fps_wrist', pos=eye, xyaxes=np.r_[right, np.cross(z_axis, right)], fovy=66)
    if export_camera:
        eye = np.array([.37, -.54, .315])
        z_axis = eye - [.114, 0, .086]
        z_axis /= np.linalg.norm(z_axis)
        right = np.cross([0., 0., 1.], z_axis)
        right /= np.linalg.norm(right)
        spec.worldbody.add_camera(name='dataset_front', pos=eye,
                                  xyaxes=np.r_[right, np.cross(z_axis, right)], fovy=33)
    # The manufacturer's convex jaw hulls fill the gap. Give the fingers separate contact pads.
    for body, mesh, pos, size in (
        (grip, 'wrist_roll_follower_so101_v1', [-0.0155, 0, -0.082], [0.0065, 0.008, 0.022]),
        (spec.body('moving_jaw_so101_v1'), 'moving_jaw_so101_v1', [-0.001, -0.055, 0.019], [0.007, 0.027, 0.008]),
    ):
        for g in body.geoms:
            if g.group == 3 and g.meshname == mesh:
                g.contype = 0
                g.conaffinity = 0
        body.add_geom(type=mj.mjtGeom.mjGEOM_BOX, pos=pos, size=size, group=3,
                      mass=0.001, friction=[1.5, 0.01, 0.001])
    return spec


def load_model(*, export_camera=False):
    return model_spec(export_camera=export_camera).compile()


class Simulation:
    def __init__(self, offset=(0., 0.), *, model=None):
        self.m = model if model is not None else _runtime_model()
        self.d = mj.MjData(self.m)
        self.work = mj.MjData(self.m)
        self.site = self.m.site('fps_tip').id
        self.qa = np.array([self.m.joint(n).qposadr[0] for n in ARM])
        self.qindices = [*self.qa, self.m.joint('gripper').qposadr[0]]
        self.dofs = np.array([self.m.joint(n).dofadr[0] for n in ARM])
        self.aids = [self.m.actuator(n).id for n in ARM]
        joints = np.array([self.m.joint(n).range for n in ARM])
        servos = self.m.actuator_ctrlrange[self.aids]
        self.lo = np.maximum(joints[:, 0], servos[:, 0])
        self.hi = np.minimum(joints[:, 1], servos[:, 1])
        self.lift_joint = self.m.joint('shoulder_lift').id
        self.jaw = self.m.actuator('gripper').id
        self.grip = self.m.body('gripper').id
        self.brick = self.m.body('brick').id
        self.bin = self.m.body('bin').id
        self.weld = self.m.equality('assist').id
        self.grasp_pose = np.empty(7)
        self.visible = [i for i in range(self.m.ngeom) if self.m.geom_group[i] in (0, 2)]
        self.reset(offset)

    def reset(self, offset=(0., 0.)):
        mj.mj_resetData(self.m, self.d)
        start = self.m.joint('brick_free').qposadr[0]
        self.d.qpos[start:start+2] += offset
        self.target = HOME.copy()
        self.d.qpos[self.qa] = self.target
        self.d.qpos[self.m.joint('gripper').qposadr[0]] = 1.
        self.d.ctrl[self.jaw] = 1.
        self.d.ctrl[self.aids] = self.target
        self._integrate(180)
        self.rest_time = 0.
        self.ever_held = False
        self.closed = self.held = self.released = self.won = False
        self.limited = False
        self.message = 'Reach over the brick with W, then lower with E.'
        self.remainder = 0.

    def tip_at(self, q):
        self.work.qpos[self.qa] = q
        mj.mj_kinematics(self.m, self.work)
        return self.work.site_xpos[self.site].copy()

    def translate(self, q, reach, lift, dt):
        """Solve horizontal reach and world height using only shoulder lift and elbow flex."""
        start = self.tip_at(q)
        normal = self.work.xaxis[self.lift_joint]
        plane = np.array([[normal[1], -normal[0], 0.], [0., 0., 1.]])
        delta = np.array([reach, lift]) * (REACH_SPEED * dt / max(1., math.hypot(reach, lift)))
        goal = plane @ start + delta
        jpos = np.empty((3, self.m.nv))
        candidate = q.copy()
        for _ in range(12):
            error = goal - plane @ self.tip_at(candidate)
            if np.linalg.norm(error) < 2e-6:
                return candidate
            mj.mj_comPos(self.m, self.work)
            mj.mj_jacSite(self.m, self.work, jpos, None, self.site)
            j = plane @ jpos[:, self.dofs[1:3]]
            change = j.T @ np.linalg.solve(j @ j.T + 1e-7 * np.eye(2), error)
            candidate[1:3] = np.clip(candidate[1:3] + np.clip(change, -.12, .12),
                                     self.lo[1:3], self.hi[1:3])
        return None

    def move(self, reach, turn, lift, wrist_dy, dt):
        requested = self.target.copy()
        requested[0] += turn * PAN_SPEED * dt
        requested[3] += wrist_dy * WRIST_SENSITIVITY
        q = np.clip(requested, self.lo, self.hi)
        self.limited = bool(np.any(q != requested))
        if reach or lift:
            translated = self.translate(q, reach, lift, dt)
            if translated is None:
                self.limited = True
            else:
                q = translated

        if self.tip_at(q)[2] >= .009:
            self.target = q
            self.d.ctrl[self.aids] = q
        else:
            self.limited = True
        if self.limited:
            self.message = 'Motion limit. Reverse that input or press Q to lift.'
        elif self.held:
            self.message = 'Q lifts the brick. Turn toward the box with A or D.'
        elif self.closed:
            self.message = 'Right-click to reopen the claw.'
        else:
            self.message = 'Line up above the brick, then lower with E.'

    def claw(self, action):
        if action == 'close' and not self.closed:
            self.closed = True
            self.d.ctrl[self.jaw] = -.12
            if self.near():
                g, b = self.grip, self.brick
                self.grasp_pose[:3] = self.d.xmat[g].reshape(3, 3).T @ (self.d.xpos[b] - self.d.xpos[g])
                inv = np.empty(4)
                mj.mju_negQuat(inv, self.d.xquat[g])
                mj.mju_mulQuat(self.grasp_pose[3:], inv, self.d.xquat[b])
                self.d.eq_active[self.weld] = 1
                self.rest_time = 0.
                self.ever_held = True
                self.held, self.released = True, False
                self.message = 'Brick held. Press Q to lift clear of the table.'
            else:
                self.message = 'Empty claw. Right-click to reopen and move closer.'
        elif action == 'open':
            self.closed = False
            self.d.ctrl[self.jaw] = 1.
            if self.held:
                self.held, self.released = False, True
                self.rest_time = 0.
                self.d.eq_active[self.weld] = 0
                self.message = 'Brick released.'
            else:
                self.message = 'Approach the brick with the open claw.'

    def near(self):
        return np.linalg.norm(self.d.site_xpos[self.site] - self.d.xpos[self.brick]) < .021

    def footprint_inside(self):
        extent = abs(self.d.xmat[self.brick].reshape(3, 3)) @ self.m.geom('brick_shape').size
        p = self.d.xpos[self.brick] - self.d.xpos[self.bin]
        far, left = self.m.geom('bin_far'), self.m.geom('bin_left')
        bounds = [far.pos[0] - far.size[0], left.pos[1] - left.size[1]]
        return bool(np.all(abs(p[:2]) + extent[:2] <= bounds))

    def _integrate(self, n):
        # MuJoCo reads the weld pose from the shared model during both calls.
        with _physics_lock:
            if self.d.eq_active[self.weld]:
                self.m.eq_data[self.weld, 3:10] = self.grasp_pose
            mj.mj_step(self.m, self.d, nstep=n)
            mj.mj_forward(self.m, self.d)

    def advance(self, dt):
        self.remainder += dt
        n = int((self.remainder + 1e-10) / self.m.opt.timestep)
        if n:
            self.remainder -= n * self.m.opt.timestep
            self._integrate(n)
        if self.released and not self.won and self.footprint_inside():
            brick, floor = self.m.geom('brick_shape').id, self.m.geom('bin_floor').id
            landed = any({c.geom1, c.geom2} == {brick, floor} for c in self.d.contact)
            speed = self.d.joint('brick_free').qvel
            self.rest_time = self.rest_time + dt if landed and np.linalg.norm(speed[:3]) < .025 and np.linalg.norm(speed[3:]) < .6 else 0.
            if self.rest_time >= .24:
                self.won = True
                self.message = 'Brick released into the box.'
        else:
            self.rest_time = 0.

    def step(self, command):
        if command.get('reset'):
            self.reset()
            return self.state()
        dt = float(np.clip(command.get('dt', 1/30), 0, .05))
        if not self.won:
            if command.get('stop'):
                self.target[:4] = np.clip(self.d.qpos[self.qa[:4]], self.lo[:4], self.hi[:4])
                self.d.ctrl[self.aids] = self.target
                self.d.qvel[self.dofs] = 0.
            else:
                reach, turn, lift = (np.clip(command.get(k, 0), -1, 1) for k in ('forward', 'turn', 'lift'))
                wrist_dy = np.clip(command.get('dy', 0), -800, 800)
                if reach or turn or lift or wrist_dy:
                    self.move(reach, turn, lift, wrist_dy, dt)
                if command.get('claw'):
                    self.claw(command['claw'])
        self.advance(dt)
        return self.state()

    def state(self):
        transforms = np.column_stack([self.d.geom_xpos[self.visible], self.d.geom_xmat[self.visible]])
        return dict(geoms=transforms.round(7).tolist(), tip=self.d.site_xpos[self.site].tolist(),
                    camera=np.r_[self.d.cam_xpos[0], self.d.cam_xmat[0]].round(7).tolist(), near=bool(self.near()), closed=self.closed,
                    held=self.held, picked=self.ever_held, inside=self.footprint_inside(), won=self.won, limited=self.limited, message=self.message)

    def geometry(self):
        def packed(a, typ):
            return base64.b64encode(a.astype(typ).tobytes()).decode('ascii')
        m = self.m
        meshes = []
        for i in range(m.nmesh):
            v, f = m.mesh_vertadr[i], m.mesh_faceadr[i]
            meshes.append(dict(vertices=packed(m.mesh_vert[v:v+m.mesh_vertnum[i]], '<f4'),
                               faces=packed(m.mesh_face[f:f+m.mesh_facenum[i]], '<u4')))
        geoms = []
        for i in self.visible:
            mat = m.geom_matid[i]
            color = m.mat_rgba[mat] if mat >= 0 else m.geom_rgba[i]
            geoms.append(dict(name=m.geom(i).name or '', kind=int(m.geom_type[i]), mesh=int(m.geom_dataid[i]), size=m.geom_size[i].tolist(), color=color[:3].tolist()))
        return dict(meshes=meshes, geoms=geoms, version=mj.__version__)
