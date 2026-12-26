# Hotel Bot V2 Architecture Blueprint

> M13.5 onsite snapshot is preserved at Git tag `v1-m13.5-baseline` (commit `550f970`).
> V2 is a clean **1 cross-platform single process + 1 ultra-thin HDU bridge**.

## 1. Topology

```mermaid
flowchart LR
    Guest["Guest Voice / Dashboard / Tablet"] --> App["hotel_bot (Single Process :8080)"]
    subgraph App
        SPA["Zero-Login Vue 3 Dashboard (frontend/dist)"]
        Fast["Fast Channel (YAML + POIs)"]
        Slow["Slow Channel (Ark LLM + Prefix Cache + Tools)"]
        Safety["RobotService Safety Interlocks + motion_paused"]
        PMS["Native PMS (30 Rooms + 13 Consumables Forecast)"]
        WF["Workflows (4 Programs + Yike Check-in Companion)"]
        DB[("SQLite (WAL)")]
        Logs["Redacted Ring-Buffer + File Logs"]
    end
    App -->|"HTTP /api/v1/* (127.0.0.1 or LAN)"| Bridge["hdu_bridge (ARM64 HDU :18739)"]
    Bridge --> ROS["ROS 2 / AimDK / PNC / SkillPilot / Head Screen"]
```

- **PC Dev Mode**: Run `start.cmd --mock --no-voice` (or omit `--mock` to connect to `ROBOT_BRIDGE_URL`). Zero login wall, open `http://127.0.0.1:8080/`.
- **HDU Standalone Mode**: Deploy with `hdu_bridge/deploy_hdu.py --host a3u-hotel deploy` into `~/hotel-bot-v2/` using user-level systemd (`hotel-hdu-bridge.service` + `hotel-bot.service`, `Restart=always`, enabled on boot). Zero laptop required, zero edits to HDU system Python or OS config.

## 2. Dual-Channel Voice AI

1. **ASR Correction**: `config/asr_corrections.json` normalizes hotel/local proper nouns before routing.
2. **Fast Channel** (`config/fast_intents.yaml` + `config/pois.json`):
   - Noise ignore, stop/cancel (`cancel_return` / `stop_hold` / `stop_speech`), explicit 1F guide (colocated `restaurant` / `luggage`), 20s confirmation, short explicit gestures, and deterministic FAQs in **< 50 ms**.
   - Guardrails (`negation`, `quote`, `multi_stop`, non-1F `information_only` aliases, and compound multi-clause gesture sentences) fall straight through to the Slow Channel.
3. **Slow Channel** (`config/prompts.yaml` + `config/hotel_knowledge.md`):
   - Single-pass LLM (Volcengine Ark `deepseek-v4-1-flash-261214`, `thinking.type="disabled"`).
   - Byte-identical system prompt + `<hotel_knowledge>` for 95–99% Ark Prefix Cache hits.
   - 5 native in-process OpenAI tools: `guide_to`, `cancel_guide`, `perform_gesture`, `trigger_ota`, `escalate_staff`.

## 3. Always-On Safety Invariants

Every physical motion checks in strict order:
1. `state.motion_paused` → deny (`MOTION_PAUSED`). Never blocks TTS, cancel, or stop.
2. `telemetry.estop` → deny (`ESTOP_ACTIVE`).
3. `telemetry.charging` → deny (`ROBOT_CHARGING`).
4. `telemetry.floor != "1F"` → deny (`NON_1F_FLOOR`).
5. Clearance check: `>= 2.0 m` for dances and regular actions; `>= 0.5 m` for arrival `.mcap` pointing gestures.

## 4. Directory Layout

- `src/hotel_bot/` — Unified Python package (config, logging, SQLite, state, robot service, dual-channel dialogue + `volc_asr.py`, native PMS, workflows, FastAPI web/WS).
- `config/` — Single source of truth (`pois.json`, `fast_intents.yaml`, `prompts.yaml`, `hotel_knowledge.md`, `asr_corrections.json`).
- `frontend/` — Single zero-login Vue 3 + Tailwind Vite app (5 views: Dashboard, Dispatch/Check-in/Head-Screen/Whitelist, Programs/Dances/Gestures, Native PMS, Dialogue Lab & Live Logs).
- `hdu_bridge/` — ARM64 HDU bridge, `ros_rpc.py`, `hfa_face.py`, `resource_map.json`, `map_manager.py`, `package_bridge.py`, and `deploy_hdu.py`.
- `tests/` — Fast (< 3s) offline test suite.
