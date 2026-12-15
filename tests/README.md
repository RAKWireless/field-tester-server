Shared test vectors
===================

The Python server and the Node-RED node must answer every uplink with the same bytes. The JSON files in `vectors/` describe uplink sequences and the replies expected for them, and each implementation has a runner that feeds them through its own code:

```
cd python && make init && make test     # test_vectors.py, against python/server.py
node --test tests/vectors.test.js       # vectors.test.js, against node-red-node/server/server.js (Node 18+)
```

Both runners also hold a few checks that only make sense for one implementation (configuration, MQTT lifecycle, Node-RED status and error reporting).

## Vector files

| File | What it covers |
|---|---|
| `v1-classic.json` | Classic (v1) replies in `v1` mode, one fresh device per case |
| `v1-auto.json` | The same frames in `auto` mode, where they must give the same bytes |
| `detection.json` | How `auto` decides between v1 and v2, and when it changes its mind |
| `sequence.json` | Detection by sequence id on real frame counter / sequence pairs |
| `v2-session.json` | v2 handshake, data replies, labelled test end |
| `forced-modes.json` | `v1` and `v2` modes |
| `plr.json` | v2 packet loss: window, duplicates, wrap, labelled tests |
| `distances.json` | v2 distance encoding and clamping |
| `validation.json` | Frames and envelopes that must be ignored without stopping the service |
| `envelopes.json` | LNS downlink envelopes, payload formats, the Node-RED raw input |
| `rak.json`, `aws.json` | Parsers that only exist in Python |

## Format

```json
{
  "description": "what the file covers",
  "gateways": {
    "near": [ {"eui": "AA555A0000000001", "rssi": -80, "snr": 7.5, "lat": 47.01, "lon": 8.02} ]
  },
  "cases": [
    {
      "name": "two matching sequence steps decide v2",
      "mode": "auto",
      "parser": "tts3",
      "steps": [
        { "dev": "70B3D57ED0000001", "port": 1, "fcnt": 10, "hex": "…", "gw": "near",
          "expect": {"port": 2, "hex": "…"} }
      ]
    }
  ]
}
```

A case runs on a fresh service: per-device records carry over from one step to the next, but not between cases.

Case fields:

- `mode`: `auto`, `v1` or `v2`.
- `parser`: `tts3`, `cs3`, `cs4`, `raw` (Node-RED only), `rak` or `aws` (Python only). The runner builds the LNS envelope from each compact step.
- `runners`: optional; defaults to both, or to the only implementation that has the parser.
- `config`: optional Python configuration (the AWS parser reads `mqtt.downlink_topic`).
- `description`, `oracle`: optional notes on what the case shows and where its expected values come from.

Step fields, compact form:

- `dev` (device EUI, or `null` for a raw message without one), `port`, `fcnt` (0 means "left out", as The Things Stack does), `hex` (the frame payload), `gw` (a key of `gateways`; none means no gateways).
- `expect`: `null` for no reply, or `{"port", "hex"}`.

Step fields, literal form (for envelopes and malformed input): `topic` and one of `json` (an object), `raw` (text) or `raw_b64` (bytes), and `expect` as `null` or `{"topic", "json"}`. `node_as` (`string` or `buffer`) changes how the Node runner hands the payload to the node; the default is a parsed object, as an `mqtt in` node delivers it.

Checks on the service log, for both forms:

- `decision`: the protocol (`v1` or `v2`) the service must log as newly detected at this step, and optionally `evidence` (`port`, `shape`, `hdop-zero`, `sequence`). A step without `decision` must not log one.
- `final_plr`: the final packet loss logged when a labelled test ends, as `"15.0"`.

Expected values must come from somewhere other than the code under test: the released code, a device session, or arithmetic written out in the case description.
