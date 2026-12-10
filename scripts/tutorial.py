"""Bake a short, unscored control tutorial using the same MuJoCo world as the game."""
import gzip
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.browser_scene import build_scene
from sim.engine import HZ, Simulation, load_model

ASSETS = Path(__file__).resolve().parents[1] / 'web/assets'

STEPS = [
    (12, {}, 'Start above the table with the jaws open.'),
    (9, {'forward':1}, 'Hold W to reach toward the brick.'),
    (12, {'lift':-1}, 'Lower with E until the brick is within reach.'),
    (8, {}, 'Line up the open jaws.'),
    (1, {'claw':'close'}, 'Left-click to close the gripper.'),
    (12, {}, 'The closed gripper holds the brick.'),
    (17, {'lift':1}, 'Hold Q to lift above the rim.'),
    (5, {'forward':-1}, 'Retract slightly with S.'),
    (15, {'turn':1}, 'Turn right with D until you are above the bin.'),
    (8, {'lift':-1}, 'Lower the brick into the blue bin.'),
    (8, {}, 'Wait until the brick is over the opening.'),
    (1, {'claw':'open'}, 'Right-click to open the jaws.'),
    (24, {'lift':1}, 'Lift clear and let the brick settle.'),
]


def main():
    world = Simulation(model=load_model())
    preview = {'model': world.geometry(), 'state': world.state()}
    ASSETS.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=ASSETS) as temp:
        staged = Path(temp)
        (staged / 'browser.xml').write_text(build_scene())
        frames = []
        for count, command, caption in STEPS:
            for _ in range(count):
                state = world.step({**command, 'dt': 1 / HZ})
                frames.append({'state': state, 'caption': caption})
        if not world.won:
            raise RuntimeError('The built-in tutorial must complete a real placement')
        for name, value in [('model.json.gz', preview), ('tutorial.json.gz', frames)]:
            with (staged / name).open('wb') as file:
                with gzip.GzipFile(filename='', fileobj=file, mode='wb', compresslevel=6, mtime=0) as output:
                    output.write(json.dumps(value, separators=(',', ':')).encode())
        for path in staged.iterdir():
            path.replace(ASSETS / path.name)


if __name__ == '__main__':
    main()
