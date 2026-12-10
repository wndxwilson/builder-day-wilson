"""Bake a short, unscored control tutorial using the same MuJoCo world as the game."""
import gzip
import json
from pathlib import Path
from sim.engine import Simulation

world = Simulation()
frames = []
steps = [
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
for count, command, caption in steps:
    for _ in range(count):
        state = world.step({'dt':.04,**command})
        frames.append({'state':state,'caption':caption})
assert world.won, 'The built-in tutorial must complete a real placement'
target = Path(__file__).resolve().parents[1]/'web/tutorial.json.gz'
target.write_bytes(gzip.compress(json.dumps(frames,separators=(',',':')).encode(),compresslevel=9,mtime=0))
