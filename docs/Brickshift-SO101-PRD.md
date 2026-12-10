# Brickshift SO-101 data collection challenge

**Product requirements document**  
MVP draft v0.1, 10 December 2026

Players use a keyboard and mouse to operate a simulated SO-101 arm, pick up an orange brick, and place it in a bin. Each accepted recording gives the player one point and contributes one demonstration to a Hugging Face LeRobot dataset. The player with the most accepted demonstrations leads.

## 1. Users and scope

| User | What they need |
| --- | --- |
| First-time player | Learn the controls in the browser and complete a placement without robotics experience. |
| Returning contributor | Start the next run quickly, see whether a submission counted, and compare their total with other players. |
| Dataset maintainer | Export accepted runs in a consistent format and replay both camera views alongside the actions that produced them. |

The MVP covers one desktop-browser challenge, one arm, one brick, one bin, and an all-time leaderboard. The initial brick position varies within a tested, reachable area. Physical hardware, model training, and payouts are outside this release.

**Starting point.** The current Python prototype steps a native MuJoCo simulation, detects successful placements, and automatically saves 25 Hz trajectories as compressed JSON in SQLite. It already ranks operators by saved episodes. The MVP adds Supabase accounts and storage, explicit submission, synchronized camera recordings, and a LeRobot v3 export. Existing runs keep their original rate and provenance. Only recordings meeting the new contract enter the MVP dataset and standings.

## 2. Player journey

| Stage | Player experience | Acceptance criterion |
| --- | --- | --- |
| Enter | See the task, the one-point rule, and current standings. Sign in with Google and choose a public handle. | Visitors can read the board. Signing back in restores the same handle and contribution total. |
| Learn | A skippable, replayable overlay animates the next control. Practice reaching, tilting the wrist, gripping, and releasing. | Each prompt advances after the corresponding action. Practice runs earn zero points. |
| Record | Select **Start run**. A recording indicator stays visible while the player moves the brick. | Each attempt starts with a new run ID. Reset discards the current attempt. Instruction overlays stay out of recorded camera frames. |
| Finish | The simulator detects a successful release and offers **Submit run** and **Discard**. | Success requires a previously grasped brick to be released inside the bin, with its footprint inside and contact with the bin floor. An empty claw or a brick held above the bin cannot finish a run. |
| Submit and repeat | Show **Checking recording**, followed by the result. An accepted run displays **+1 demonstration**, the updated total and rank, and **Play again**. | A refresh or retry shows the same submission outcome. A rejected run shows the reason and offers a fresh attempt. |

### Controls

| Input | Effect |
| --- | --- |
| W / S | Extend / retract the arm in the shoulder–elbow plane. |
| A / D | Turn the base left / right. |
| Q / E | Raise / lower the gripper using coordinated shoulder and elbow movement. |
| Mouse up / down | Tilt the wrist up / down. Sideways mouse movement has no effect. Wrist roll stays sideways by default. |
| Left / right click | Close / open the gripper. |

Keep the industrial workcell readable during play. Show the task, recording status, and immediate control hint. Pause input on focus loss and require an explicit resume so returning to the tab cannot move the arm unexpectedly.

## 3. Recording contract

Capture 30 samples per second of simulation time and two 640 × 480 RGB views. Use the same instruction for each episode, “Pick up the orange brick and place it in the bin.” A real SO-101 dataset provides a reference for the six joint features and front and wrist views. [SO-101 reference dataset](https://huggingface.co/datasets/Twu31/so101_hand_blue_napkin)

| LeRobot feature | Required content |
| --- | --- |
| `observation.state` | Six measured joint positions, float32, immediately before the action. |
| `action` | Six commanded position targets, float32, after input mapping and motion limits, for the same control interval. |
| `observation.images.front` | Clean fixed bench-camera view at the observation timestamp. |
| `observation.images.handeye` | Clean wrist-camera view at the same timestamp. Switching the player’s view preserves both recording perspectives. |
| Timing and identity | Episode-relative `timestamp` starts at zero. LeRobot frame, episode, global, and task indices identify every sample. The submission ID remains stable across export retries. |

Joint order for both vectors is `shoulder_pan.pos`, `shoulder_lift.pos`, `elbow_flex.pos`, `wrist_flex.pos`, `wrist_roll.pos`, `gripper.pos`. All six use MuJoCo hinge radians, including the gripper. Preserve the fixed wrist-roll target and its measured position. Record simulator and scene versions, initial brick pose, camera configuration, and the proximity-assisted grasp setting. Document these conventions in the dataset card so a consumer can distinguish the simulation from physical-arm data.

Capture state and both images at tick *t*, associate the targets applied for the next interval, then advance physics. Each accepted episode has one image in each stream per state/action row. Keep the terminal success result as episode metadata. The prototype currently stores each action next to the resulting post-step observation, so the new recorder must explicitly align the pre-action sample.

## 4. Submission and leaderboard

| Component | Responsibility |
| --- | --- |
| Supabase Auth | Authenticate contributors. Use the account ID for ownership and the handle for public attribution. [Social Auth](https://supabase.com/library/docs/nextjs/social-auth) |
| MuJoCo service | Own the run ID, physics state, and placement verdict. Capture the authoritative action and state sequence. |
| Supabase Storage | Keep camera and trajectory files in a private bucket. Restrict access by owner and service role. Support resumable transfers for larger recordings. [Storage access control](https://supabase.com/docs/guides/storage/security/access-control) · [Resumable uploads](https://supabase.com/docs/guides/storage/uploads/resumable-uploads) |
| Supabase Postgres | Track run ID, owner, task/scene version, status, frame count, duration, artifact paths, and rejection reason. The server alone can mark a submission accepted. |
| Python export worker | Build a versioned dataset from accepted run IDs with the LeRobot writer. Write Parquet frame data, per-camera MP4 shards, and task, episode, and normalization metadata. [LeRobotDataset v3](https://huggingface.co/docs/lerobot/lerobot-dataset-v3) |

**Scoring.** Count distinct accepted run IDs per player. Equal counts share rank. List tied handles alphabetically for stable display. Show accepted demonstrations and recorded minutes, calculated from accepted frames and their sampling rate. A first-time player sees zero contributions. The public board shows the top 50, and a signed-in player can see their own standing even below that cutoff.

**Validation and recovery.** A completed run waits for the player to submit. It remains pending while files upload or validation runs. Accept only when the authoritative success event exists, both videos decode, and frame counts, timestamps, joint dimensions, and finite values pass checks. An interrupted transfer can resume under the same run ID. An incomplete upload earns zero points. The acceptance transition is atomic and retry-safe. A delayed dataset export can be retried independently of scoring.

**Contributor visibility.** Before submission, explain that accepted simulation recordings may be distributed as a training dataset. Public standings show handles and contribution totals. Keep account emails, authentication identifiers, and session details out of the dataset export.

## 5. MVP release checks

| Scenario | Pass condition |
| --- | --- |
| First-time usability | At least four of five first-time desktop players finish and submit one run within five minutes without facilitator input in the proposed pilot. |
| Valid placement | One physical placement, two aligned camera streams, and a complete trajectory produce one accepted run and one point. |
| Interruption or duplicate submit | Disconnect during upload, refresh, then submit twice. The run recovers under the original ID and appears once on the board. |
| Invalid recording | A failed placement, missing camera frame, or malformed action receives zero points and stays out of the export. |
| Tied players | Two contributors with equal accepted counts share rank. A subsequent accepted run updates their ordering. |
| Training-data compatibility | Export two accepted episodes of different lengths. Open with the pinned Python LeRobotDataset reader, decode both camera streams at the first and last frame of each episode, and verify action/state alignment and episode boundaries. |

**Pilot measures.** Track first-run completion, median time to first accepted submission, accepted demonstrations per contributor, and rejection counts by reason. These measures distinguish a control problem from a recording or upload problem.

**Release decisions.** The proposed defaults are an all-time board and a 30 Hz, two-camera profile. Confirm the recording profile under event load before opening collection. Choose the Hugging Face repository, dataset license, and public release visibility before publishing the first version.
