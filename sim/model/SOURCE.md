# SO-101 follower model

The unmodified `so101_new_calib.xml` and the 13 referenced STL files come from TheRobotStudio’s SO-ARM100 repository, `Simulation/SO101`. This copy came from the existing local so101-sim checkout. It uses the new-calibration convention with zero near the middle of each joint’s range. The repository license is included in LICENSE. [Upstream model](https://github.com/TheRobotStudio/SO-ARM100/tree/main/Simulation/SO101)

The practice scene adds a grasp site, a simulated wrist camera, separate finger contact pads, a table, a brick and a bin at load time. The gripper assist is a switchable MuJoCo weld. The robot model retains its upstream joint axes, ranges, link inertias, meshes and servo definitions.
