# HDU Live Bridge Internal Contract (`hdu_live_bridge` v1.0)

> **Scope**: M10 Module A live execution layer (`modules/module_a_nav/live/`).  
> **Boundary**: This internal contract defines the HTTP/JSON protocol between the Control PC (`.venv`, Hub outbound WSS client) and the lightweight zero-dependency HDU Bridge running on A3-Ultra HDU. The original `modules/module_a_nav/nanhu_nav/` package (`da2df29`, including `hdu/{readonly,mapdesk,trial}/SHA256SUMS`) remains **100% untouched**.

---

## 1. Two-Tier Live Architecture

- **Control PC (`.venv`)**: `modules/module_a_nav/live/`
  - Connects outbound WSS to Hub speaking [`contracts/robot_ws_protocol.md`](robot_ws_protocol.md) v1.0.
  - Runs `LiveController`, `NavExecutor`, and `AimdkActionDriver` (`ActionDriverProtocol`).
  - Talks to HDU Bridge strictly over loopback `http://127.0.0.1:18739` via SSH local port forwarding:
    ```bash
    ssh -N -L 127.0.0.1:18739:127.0.0.1:18739 a3u-test-robot
    ```
- **HDU Side (`/usr/bin/python3` 3.11 stdlib, zero third-party deps)**: `hdu_bridge.py` / `.pyz`
  - Binds strictly to `127.0.0.1:18739` (refuses non-loopback bind addresses).
  - Lazily loads optional ROS 2 (`rclpy`) / AimRT hooks when present on HDU; runs pure stdlib otherwise.
  - Proxies approved local AimDK / PNC / TTS / ResourceService HTTP JSON RPCs to the robot internal subnet (`10.42.10.x`).

### Known A3-Ultra V3.3 Internal RPC Endpoints (for Reference)

| Service | Host:Port | Notes |
| --- | --- | --- |
| TTS / AgentControl | `10.42.10.10:59301` | `TTSService/{PlayTTS,PlayMediaFile,GetAudioStatus,StopTTSTraceId}`, `AgentControlService/GetVoiceEnable` |
| ResourceService | `10.42.10.10:51049` | `ResourceService/GetResourceList` (`Codex-1` `hdu_probe` confirms exact types & IDs) |
| Mapping / Localization | `10.42.10.11:50807` | `MappingService/*`, `LocalizationService/*` |
| PNC Navigation | `10.42.10.11:53176` | `PlanningNaviToGoal`, `PlanningNaviToPose2D`, `ActionGetState`, `ActionPause`, `ActionResume`, `ActionCancel` |
| MotionControlAction | `10.42.10.12:56322` | `MotionControlActionService/GetAction`；`MotionControlMotionService/PlayMotion`（仅支持 9 个内置 `.npy` 动作） |
| MotionCommandService (SkillPilot `.mcap`) | `10.42.10.12:52893` | `MotionCommandService/SendMotionCommand`（播放白名单 `/agibot/data/resources/(default\|custom)/motion/.../*.mcap`；取消发 `cmd_pause=true, cmd_reset=true`） |
| HDS Alerts | `10.42.10.12:50587` | `HDSService/GetAlertList` |

> Expression, action, dance, and gesture execution RPC paths and resource IDs are to be verified read-only by `Codex-1` (`hdu_probe`) before wiring live hardware execution. Until verified, unmapped actions must fail explicitly (`RESOURCE_UNMAPPED`).

---

## 2. Mandatory Safety Invariants

1. **Loopback & Optional Token Auth**:
   - Bridge listens exclusively on `127.0.0.1:18739`.
   - When `HOTEL_HDU_BRIDGE_TOKEN` is configured, every endpoint except `GET /api/v1/health` requires header `X-Bridge-Token: <token>` (constant-time compare); missing or mismatched token returns HTTP `401` `{"ok": false, "error": "UNAUTHORIZED"}`.
2. **Motion Authorization Gate (Default Observe-Only)**:
   - HDU Bridge starts in `observe_only` mode by default unless explicitly launched with `--allow-motion`.
   - Control PC CLI requires `--allow-live-motion` for non-observe live mode.
   - When `allow_motion` is `false`, all motion/actuation endpoints (`POST /api/v1/pnc/navigate`, `POST /api/v1/pnc/control` except `cancel`, `POST /api/v1/aimdk/tts`, `POST /api/v1/aimdk/expression`, `POST /api/v1/aimdk/action`) return HTTP `403`:
     ```json
     {"ok": false, "error": "MOTION_NOT_AUTHORIZED"}
     ```
3. **5-Second Local Lease Watchdog**:
   - Control PC renews `POST /api/v1/lease` every `<= 1000 ms` with `ttl_ms` in `[1000, 5000]`.
   - If the active lease expires without renewal:
     - Cancel active PNC task (`ActionCancel`),
     - Stop active TTS (`StopTTSTraceId`),
     - Abort active expression/action/dance,
     - Latch `lease_expired = true`.
   - While `lease_expired` is `true`, new motion commands are rejected with HTTP `409` `{"ok": false, "error": "LEASE_EXPIRED"}` until a new session registers after stationary/safe check.
4. **Two-Tier Clearance Invariant**:
   - Clearance uses real sensor data from ROS 2 `LaserScan` or `PointCloud2` in the robot frame:
     - Exclude self-footprint radius `<= 0.35 m`.
     - Exclude ground/ceiling points outside the configured Z band (for `PointCloud2`).
     - Reject `NaN`/`Inf` and negative readings.
   - **Standard tier (`2.0 m`, default)**: strictly enforced for all `dance` routines and standard `action` / `checkin_gesture` commands.
   - **Arrival-gesture tier (`0.5 m`, `clearance_tier="arrival_gesture"`)**: permitted **only** for whitelisted SkillPilot `52893` `.mcap` directional gestures on `kind="action"` (URDF elbow-flex reach `0.55–0.68 m`) **and** for `kind="checkin_gesture"` (Yike kiosk companion); `dance` and non-`.mcap` `action` commands attempting `clearance_tier="arrival_gesture"` are rejected with HTTP `400 INVALID_REQUEST`. Full safety gates (`estop=false`, `charging=false`, `motion_free=true`, `stationary=true`, `alerts=[]`, `blockers=[]`) remain mandatory; if blocked before start, guidance skips the gesture silently and completes speech normally. During playback, an in-flight clearance block (`< 0.5 m`), stale/missing sensor (`CLEARANCE_UNAVAILABLE`), or motion timeout (`MOTION_TIMEOUT`) triggers a **soft interrupt** (sending stop/reset to free the `action` channel) **without** latching `estop_latched=true`, so arrival TTS, check-in companion flow, and auto-return remain unblocked. Standard `2.0 m` dances and motions retain strict `estop_latched=true` latching on hazard.
   - If sensor data is missing, stale (`age_ms > 500`), or has no valid readings, the bridge MUST return:
     ```json
     {
       "ok": true,
       "clearance_ok": false,
       "min_obstacle_m": null,
       "age_ms": null,
       "source": null,
       "reason": "CLEARANCE_UNAVAILABLE",
       "sample_count": 0
     }
     ```
   - Never fabricate a safe distance or silently bypass clearance checks.
   - If `Codex-1` (`hdu_probe`) confirms an existing `LaserScan` or `PointCloud2` topic on HDU, Wave 2 configures and enables it for `GET /api/v1/clearance` (unblocking `dance`); otherwise the endpoint remains fail-closed returning `CLEARANCE_UNAVAILABLE`.
5. **Hard Estop Latch & Verified Operator Unlock**:
   - `POST /api/v1/estop` immediately cancels active PNC, stops active TTS/actions, and latches `estop_latched = true`.
   - `POST /api/v1/estop/clear` allows explicit operator unlock only when `allow_motion=true`, no channel is active (`409 CHANNEL_BUSY`), and real hardware telemetry explicitly reports `estop=false` (rejects `409 HARDWARE_ESTOP_ACTIVE` if physical estop is pressed, `409 TELEMETRY_UNAVAILABLE` if unknown). On success, it clears software `_estop = false` and `_expired_session = None` so a fresh lease can be established.
6. **PNC Poll Rate Limit**:
   - `POST /api/v1/pnc/state` enforces a minimum `5000 ms` interval between upstream `ActionGetState` calls; earlier calls return the cached state with `"cached": true`.

---

## 3. HTTP/JSON Endpoints

All request and response bodies are UTF-8 JSON objects (`application/json`).

| Method & Path | Purpose | Key Request Fields | Key Response Fields |
| --- | --- | --- | --- |
| `GET /api/v1/health` | Bridge liveness & safety mode | — | `ok`, `version`, `allow_motion`, `estop_latched`, `lease_expired`, `active_session_id`, `ros_available`, `sensor_source`, `active_pnc_task_id`, `active_action_cmd_id`, `active_tts_trace_id` |
| `POST /api/v1/lease` | Renew or register control lease | `session_id`, `ttl_ms` (`1000..5000`), `reset_expired` (optional bool, only after safe/stationary check) | `ok`, `session_id`, `ttl_ms`, `expires_in_ms`, `lease_expired`, `estop_latched` |
| `GET /api/v1/telemetry` | Read-only telemetry snapshot | — | `ok`, `timestamp_ms`, `map_id`, `pose` (`{x, y, yaw, floor}` or `null`), `localization_ok`, `stationary`, `motion_free`, `battery_pct` (`[int\|null, int\|null]` or `null`), `charging`, `estop`, `motion_action`, `alerts`, `blockers` |
| `GET /api/v1/clearance?radius_m=2.0` | Real 2m obstacle clearance | query `radius_m` (float, default `2.0`, `> 0`) | `ok`, `clearance_ok`, `min_obstacle_m`, `age_ms`, `source`, `reason`, `sample_count` |
| `POST /api/v1/pnc/navigate` | Issue approved PNC goal | `task_id` (int > 0), `map_id` (int/str), `target` (`{source, id, x, y, yaw}`), `path`, `payload` | `ok`, `task_id`, `accepted`, `reply`, `error` |
| `POST /api/v1/pnc/state` | Query PNC state (>=5s throttled) | `task_id` (int > 0) | `ok`, `task_id`, `state`, `cached`, `next_poll_in_ms`, `reply`, `error` |
| `GET /api/v1/head_screen/status` | Head-screen MQTT status & assets (read-only, token-protected) | — | `ok`, `connected`, `mqtt_host`, `mqtt_port`, `asset_dirs`, `available_assets`, `current` |
| `POST /api/v1/head_screen/play` | Play pre-rendered MP4 on A3-Ultra curved head screen via AimRT MQTT (zero motion, no lease required, token-protected) | `cmd_id`, `asset_id`, `repeat` (`-1` or `1`), `priority` (`1..1000`) | `ok`, `accepted`, `asset_id`, `e_path`, `repeat`, `priority`; errors: `ASSET_NOT_FOUND` (409), `HEAD_SCREEN_UNAVAILABLE` (503) |
| `POST /api/v1/pnc/control` | Pause / resume / cancel PNC | `task_id` (int > 0), `action` (`"pause" \| "resume" \| "cancel"`) | `ok`, `task_id`, `action`, `accepted`, `reply`, `error` |
| `POST /api/v1/aimdk/tts` | Play TTS or approved media | `trace_id`, `text` (or `file_name`), `lang`, `speed`, `priority_level`, `domain`, `is_interrupted` | `ok`, `trace_id`, `accepted`, `reply`, `error` |
| `GET /api/v1/aimdk/tts/status?trace_id=...` | Poll TTS playback status | query `trace_id` | `ok`, `trace_id`, `tts_status`, `reply`, `error` |
| `POST /api/v1/aimdk/tts/stop` | Stop active TTS trace | `trace_id` | `ok`, `trace_id`, `stopped`, `reply`, `error` |
| `POST /api/v1/aimdk/expression` | Trigger facial expression | `cmd_id`, `program_id`, `item_index`, `expression_id`, `resource_id`, `duration_sec` | `ok`, `cmd_id`, `accepted`, `status`, `error` |
| `POST /api/v1/aimdk/action` | Trigger action / dance / checkin gesture | `cmd_id`, `program_id`, `item_index`, `kind` (`"action" \| "dance" \| "checkin_gesture"`), `action_id` (or `dance_id` / `gesture_target`), `resource_id`, `require_clearance_2m` (bool), optional `clearance_tier` (`"standard" \| "arrival_gesture"`), optional `duration_ms` (`1000..30000`, default `8000` for `.mcap`) | `ok`, `cmd_id`, `accepted`, `status`, `clearance`, `error` |
| `GET /api/v1/aimdk/action/status?cmd_id=...` | Poll active action/expression status | query `cmd_id` | `ok`, `cmd_id`, `status` (`STARTED \| COMPLETED \| FAILED \| ABORTED`), `error` |
| `POST /api/v1/aimdk/stop` | Stop active TTS/expression/action | `reason`, optional `include_tts` (bool, default `true`; set `false` to stop active action without interrupting concurrent TTS) | `ok`, `stopped_tts`, `stopped_action`, `error` |
| `POST /api/v1/estop` | Hard estop latch & immediate abort | `cmd_id`, `reason` | `ok`, `cmd_id`, `estop_latched`, `pnc_cancelled`, `tts_stopped`, `action_aborted`, `error` |
| `POST /api/v1/estop/clear` | Verified operator unlock (clears software latch & lease expiry when hardware `estop=false`) | `cmd_id`, `reason` | `ok`, `cmd_id`, `estop_latched`, `lease_expired`; errors: `MOTION_NOT_AUTHORIZED` (403), `HARDWARE_ESTOP_ACTIVE` / `TELEMETRY_UNAVAILABLE` / `CHANNEL_BUSY` (409) |

---

## 4. Python Integration Boundary (`Codex-2` ↔ `Codex-3`)

Shared stdlib-only types and protocols live in [`modules/module_a_nav/live/interfaces.py`](../modules/module_a_nav/live/interfaces.py):

- `ClearanceReport`: normalized result from `GET /api/v1/clearance`.
- `ActionState`: lifecycle state for `action.progress` reporting (`STARTED`, `COMPLETED`, `FAILED`, `ABORTED`).
- `BridgeClientProtocol`: implemented by `Codex-3` (`bridge_client.py`), consumed by `nav_executor.py`, `controller.py`, and `aimdk_actions.py`.
- `ActionDriverProtocol`: implemented by `Codex-3` (`aimdk_actions.py`), injected into `LiveController`. Until resource IDs are verified in Wave 2, unmapped actions fail explicitly (`RESOURCE_UNMAPPED`).

---

## 5. Out of Scope for M10

- **Challenge 3 physical elevator actuation** is explicitly out of scope for M10. Existing floor whitelist sync and local hard-block checks remain unchanged.
- **Module D `HOTEL_SKILL_ISOLATION=true`** remains enforced while M10 is developed and verified.
