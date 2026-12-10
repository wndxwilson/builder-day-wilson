from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import unittest

import numpy as np

from scripts.tutorial import STEPS
from sim.engine import HZ, Simulation


class SimultaneousPlacements(unittest.TestCase):
    def test_shared_model_matches_solo_placements(self):
        def play(world, barrier=None):
            poses = []
            for count, command, _ in STEPS:
                for _ in range(count):
                    if barrier is not None:
                        barrier.wait(timeout=5)
                    world.step({**command, 'dt': 1 / HZ})
                    poses.append(world.d.qpos.copy())
            self.assertTrue(world.won)
            return poses

        offsets = [(0., 0.), (.002, .003)]
        solo = [play(Simulation(offset)) for offset in offsets]
        first, second = (Simulation(offset) for offset in offsets)
        self.assertIs(first.m, second.m)
        with ThreadPoolExecutor(2) as pool:
            barrier = Barrier(2)
            games = [pool.submit(play, world, barrier) for world in (first, second)]
            for expected, game in zip(solo, games):
                np.testing.assert_array_equal(expected, game.result())
