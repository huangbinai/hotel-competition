# Hotel Bot V2 Architecture Blueprint

> M13.5 onsite snapshot is preserved at Git tag `v1-m13.5-baseline` (commit `550f970`).
> V2 is a clean **1 cross-platform single process + 1 ultra-thin HDU bridge**.

## 1. Topology

```mermaid
flowchart LR
    Guest["Guest Voice / Dashboard / Tablet"] --> App["hotel_bot (Single Process :8080)"]
    subgraph App
        SPA["Zero-Login Vue 3 Dashboard (frontend/dist)"]
        Knowledge["Generated hotel_knowledge.md"] --> Fast["Fast Channel (FAQ index + routing rules)"]
        Knowledge --> Slow
        Slow["Slow Channel (Ark LLM + Prefix Cache + Tools)"]
        Safety["RobotService Safety Interlocks + motion_paused"]
        PMS["Full-hotel PMS demo (225 rooms) + editable consumables catalog and staff work orders"]
        WF["Workflows (Program Studio, Live Director, Schedules, Check-in Companion)"]
        DB[("Robot runtime SQLite (WAL)")]
        PMS --> Ledger[("pms-demo-225.sqlite3 (WAL)")]
        Logs["Redacted Ring-Buffer + File Logs"]
    end
    App -->|"HTTP /api/v1/* (127.0.0.1 or LAN)"| Bridge["hdu_bridge (ARM64 HDU :18739)"]
    Bridge --> ROS["ROS 2 / AimDK / PNC / SkillPilot / Head Screen"]
```

- **PC Dev Mode**: Run `start.cmd --mock --no-voice` (or omit `--mock` to connect to `ROBOT_BRIDGE_URL`). Zero login wall, open `http://127.0.0.1:8080/`.
- **HDU Standalone Mode**: Deploy with `hdu_bridge/deploy_hdu.py --host a3u-hotel deploy` into `~/hotel-bot-v2/` using user-level systemd (`hotel-hdu-bridge.service` + `hotel-bot.service`, `Restart=always`, enabled on boot). Zero laptop required, zero edits to HDU system Python or OS config.

## 2. Dual-Channel Voice AI

1. The [knowledge build](HOTEL-KNOWLEDGE.md) reads the competition workbook and two Word documents in `reference/`. Both channels use the same generated `config/hotel_knowledge.md`. Source discrepancies are recorded separately.
2. The voice path masks explicit identifiers and normalizes local names using `config/asr_corrections.json`. Emergency instructions take precedence over ordinary FAQs and pending guide offers.
3. The fast channel checks whole questions and reviewed variants against the 85 FAQ rows. It clarifies generic venues, respects stated floors, and permits single-use guide confirmations for 20 seconds. `config/pois.json` describes operational stops. Only confirmed 1F guest targets are eligible.
4. The slow channel uses a stable system prefix with the complete corpus for compound questions, recommendations and follow-ups. History expires after more than 90 seconds of inactivity. The four native tools are `guide_to`, `perform_gesture`, `trigger_ota` and `escalate_staff`. A request for a lobby tour or several destinations prompts a question about which destination to visit first. The engine rejects retired tour calls and multiple navigation commands before any motion.
5. Dining guidance keeps the guest's destination separate from the physical stop. The fast channel resolves the venue against the generated corpus. `RobotService` stops at the existing 1F elevator corridor entrance and points forward. For upstairs venues, the arrival message gives the turn and elevator floor. For `lobby_bar`, it directs guests to walk down the corridor and look to their left. This on-site instruction applies only while FAQ 063 places the bar on 1F. No new pose is required.
6. [Navigation waits and operator acceptance](NAVIGATION-WAIT.md) use local commands for stop, pause, resume and cancellation. “停止” and “别走了” end the trip in place after verified braking. A temporary pause or bare cancellation preserves the route. Only the current voice session and hold can authorize a local, explicit change to one named destination. Resume and redirection share one preflight and submission path. A confirmed voice wait ends in place at the earlier of 90 seconds of inactivity or 180 seconds from the first pause. The timer cannot move the robot, release an unconfirmed brake or clear a staff hold. Dashboard takeover retires the voice grant. `RETURN_PAUSED` remains a separate timed stop for ordinary questions on an empty return.
7. Voice brakes bypass the normal conversation queue. A per-stop completion supplies the final result even when a late navigation receipt arrives after the initial response. SDK output is serialized separately from motion control. Incomplete transcripts can only request a safe stop or help. No streaming early-stop mode is enabled.
8. Niandai Hall uses the logical destination `niandai` and the existing 1F `restroom` stop. FAQ 065 supplies the floor. An explicit guide request preserves `niandai` through waits. On arrival the robot points forward and tells guests to walk straight, then turn right at the end of the hallway. The two destinations keep separate arrival messages.
9. The Hecheng Reception Room (`hecheng`, FAQ 066) has a dedicated 1F hallway entrance. The private binding and PNC payload must agree on the hotel map and native point 21. Only after arrival does the robot point left and give the walking directions. Generic reception room requests require clarification.

## 3. Always-On Safety Invariants

Every physical motion checks in strict order:
1. `state.motion_paused` → deny (`MOTION_PAUSED`). Never blocks TTS, cancel, or stop.
2. `telemetry.estop` → deny (`ESTOP_ACTIVE`).
3. `telemetry.charging` → deny (`ROBOT_CHARGING`).
4. Require confirmed localization and `telemetry.pose.floor == "1F"`. A missing floor denies motion with `FLOOR_UNCONFIRMED`. Other floors deny motion with `NON_1F_FLOOR`. A known low battery also blocks motion.
5. Require valid clearance of at least 2.0 m for every program or manual action, including pointing gestures. Only automatic `.mcap` gestures on arrival during navigation use the 0.5 m threshold.

The service retains ownership during `GUEST_STOPPING` and `STOP_UNCONFIRMED`. The HDU bridge reports `pnc_pending`, the active navigation and action IDs, and a clock comparable with the wheel acquisition timestamp. A confirmed brake needs a stationary sample acquired after the cancellation and any outstanding submission, within the original 500 ms freshness window. The default confirmation budget is 3 seconds with 0.2-second polling. A lost movement receipt triggers reconciliation, never blind redispatch. Moves from the dashboard require a fresh single-use view from `GET /api/state`. WebSocket notifications and summary data cannot authorize motion. Update the service, bridge and dashboard together.

## 4. Directory Layout

- `src/hotel_bot/` — Unified Python package (config, logging, SQLite, state, robot service, dual-channel dialogue + `volc_asr.py`, native PMS, workflows, FastAPI web/WS).
- `reference/` — Original competition materials used by `tools/build_hotel_knowledge.py` at build time.
- `config/` — Runtime configuration and generated corpus (`pois.json`, `fast_intents.yaml`, `prompts.yaml`, `hotel_knowledge.md`, `asr_corrections.json`).
- `frontend/` — Single zero-login Vue 3 + Tailwind Vite app (5 views: Dashboard, Dispatch/Check-in/Head-Screen/Whitelist, Programs/Dances/Gestures, Native PMS, Dialogue Lab & Live Logs).
- `hdu_bridge/` — ARM64 HDU bridge, `ros_rpc.py`, `hfa_face.py`, `resource_map.json`, `map_manager.py`, `package_bridge.py`, and `deploy_hdu.py`.
- `tests/` — Offline tests plus an explicit, real-clock, loopback rehearsal in `acceptance_p2_wedding.py`.

## 5. Program Studio and Live Director

`WorkflowManager` hosts `ProgramManager` in the V2 process. `src/hotel_bot/programs/` compiles legacy and new steps, estimates durations, tracks revisions and schedules, and coordinates one immutable show snapshot at a time. The same compiler drives editor validation and browser-only rehearsal. The rehearsal does not start a workflow or acquire the robot.

An AI request reuses the configured slow channel without device tools. A validated draft stays pending until the operator previews and confirms that revision. A physical performance with movement requires separate supervision. Each recurring occurrence requires a new confirmation within ten minutes of its start. The scheduler claims each occurrence in SQLite before dispatch and never preempts an occupied robot.

The editor renders three tracks for the head display, TTS and motion. Each ordinary track can use `time` (the default cue clock), `speech_start`, `speech_end` or `motion_end` in its `*_trigger` field. The `*_delay_sec` value is relative to that event and defaults to zero. The compiler rejects missing sources, self-references and cycles. It derives `speech_sec`, `motion_sec` and the estimated end of the longest chain for scheduling. The editor and local rehearsal share the projected timeline. Photo cues own their prompt, countdown and pose timing.

`RobotPreview.vue` loads a simplified A3 Ultra T3D0 GLB and three.js on demand. `tools/build_robot_preview.py` converts the matching upstream URDF and visual meshes plus five selected MCAP recordings offline. The upstream revision and license ship under `frontend/public/robot-preview/`. The dashboard interpolates upper-body samples across the estimated cue duration, with illustrative joint poses for actions without recordings. No preview angles reach a controller. The display video serves both the enlarged view and the face texture. The 20 silent hotel videos under `preview-media/` are separate from the bridge's ten countdown resources under `program-media/`. Browser speech uses only local voices. Full-line audition leaves the timeline paused. The browser never calls the physical speech API for a preview.

Playback timestamps the first playing status for the current speech command. Queued and accepted states do not release followers. A short utterance can report completion without an intermediate playing status, in which case both events use the completion time. End events require success. A fresh playback instance owns each attempt and rechecks safety before a delayed motion. In static mode, direct followers of a removed motion use their configured delay from cue start. Other links remain intact.

The default display stays active until replacement or show cleanup. Trimming a display sets `screen_end` to `timed` and `duration_sec` to the explicit display length. Timing starts at display acceptance. A theme-to-expression cut is relative to that start and leaves at least one second for the expression. The end event clears only the program's display slot, even while speech or motion continues. No display timer can shorten another track.

The director controls a specific owner and step version. Speech and motion use HDU completion receipts. The single head display accepts one clip at a time, with safety content taking priority over the show. Its acknowledgement confirms acceptance only. Clearance failure stops progression until the operator retries, skips, ends or chooses a motion-free remainder. See [operator guide](P2-OPERATIONS.md) and [acceptance record](P2-ACCEPTANCE.md).
