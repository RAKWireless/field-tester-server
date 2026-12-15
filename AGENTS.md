# RAK10701 Field Tester Servers — agent hub

<!-- sdd:base=.sdd -->

This repository implements the Field Tester Service for LoRaWAN field testers: the RAK10701 Field Tester (classic protocol, v1), and the RAK7590 Field Tester Pad and RAK10701 Field Tester Plus (v2). It processes uplink coverage data from devices via MQTT and returns a downlink response with computed metrics (RSSI, gateway distances, and for v2 packet loss and best-gateway data). It's an implementation of Paul Pinault's [backend service spec](https://github.com/disk91/WioLoRaWANFieldTester/blob/master/doc/DEVELOPMENT.md).

Start here. Deep references live under `.sdd/`.

## 1. Commands

### Python implementation

```bash
cd python
make init   # Create virtualenv and install requirements (first time only)
make run    # Activate venv and run server.py
make test   # Run the shared test vectors (tests/) against server.py
make clean  # Remove venv and compiled Python files
```

Docker alternative:

```bash
cd python
docker compose build
docker compose up
```

#### Configuration

Copy `config.yml.sample` to `config.yml`. Config keys can also be set as environment variables (dots and hyphens become underscores, uppercased — e.g., `mqtt.server` → `MQTT_SERVER`).

Supported parsers (`parser.type`): `TTS`, `CS`, `RAK`, `AWS` (aliases `TheThingsStack_v3`, `ChirpStack_v3+`). Device protocol (`device.protocol`): `auto`, `v1`, `v2`; missing means `v1`, the released behaviour.

### Node-RED node

Install from source into a local Node-RED instance (from `~/.node-red`):

```bash
npm install "path-to-repo/node-red-node"
```

The node is registered as `field_tester_service` in `node-red-node/server/server.js` and exposed in the palette under the `rakwireless` section. Its properties are `parser` (`raw`, `tts3`, `cs34`) and `protocol` (`auto`, `v1`, `v2`; a node saved without it runs as `v1`).

Run its tests from the repository root (Node 18 or newer):

```bash
node --test tests/vectors.test.js
```

## 2. Testing

Both implementations run the same JSON vectors in `tests/vectors/` (format in `tests/README.md`): each case is a sequence of uplinks with the reply expected for each, the protocol decision that must be logged, and for labelled tests the final packet loss.

- `cd python && make test` runs `tests/test_vectors.py` (unittest) against `python/server.py`, plus Python-only checks: configuration, fault isolation, MQTT subscription on (re)connect and exit on an escaped error.
- `node --test tests/vectors.test.js` runs the same vectors against `node-red-node/server/server.js` through a minimal stand-in for the Node-RED runtime, plus node-only checks: the protocol property, the old `ttsv3` parser value, error reporting through `done()`.
- Cases for the Python-only parsers (`rak`, `aws`) run only in the Python runner; `raw` cases only in the Node runner.

Not covered: the MQTT transport itself, a real LNS, and the real Node-RED runtime. Those are checked by hand against a live application. When changing behaviour, change both implementations and the vectors together; both runners must pass.

## 3. Project structure

Two independent implementations exist:

- **`python/`** — standalone Python script with MQTT subscription loop (single file: the Dockerfile copies only `server.py`)
- **`node-red-node/`** — Node-RED node published as `@rakwireless/field-tester-server` on npm (keep it to Node 12 syntax, for Node-RED 2.x)
- **`tests/`** — shared test vectors and one runner per implementation

See `.sdd/architecture.md` for the full topology.

## 4. Code style

Short summary of conventions. Full details: `.sdd/conventions.md`.

## 5. Git workflow

- Commit message style (e.g. terse, present-tense imperative)
- Hook policy (no `--no-verify`, etc.)
- Branching / push rules

## 6. Boundaries

Hard rules from `.sdd/constitution.md`. Bending any of these requires an explicit decision in a feature's `review-response.md`.

- Both implementations share identical business logic — any bug fix or behavior change must be applied to **both** `python/server.py` and `node-red-node/server/server.js`, and covered by the shared vectors. Known exceptions: the AWS and RAK parsers exist only in Python, and the MQTT connection lifecycle is Python-only (in Node-RED it belongs to the `mqtt in` / `mqtt out` nodes).

## 7. Core logic (shared between both implementations)

Both files use the same function names (`snake_case` in Python, `camelCase` in JS) and the same order of operations, so they produce identical bytes.

### Pipeline

1. **Parser** (`parse_tts3` / `parseTts3`, `parse_cs34`, `parse_aws`, `parseRaw`): LNS envelope → normalized uplink `{key, port, fcnt, data, gateways}`, or nothing. Any missing field or bad encoding means "ignore", never an exception. `f_cnt` is left out by TTS when it is 0.
2. **Core** (`handle_uplink` / `handleUplink`): `frame_is_valid` first (fPort 1 = 10 bytes, 11 = 11, 5 ≥ 7), then the per-device record, detection, and one reply `{port, buffer}` or none.
3. **Envelope** (`downlink_*`): reply → LNS downlink. A catch-all around each message (`handle_message`, the node's input handler) logs failures and moves on.

### Protocols and detection

- v1 (`process_v1`): fPort 1 → fPort 2 (250 m steps, 1–128), fPort 11 → fPort 12 (10 m steps, 2 bytes). GPS valid when `hdop <= 2` and `sats >= 5`. Distances use haversine; halves round up (`half_up`); gateways at (0,0) are not measured.
- v2 (`process_v2`, `process_v2_label`): fPort 5 → fPort 10 version string; fPort 1 → fPort 3 (11 bytes, PLR from a 50-id window, distances clamped to 255).
- `auto` (`detect_protocol`, `shape_evidence`, `decide`): strong evidence (port, impossible-for-v1 frame shape) always wins; weak evidence (hdop-zero shape, sequence lockstep with fCnt) only replaces weak decisions. Undecided devices get v1 replies. A frame counter going back drops the device record. Records live in memory only (a dict in Python, a closure object in the node).
- Missing setting = `v1` (released behaviour).

### Parser variants

| Parser | Uplink topic pattern | Downlink topic |
|--------|---------------------|----------------|
| TTS v3 | `v3/+/devices/+/up` | trailing `/up` → `/down/replace`, priority `HIGH` |
| ChirpStack v3/v4 | `application/+/device/+/event/up` | `/event/up` → `/command/down`, payload includes `devEui` |
| RAK LNS (Python) | `application/+/device/+/rx` | `/rx` → `/tx` |
| AWS (Python) | `mqtt.uplink_topic` | `mqtt.downlink_topic` |

ChirpStack v4 is detected by presence of `deviceInfo` in the payload.

### Python MQTT lifecycle

`mqtt_on_connect` subscribes on every (re)connect (paho does not restore subscriptions on a clean session); the network loop runs in the main thread with `loop_forever()`, and an exception escaping it exits with status 1 so a supervisor restarts the service.

## Where to find what

- **System topology** → `.sdd/architecture.md`
- **Coding standards** → `.sdd/conventions.md`
- **Non-negotiables** → `.sdd/constitution.md`
- **Per-feature work** → `.sdd/specs/NNN-…/`

## Workflow for a new feature

1. `/sdd:specify <slug>` → creates `.sdd/specs/NNN-<slug>/spec.md`, fills it interactively.
2. `/sdd:plan NNN-<slug>` → drafts `plan.md` after reading the spec and grounding in code.
3. `/sdd:check NNN-<slug>` → runs a soft readiness audit of requirement coverage and verification evidence before requesting review.
4. `/sdd:review-request NNN-<slug>` → drafts `review-request.md`: a prompt for an **independent third-party agent** to read the spec/plan/constitution and produce `review-response.md`. **Human gate before code is written.**
5. Back in the original session, process `review-response.md`: update `spec.md` / `plan.md` / `tasks.md` as needed, then implement.
