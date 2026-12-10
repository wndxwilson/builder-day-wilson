"""Convert verified Brickshift episodes to a local LeRobot v3 dataset."""
from contextlib import ExitStack, closing
import gzip
import json
from itertools import chain
import math

import numpy as np

from sim.engine import HZ, JOINTS


TASK = 'Pick up the orange brick and place it in the bin.'
CAMERAS = {'observation.images.front': 'dataset_front', 'observation.images.handeye': 'fps_wrist'}
WIDTH, HEIGHT = 640, 480


def vector(values, size):
    array = np.asarray(values, dtype=np.float32)
    if array.shape != (size,) or not np.isfinite(array).all():
        raise ValueError(f'Expected {size} finite values.')
    return array


class EpisodeRenderer:
    def __init__(self):
        import mujoco
        from sim.engine import load_model

        self.mujoco = mujoco
        self.model = load_model(export_camera=True)
        self.data = mujoco.MjData(self.model)
        self.indices = [self.model.joint(name).qposadr[0] for name in JOINTS]
        try:
            self.renderer = mujoco.Renderer(self.model, height=HEIGHT, width=WIDTH)
        except RuntimeError as exc:
            raise SystemExit('MuJoCo could not open an OpenGL context. Use a graphics-enabled machine or --state-only.') from exc

    def close(self):
        self.renderer.close()

    def images(self, state, observation):
        self.data.qpos[self.indices] = state
        self.data.joint('brick_free').qpos[:] = vector(observation['brick'], 7)
        self.mujoco.mj_forward(self.model, self.data)
        images = {}
        for feature, camera in CAMERAS.items():
            self.renderer.update_scene(self.data, camera=camera)
            images[feature] = self.renderer.render()
        return images


def add_episode(dataset, record, renderer, fps=HZ):
    if (record['schema'] != 'brickshift.episode.v1' or record['success'] is not True
            or record['hz'] != fps or tuple(record['joints']) != JOINTS
            or record['angle_unit'] != 'rad' or not record['steps']):
        raise ValueError('Unsupported recording schema, sampling rate, joint order, or completion status.')

    # v1 stores each action with its resulting state. LeRobot needs the preceding state.
    observation = record['initial']
    for index, step in enumerate(record['steps']):
        if not math.isclose(step['t'], (index + 1) / fps, abs_tol=1e-6):
            raise ValueError(f'Unexpected timestamp for frame {index}.')
        state = vector(observation['joints'], len(JOINTS))
        frame = {'observation.state': state, 'action': vector(step['action'], len(JOINTS)), 'task': TASK}
        if renderer:
            frame.update(renderer.images(state, observation))
        dataset.add_frame(frame)
        observation = step['observation']
    vector(observation['joints'], len(JOINTS))
    dataset.save_episode(parallel_encoding=False)


def export(store, output, repo_id, *, cameras, fps=HZ):
    from lerobot.datasets.lerobot_dataset import LeRobotDataset

    joint_feature = {'dtype': 'float32', 'shape': (len(JOINTS),), 'names': [f'{joint}.pos' for joint in JOINTS]}
    features = {'observation.state': joint_feature, 'action': joint_feature}
    if cameras:
        features.update({key: {'dtype': 'video', 'shape': (HEIGHT, WIDTH, 3),
                               'names': ['height', 'width', 'channels']} for key in CAMERAS})

    with ExitStack() as stack:
        rows = stack.enter_context(closing(store.recordings()))
        matching = (row for row in rows if json.loads(gzip.decompress(row['payload'])).get('hz') == fps)
        first = next(matching, None)
        if first is None:
            raise SystemExit('No verified runs at the selected frame rate are available to export.')
        renderer = stack.enter_context(closing(EpisodeRenderer())) if cameras else None
        dataset = LeRobotDataset.create(repo_id=repo_id, fps=fps, features=features, root=output,
                                        robot_type='so101_sim', use_videos=cameras, video_backend='pyav',
                                        vcodec='h264')
        index_file = stack.enter_context((output / 'brickshift_episodes.jsonl').open('w', encoding='utf-8'))
        for index, row in enumerate(chain((first,), matching)):
            record = json.loads(gzip.decompress(row['payload']))
            try:
                add_episode(dataset, record, renderer, fps)
            except (ValueError, TypeError, KeyError) as exc:
                raise ValueError(f"Episode {row['id']} is invalid: {exc}") from exc
            index_file.write(json.dumps({
                'episode_index': index, 'run_id': row['id'], 'engine_version': record['engine_version'],
                'initial_brick_pose_wxyz': record['initial']['brick'], 'bin_xyz': record['bin_xyz'],
                'grasp': record['grasp'], 'success': True,
            }) + '\n')
        dataset.finalize()

    camera_notes = (
        'The front and wrist views are rendered offline from the recorded pre-action poses at 640 × 480. '
        'They use the Brickshift workcell model bundled with the exporter.'
        if cameras else 'This export contains joint positions and commanded targets.'
    )
    (output / 'README.md').write_text(
        '# Brickshift SO-101 simulation demonstrations\n\n'
        'MuJoCo pick-and-place demonstrations with proximity-assisted grasping. '
        f'The sampling rate is {fps} Hz of simulation time. Joint observations and position targets '
        'are in radians, including the gripper. Frame zero pairs the initial observation with the first command.\n\n'
        f'{camera_notes}\n\n'
        'The episode index file maps LeRobot episodes to verified Brickshift run IDs.\n',
        encoding='utf-8',
    )
