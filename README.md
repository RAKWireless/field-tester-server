RAK10701 Field Tester Servers
=============================

This repository contains two implementations of the Field Tester Service to use with [RAK10701 Field Tester for LoRaWAN](https://store.rakwireless.com/products/field-tester-for-lorawan-rak10701), the RAK10701 Field Tester Plus, the RAK7590 Field Tester Pad, or compatible devices.

* node-red-node: a Node-RED node to integrate into your flow
* python: a python script to run in your server (also as a docker container)

Both implementations follow the same rules and give the same answers. They are checked against the same test vectors (see `tests/`).

## Protocols

Field testers send their GPS position over LoRaWAN; the service works out which gateways received each uplink and sends the result back as a downlink, so the device can show coverage on its screen. There are two protocols:

| | Devices | Uplinks | Downlinks |
|---|---|---|---|
| **v1** | RAK10701 Field Tester with the classic firmware (v1.0.6, v1.1.2) and other testers compatible with [disk91's service](https://github.com/disk91/WioLoRaWANFieldTester/blob/master/doc/DEVELOPMENT.md) | fPort 1 (10 bytes) or fPort 11 (11 bytes, higher resolution) | fPort 2 (6 bytes) or fPort 12 (8 bytes) |
| **v2** | RAK7590 Field Tester Pad, RAK10701 Field Tester Plus (RAK10701 with the new firmware) | fPort 5 (label / handshake), fPort 1 (10 bytes) | fPort 10 (version string), fPort 3 (11 bytes) |

The protocol depends on the firmware, not the hardware: a RAK10701 running the new firmware speaks v2.

### v1 frames

Uplink, fPort 1 (fPort 11 adds one more byte, which the service ignores):

| Bytes | Content |
|---|---|
| 0–5 | Position: latitude and longitude, 48-bit encoding (sign bits in byte 0: bit 7 longitude, bit 6 latitude) |
| 6–7 | Altitude + 1000 m, big-endian |
| 8 | HDOP × 10 |
| 9 | Number of satellites |

The classic firmware only sends a frame with a real fix (HDOP below 2.0, more than 5 satellites). A forced uplink before the first fix is all zeros.

Downlink, fPort 2: frame counter (low byte), min RSSI + 200, max RSSI + 200, min distance and max distance (250 m steps, 1 to 128), number of gateways. fPort 12 is the same with each distance in two bytes (10 m steps). Without a usable fix the distances are 0.

### v2 frames

Uplink, fPort 5 (label): 6-byte label (null padded) and a flag byte: bit 7 set starts a labelled test, clear ends it with the number of frames sent in bits 6–0. The device sends it at every boot (label `NULL`, start flag) and keeps repeating it until it gets the fPort 10 reply.

Uplink, fPort 1:

| Bytes | Content |
|---|---|
| 0–5 | Position, same encoding as v1; all zero without a fix |
| 6–7 | Altitude + 1000 m, big-endian; zero without a fix |
| 8–9 | Sequence id, big-endian. Starts at 0 and moves in lockstep with the frame counter |

Downlink, fPort 10: the version string `v1.1.0` followed by a zero byte, in reply to every fPort 5 frame.

Downlink, fPort 3:

| Byte | Content |
|---|---|
| 0–1 | Packet loss rate in tenths of a percent (see below) |
| 2 | RSSI of the best gateway + 200 |
| 3–4 | Min and max distance in 250 m steps (1 for anything under 250 m, at most 255) |
| 5 | Number of gateways (upper 4 bits, at most 15) and bits 11–8 of the downlink counter |
| 6 | Bits 7–0 of the downlink counter (12-bit, counts the replies to this device) |
| 7 | SNR of the best gateway (signed) |
| 8–10 | Last three bytes of the best gateway's EUI |

The best gateway is the one with the highest SNR × 12 + RSSI.

**Packet loss.** The service keeps the last 50 distinct sequence ids of each device. The loss rate is the share of ids missing between the oldest and the newest of them; the wrap from 65535 to 0 is followed, a repeated id is not counted twice, and an id that goes back restarts the window. When a labelled test ends, the final loss over the whole test (frames sent against frames received since it started) is written to the service log.

### Choosing the protocol

Both implementations have a protocol setting (`device.protocol` in Python, **Protocol** in the Node-RED node):

* `auto`: the service works out the protocol of each device from its uplinks. This is what the sample configuration and new Node-RED nodes use.
* `v1`: classic protocol only. fPort 5 is ignored and every fPort 1 frame gets a v1 reply.
* `v2`: Field Tester Pad / Plus protocol only. fPort 11 is ignored and every fPort 1 frame gets a v2 reply.

**Upgrading.** Configurations and Node-RED nodes created before this setting existed don't have it, and they keep working as before: **without a setting the service answers v1 devices only**. Set it to `auto` to serve both kinds of device.

How `auto` decides, for each device:

* An fPort 5 frame means v2, an fPort 11 frame means v1.
* An fPort 1 frame that the classic firmware never sends means v2: no position but other non-zero bytes, or a position with byte 8 at 20 or more, or a position with byte 9 below 6.
* A frame with a position and byte 8 at 0 is taken as v2 for now: that is a v2 device in its first 256 frames, but also a classic device whose receiver reports an HDOP of 0. The next frames settle it.
* Otherwise the service compares the frame with the previous one: if bytes 8–9 moved exactly like the frame counter twice in a row, the device is v2; if they didn't, it is v1. A device known from its port or from a frame shape the classic firmware never sends keeps its protocol.
* Until it knows, the service answers with v1 replies. A v2 device ignores them, and the bookkeeping for its v2 replies starts with the first frame anyway.
* When a device's frame counter goes back (it rejoined), the service forgets what it knew and starts over. The service keeps this in memory only, so after a restart it works it out again.

In practice: a v1 device on fPort 11 is recognised at its first uplink, and on fPort 1 by its second or third. A v2 device is recognised at its first uplink, or by its third when it has a GPS fix and has sent between 256 and 5119 frames since it joined. Each decision is written to the service log.

Testers from other vendors that speak v1 may send frames the RAK firmware never sends, which `auto` would take for v2. Use `v1` for them.

The service expects an application that contains only field testers. Frames of the wrong length or on other ports are ignored, so other devices can never stop it, but a device sending 10-byte frames on fPort 1 would get a reply.

## Tests

Shared test vectors in `tests/vectors` describe uplink sequences and the replies expected for them; see `tests/README.md`. Run them with:

```
cd python && make init && make test          # Python
node --test tests/vectors.test.js            # Node-RED node (Node 18 or newer)
```

## License

This project is licensed under [Apache 2.0](http://www.apache.org/licenses/LICENSE-2.0) license.
