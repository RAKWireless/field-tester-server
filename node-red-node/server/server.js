/*
 *
 *  Copyright (c) 2023-2024 RAKwireless
 *
 *  Licensed under the Apache License, Version 2.0 (the "License");
 *  you may not use this file except in compliance with the License.
 *  You may obtain a copy of the License at
 *
 *  http://www.apache.org/licenses/LICENSE-2.0
 *
 *  Unless required by applicable law or agreed to in writing, software
 *  distributed under the License is distributed on an "AS IS" BASIS,
 *  WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
 *  See the License for the specific language governing permissions and
 *  limitations under the License.
 *
 */

// Two device protocols are served:
//
//   v1  RAK10701 Field Tester with the classic firmware: fPort 1 (10 bytes)
//       or fPort 11 (11 bytes), answered on fPort 2 or 12.
//   v2  RAK7590 Field Tester Pad and RAK10701 Field Tester Plus: fPort 5
//       label/handshake answered on fPort 10, fPort 1 data answered on fPort 3.
//
// In `auto` mode the protocol of each device is worked out from its uplinks.
// The Python server (python/server.py) implements the same rules with the same
// function names; both are checked against the vectors in tests/vectors.
//
// This file must stay within Node 12 syntax (Node-RED 2.x runs on it): no
// nullish coalescing, optional chaining or logical assignment operators.

module.exports = function(RED) {

    "use strict";

    const VERSION = "v1.1.0";  // sent to v2 devices on fPort 10 to complete their handshake
    const VERSION_BYTES = Array.from(Buffer.from(VERSION + "\0", "utf8"));
    const EARTH_RADIUS = 6371000;  // metres

    const MAX_DISTANCE = 1e6;
    const MIN_DISTANCE = 0;
    const MAX_RSSI = 200;
    const MIN_RSSI = -200;

    const PROTOCOL_MODES = ["auto", "v1", "v2"];

    // Without a setting the node answers the way released versions did (classic
    // protocol only), so an upgrade never changes what deployed devices receive.
    const DEFAULT_PROTOCOL = "v1";

    // Packet loss is measured over the last 50 distinct sequence ids of a v2 device.
    const PLR_WINDOW = 50;

    // Evidence strength for protocol detection. Strong evidence always wins; weak
    // evidence only replaces a decision that was itself made on weak evidence.
    const STRONG = 2;
    const WEAK = 1;

    const BASE64_RE = /^[A-Za-z0-9+/]*={0,2}$/;
    const HEX_EUI_RE = /^[0-9a-fA-F]{16}$/;

    // --------------------------------------------------------------------
    // Helpers
    // --------------------------------------------------------------------

    function constrain(value, lower, upper) {
        return Math.min(upper, Math.max(lower, value));
    }

    function halfUp(value) {
        return Math.floor(value + 0.5);
    }

    // Python's % never returns a negative number; JavaScript's does.
    function mod(value, m) {
        return ((value % m) + m) % m;
    }

    function isInt(value) {
        return typeof value === "number" && Number.isInteger(value);
    }

    function isNumber(value) {
        return typeof value === "number" && isFinite(value);
    }

    function asObject(value) {
        return (value !== null && typeof value === "object" && !Array.isArray(value)) ? value : {};
    }

    function has(obj, key) {
        return Object.prototype.hasOwnProperty.call(obj, key);
    }

    function getOr(obj, key, fallback) {
        return has(obj, key) ? obj[key] : fallback;
    }

    function firstText() {
        for (var i = 0; i < arguments.length; i++) {
            if (typeof arguments[i] === "string" && arguments[i].length > 0) return arguments[i];
        }
        return null;
    }

    // Strict standard base64: null for anything else. Buffer.from() silently
    // skips invalid characters, so both implementations reject them up front.
    function decodeBase64(text) {
        if (typeof text !== "string" || text.length % 4 !== 0 || !BASE64_RE.test(text)) return null;
        return Buffer.from(text, "base64");
    }

    function b64(buffer) {
        return Buffer.from(buffer).toString("base64");
    }

    // Gateway EUI (hex, or base64 as ChirpStack v3 sends it) as 8 bytes.
    function euiToBytes(eui) {
        if (typeof eui !== "string" || eui.length === 0) return Buffer.alloc(8);
        var clean = eui.replace(/:/g, "").replace(/-/g, "").trim();
        if (HEX_EUI_RE.test(clean)) return Buffer.from(clean, "hex");
        var decoded = decodeBase64(eui.trim());
        if (decoded !== null && decoded.length === 8) return decoded;
        return Buffer.alloc(8);
    }

    // Normalize one gateway of an uplink. A gateway at (0,0) has no position
    // configured, so it gets no location rather than a distance across the globe.
    function makeGateway(rssi, snr, eui, location) {
        var loc = null;
        var l = asObject(location);
        if (isNumber(l.latitude) && isNumber(l.longitude) && (l.latitude !== 0 || l.longitude !== 0)) {
            loc = [l.latitude, l.longitude];
        }
        return {
            rssi: isNumber(rssi) ? rssi : null,
            snr: isNumber(snr) ? snr : 0,
            eui: typeof eui === "string" ? eui : "",
            location: loc
        };
    }

    function decodePosition(data) {
        var lonSign = ((data[0] >> 7) & 0x01) ? -1 : 1;
        var latSign = ((data[0] >> 6) & 0x01) ? -1 : 1;
        var encLat = ((data[0] & 0x3f) << 17) + (data[1] << 9) + (data[2] << 1) + (data[3] >> 7);
        var encLon = ((data[3] & 0x7f) << 16) + (data[4] << 8) + data[5];
        return [
            latSign * (encLat * 108 + 53) / 10000000,
            lonSign * (encLon * 215 + 107) / 10000000
        ];
    }

    function radians(degrees) {
        return degrees * (Math.PI / 180);
    }

    // Distance in whole metres between two [lat, lon] pairs. The operations are
    // written in the same order as in the Python server so both round alike.
    function haversineDistance(loc1, loc2) {
        var lat1 = radians(loc1[0]), lon1 = radians(loc1[1]);
        var lat2 = radians(loc2[0]), lon2 = radians(loc2[1]);
        var s1 = Math.sin((lat2 - lat1) / 2);
        var s2 = Math.sin((lon2 - lon1) / 2);
        var a = s1 * s1 + Math.cos(lat1) * Math.cos(lat2) * (s2 * s2);
        return Math.trunc(2 * EARTH_RADIUS * Math.atan2(Math.sqrt(a), Math.sqrt(1 - a)));
    }

    // v2 distance byte: 250 m steps, 1 for anything closer than 250 m. Values
    // past 63.75 km are clamped to 255; wrapping them would show 64 km as 0.
    function encodeV2Distance(metres) {
        if (metres === 0) return 0;
        if (metres < 250) return 1;
        return Math.min(255, Math.floor(metres / 250));
    }

    function anyNonZero(data, start, end) {
        for (var i = start; i < end; i++) {
            if (data[i] !== 0) return true;
        }
        return false;
    }

    // --------------------------------------------------------------------
    // Frame validation and protocol detection
    // --------------------------------------------------------------------

    // Only well-formed field tester frames are processed. Other devices in the
    // same application send on the same ports (a button sending 2 bytes on
    // fPort 1 once stopped the Python service), so nothing reads a byte before
    // this check.
    function frameIsValid(mode, port, data) {
        if (port === 1) return data.length === 10;
        if (port === 11) return mode !== "v2" && data.length === 11;
        if (port === 5) return mode !== "v1" && data.length >= 7;
        return false;
    }

    // What a 10-byte fPort 1 frame says about its protocol by its shape alone.
    //
    // The classic (v1) firmware only builds a frame with a real fix: HDOP below
    // 2.0 (byte 8 is HDOP x 10, so 0-19) and more than 5 satellites (byte 9), at
    // a position other than (0,0). A forced uplink before the first fix sends the
    // zeroed frame. Anything else cannot come from it and is v2, whose bytes 8-9
    // hold a sequence id instead.
    //
    // Byte 8 is 0 when the receiver reports HDOP below 0.1, which can happen at
    // first fix, and it is also what a v2 device sends below sequence 256. That
    // case is only weak evidence, so a later sequence mismatch can undo it.
    //
    // Returns null for frames a v1 device can send, else [protocol, strength].
    function shapeEvidence(data) {
        if (!anyNonZero(data, 0, data.length)) return null;
        if (!anyNonZero(data, 0, 6)) return ["v2", STRONG];
        if (data[8] >= 20 || data[9] <= 5) return ["v2", STRONG];
        if (data[8] === 0) return ["v2", WEAK];
        return null;
    }

    function newRecord() {
        return {
            protocol: null,     // null until decided, then "v1" or "v2"
            strength: 0,        // strength of the evidence behind the decision
            last_fcnt: 0,
            prev: null,         // [fcnt, sequence id] of the last valid fPort 1 frame
            matches: 0,         // consecutive frames whose sequence followed fcnt
            dl_seq: 0,          // 12-bit downlink counter of v2 replies
            window: [],         // last distinct sequence ids, for packet loss
            label: null,
            label_count: 0      // sequence ids received since the label test started
        };
    }

    // Per-device record, kept in memory only. A frame counter going back means
    // the device rejoined or restarted, so what we knew about it no longer holds.
    function getRecord(devices, key, fcnt, log) {
        var record = devices[key];
        if (record !== undefined && fcnt < record.last_fcnt) {
            log.debug("Frame counter of " + key + " went back (" + record.last_fcnt + " -> " + fcnt + "), starting over");
            record = undefined;
        }
        if (record === undefined) {
            record = newRecord();
            devices[key] = record;
        }
        record.last_fcnt = fcnt;
        return record;
    }

    function decide(record, key, protocol, strength, evidence, log) {
        if (strength < record.strength) return;
        if (protocol !== record.protocol) {
            log.info("Device " + key + " detected as " + protocol + " (" + evidence + ")");
        }
        record.protocol = protocol;
        record.strength = strength;
    }

    function detectProtocol(record, key, port, fcnt, data, log) {
        if (port === 5) {
            // Only v2 devices send labels. A label may restart their sequence ids,
            // so the next frame must not be compared with the ones before it.
            decide(record, key, "v2", STRONG, "port", log);
            record.prev = null;
            record.matches = 0;
            return;
        }
        if (port === 11) {
            decide(record, key, "v1", STRONG, "port", log);
            return;
        }

        var seq = (data[8] << 8) | data[9];
        var shape = shapeEvidence(data);
        if (shape) {
            decide(record, key, shape[0], shape[1], shape[1] === STRONG ? "shape" : "hdop-zero", log);
        }

        // A v2 sequence id moves in lockstep with the frame counter; the HDOP and
        // satellite bytes of a v1 frame almost never do. Two matching steps in a
        // row mean v2, one mismatch means v1. A repeated frame counter (a
        // confirmed uplink delivered twice) says nothing.
        if ((shape === null || shape[1] === WEAK) && record.prev !== null) {
            var delta = fcnt - record.prev[0];
            if (delta > 0) {
                if (mod(seq - record.prev[1], 65536) === mod(delta, 65536)) {
                    record.matches += 1;
                    if (record.matches >= 2) decide(record, key, "v2", WEAK, "sequence", log);
                } else {
                    record.matches = 0;
                    decide(record, key, "v1", WEAK, "sequence", log);
                }
            }
        }
        record.prev = [fcnt, seq];
    }

    // --------------------------------------------------------------------
    // Packet loss (v2)
    // --------------------------------------------------------------------

    // Add a v2 sequence id to the packet-loss window.
    //
    // Ids are compared modulo 65536 so the wrap from 65535 to 0 continues the
    // span. A repeated id (a retry) is answered but not counted twice, which
    // would otherwise make the loss negative. An id behind the newest one means
    // the device restarted its sequence, so the window starts again.
    function updateWindow(record, seq) {
        var window = record.window;
        if (window.length > 0) {
            var ahead = mod(seq - window[window.length - 1], 65536);
            if (ahead === 0 || window.indexOf(seq) !== -1) return;
            if (ahead >= 32768) window.length = 0;
        }
        window.push(seq);
        if (window.length > PLR_WINDOW) window.shift();
        record.label_count += 1;
    }

    // Packet loss over the window, in tenths of a percent (integer arithmetic,
    // so both implementations truncate identically).
    function windowPlr(window) {
        if (window.length < 2) return 0;
        var span = mod(window[window.length - 1] - window[0], 65536) + 1;
        return constrain(Math.floor((span - window.length) * 1000 / span), 0, 1000);
    }

    // --------------------------------------------------------------------
    // Replies
    // --------------------------------------------------------------------

    // Classic reply: fPort 2 for fPort 1 frames, fPort 12 for fPort 11 frames.
    function processV1(data, port, fcnt, gateways) {
        var output = { protocol: "v1", num_gateways: gateways.length };
        output.hdop = data[8] / 10;
        output.sats = data[9];
        output.has_gps = (output.hdop <= 2) && (output.sats >= 5);

        var position = null;
        if (output.has_gps) {
            position = decodePosition(data);
            output.latitude = position[0];
            output.longitude = position[1];
            output.altitude = ((data[6] << 8) + data[7]) - 1000;
            output.accuracy = (output.hdop * 5 + 5) / 10;
        }

        var minDistance = output.has_gps ? MAX_DISTANCE : MIN_DISTANCE;
        var maxDistance = MIN_DISTANCE;
        var minRssi = MAX_RSSI;
        var maxRssi = MIN_RSSI;
        gateways.forEach(function(gateway) {
            if (gateway.rssi !== null) {
                minRssi = Math.min(minRssi, gateway.rssi);
                maxRssi = Math.max(maxRssi, gateway.rssi);
            }
            if (position && gateway.location) {
                var distance = haversineDistance(position, gateway.location);
                minDistance = Math.min(minDistance, distance);
                maxDistance = Math.max(maxDistance, distance);
            }
        });

        output.min_distance = minDistance;
        output.max_distance = maxDistance;
        output.min_rssi = minRssi;
        output.max_rssi = maxRssi;

        var lo, hi;
        if (port === 1) {
            // 250 m steps from 1 to 128, as in the original service definition
            lo = output.has_gps ? constrain(halfUp(minDistance / 250.0), 1, 128) : 0;
            hi = output.has_gps ? constrain(halfUp(maxDistance / 250.0), 1, 128) : 0;
            output.buffer = Buffer.from([
                fcnt % 256,
                Math.trunc(minRssi + 200) & 0xFF,
                Math.trunc(maxRssi + 200) & 0xFF,
                lo,
                hi,
                gateways.length & 0xFF
            ]);
            output.port = 2;
        } else {
            // higher resolution: 10 m steps in two bytes each
            lo = output.has_gps ? constrain(halfUp(minDistance / 10.0), 1, 65535) : 0;
            hi = output.has_gps ? constrain(halfUp(maxDistance / 10.0), 1, 65535) : 0;
            output.buffer = Buffer.from([
                fcnt % 256,
                Math.trunc(minRssi + 200) & 0xFF,
                Math.trunc(maxRssi + 200) & 0xFF,
                (lo >> 8) & 0xFF, lo & 0xFF,
                (hi >> 8) & 0xFF, hi & 0xFF,
                gateways.length & 0xFF
            ]);
            output.port = 12;
        }
        return output;
    }

    // v2 data reply on fPort 3 (11 bytes): PLR, best gateway RSSI, min/max
    // distance, gateway count + downlink counter, best gateway SNR and the last
    // three bytes of its EUI.
    function processV2(data, gateways, record) {
        var output = { protocol: "v2", port: 3, num_gateways: gateways.length };
        output.seq = (data[8] << 8) | data[9];
        output.has_gps = anyNonZero(data, 0, 6);
        var position = output.has_gps ? decodePosition(data) : null;
        if (position) {
            output.latitude = position[0];
            output.longitude = position[1];
            output.altitude = ((data[6] << 8) + data[7]) - 1000;
        }

        var plr = windowPlr(record.window);

        // best gateway by a composite of SNR and RSSI
        var best = null;
        var bestScore = null;
        gateways.forEach(function(gateway) {
            var rssi = gateway.rssi !== null ? gateway.rssi : MIN_RSSI;
            var score = gateway.snr * 12 + rssi;
            if (bestScore === null || score > bestScore) {
                best = gateway;
                bestScore = score;
            }
        });
        var bestRssi = MIN_RSSI;
        var bestSnr = 0;
        var bestEui = Buffer.alloc(8);
        if (best) {
            bestRssi = Math.trunc(best.rssi !== null ? best.rssi : MIN_RSSI);
            bestSnr = best.snr;
            bestEui = euiToBytes(best.eui);
        }

        var minDistance = 0;
        var maxDistance = 0;
        if (position) {
            var distances = gateways.filter(function(g) { return g.location; })
                .map(function(g) { return haversineDistance(position, g.location); });
            if (distances.length > 0) {
                minDistance = Math.min.apply(null, distances);
                maxDistance = Math.max.apply(null, distances);
            }
        }

        record.dl_seq = (record.dl_seq + 1) % 4096;
        var dlSeq = record.dl_seq;
        var gwCount = Math.min(gateways.length, 15);

        output.plr = plr;
        output.best_rssi = bestRssi;
        output.best_snr = bestSnr;
        output.dl_seq = dlSeq;
        output.min_distance = minDistance;
        output.max_distance = maxDistance;
        output.buffer = Buffer.from([
            (plr >> 8) & 0xFF,
            plr & 0xFF,
            (bestRssi + 200) & 0xFF,
            encodeV2Distance(minDistance),
            encodeV2Distance(maxDistance),
            ((gwCount << 4) | (dlSeq >> 8)) & 0xFF,
            dlSeq & 0xFF,
            Math.trunc(bestSnr) & 0xFF,
            bestEui[5],
            bestEui[6],
            bestEui[7]
        ]);
        return output;
    }

    // fPort 5: a label test starts (flag set) or ends (flag clear, with the
    // number of frames sent). Every label frame is answered with the version
    // string on fPort 10; the device repeats its boot handshake until it gets it.
    function processV2Label(data, record, key, log) {
        var end = 6;
        while (end > 0 && data[end - 1] === 0) end--;
        var label = Buffer.from(data.subarray(0, end)).toString("utf8");
        if ((data[6] >> 7) & 0x01) {
            record.window = [];
            record.label = label;
            record.label_count = 0;
            log.debug("Device " + key + " started label test " + label);
        } else {
            var sent = data[6] & 0x7F;
            if (sent > 0) {
                var received = record.label_count;
                var final = constrain(Math.floor((sent - received) * 1000 / sent), 0, 1000);
                log.info("Device " + key + " label test " + label + " ended: " + sent + " sent, " +
                    received + " received, PLR " + Math.floor(final / 10) + "." + (final % 10) + "%");
            }
            record.label = null;
        }
        return { protocol: "v2", port: 10, buffer: Buffer.from(VERSION_BYTES) };
    }

    // Validate one normalized uplink, update the device record, and build the
    // reply. Returns an object with port and buffer, or null to stay silent.
    function handleUplink(mode, devices, uplink, log) {
        var key = uplink.key;
        var port = uplink.port;
        var fcnt = uplink.fcnt;
        var data = uplink.data;
        var gateways = uplink.gateways;

        if (!frameIsValid(mode, port, data)) {
            log.debug("Ignoring fPort " + port + " frame of " + data.length + " bytes from " + key);
            return null;
        }

        if (mode === "v1") return processV1(data, port, fcnt, gateways);

        var record = getRecord(devices, key, fcnt, log);
        if (port === 1) {
            // Kept whatever the decision, so PLR is right as soon as v2 is known.
            updateWindow(record, (data[8] << 8) | data[9]);
        }
        if (mode === "auto") detectProtocol(record, key, port, fcnt, data, log);

        if (port === 5) return processV2Label(data, record, key, log);
        if (port === 11) return processV1(data, port, fcnt, gateways);
        if (mode === "v2" || record.protocol === "v2") return processV2(data, gateways, record);
        // v1 or not decided yet: a v2 device ignores a v1 reply, so this is safe
        return processV1(data, port, fcnt, gateways);
    }

    // --------------------------------------------------------------------
    // LNS parsers: envelope -> normalized uplink, reply -> envelope
    // --------------------------------------------------------------------

    // The mqtt in node hands over a parsed object, a string or a Buffer
    // depending on its output setting. Invalid UTF-8 in a Buffer is replaced,
    // as the Python server does.
    function toObject(payload) {
        if (Buffer.isBuffer(payload)) payload = payload.toString("utf8");
        if (typeof payload === "string") {
            try {
                payload = JSON.parse(payload);
            } catch (e) {
                return null;
            }
        }
        return (payload !== null && typeof payload === "object" && !Array.isArray(payload)) ? payload : null;
    }

    function gatewayList(value) {
        return (Array.isArray(value) ? value : []).filter(function(g) {
            return g !== null && typeof g === "object" && !Array.isArray(g);
        });
    }

    function parseRaw(body) {
        var port = getOr(body, "port", 1);
        var fcnt = getOr(body, "uplink_counter", 0);
        if (!isInt(port) || !isInt(fcnt) || fcnt < 0) return null;
        var bytes = body.bytes;
        var data;
        if (Buffer.isBuffer(bytes)) {
            data = bytes;
        } else if (Array.isArray(bytes) && bytes.every(function(b) { return isInt(b) && b >= 0 && b <= 255; })) {
            data = Buffer.from(bytes);
        } else {
            return null;
        }
        var gateways = gatewayList(body.gateways).map(function(g) {
            return makeGateway(g.rssi, g.snr, firstText(g.eui), g.location);
        });
        return { key: firstText(body.deveui) || "raw", port: port, fcnt: fcnt, data: data, gateways: gateways };
    }

    // The Things Stack v3 uplink.
    function parseTts3(topic, body) {
        var uplink = body.uplink_message;
        if (uplink === null || typeof uplink !== "object" || Array.isArray(uplink)) return null;
        var port = uplink.f_port;
        var fcnt = getOr(uplink, "f_cnt", 0);  // left out of the JSON when it is 0
        if (!isInt(port) || !isInt(fcnt) || fcnt < 0) return null;
        var data = decodeBase64(getOr(uplink, "frm_payload", ""));
        if (data === null) return null;
        var ids = asObject(body.end_device_ids);
        var key = firstText(ids.dev_eui, ids.device_id);
        if (key === null) return null;
        var gateways = gatewayList(uplink.rx_metadata).map(function(g) {
            return makeGateway(g.rssi, g.snr, asObject(g.gateway_ids).eui, g.location);
        });
        return { key: key, port: port, fcnt: fcnt, data: data, gateways: gateways };
    }

    function downlinkTts3(topic, uplink, port, buffer) {
        // Replace only the trailing /up: an application or device id may start with "up".
        if (typeof topic !== "string" || !topic.endsWith("/up")) return null;
        // replace (not push) keeps at most one pending reply per device, so a reply
        // that misses its receive window never queues stale data for the next one
        return {
            topic: topic.slice(0, -"/up".length) + "/down/replace",
            payload: {
                downlinks: [{
                    f_port: port,
                    frm_payload: b64(buffer),
                    priority: "HIGH"
                }]
            }
        };
    }

    // ChirpStack v3 and v4 uplink (v4 has deviceInfo).
    function parseCs34(topic, body) {
        var port = body.fPort;
        var fcnt = getOr(body, "fCnt", 0);
        if (!isInt(port) || !isInt(fcnt) || fcnt < 0) return null;
        var data = decodeBase64(getOr(body, "data", ""));
        if (data === null) return null;
        var version = has(body, "deviceInfo") ? 4 : 3;
        var info = asObject(body.deviceInfo);
        var match = /\/device\/([0-9a-fA-F]+)\//.exec(typeof topic === "string" ? topic : "");
        var key = firstText(match ? match[1] : null, info.devEui, body.devEUI);
        if (key === null) return null;
        var rx = gatewayList(body.rxInfo);
        var gateways, devEui;
        if (version === 4) {
            gateways = rx.map(function(g) { return makeGateway(g.rssi, g.snr, g.gatewayId, g.location); });
            devEui = firstText(info.devEui, key);
        } else {
            gateways = rx.map(function(g) { return makeGateway(g.rssi, g.loRaSNR, g.gatewayID, g.location); });
            devEui = key;
        }
        return { key: key, port: port, fcnt: fcnt, data: data, gateways: gateways, dev_eui: devEui };
    }

    function downlinkCs34(topic, uplink, port, buffer) {
        var suffixes = [["/event/up", "/command/down"], ["/rx", "/tx"]];
        for (var i = 0; i < suffixes.length; i++) {
            if (typeof topic === "string" && topic.endsWith(suffixes[i][0])) {
                return {
                    topic: topic.slice(0, -suffixes[i][0].length) + suffixes[i][1],
                    payload: {
                        confirmed: false,
                        fPort: port,
                        data: b64(buffer),
                        devEui: uplink.dev_eui
                    }
                };
            }
        }
        return null;
    }

    // Turn one input message into the message to send, or null to stay silent.
    function handleMessage(parser, mode, devices, msg, log) {
        var body = toObject(msg.payload);
        if (body === null) {
            log.debug("Ignoring a message that is not a JSON object");
            return null;
        }

        if (parser === "raw") {
            var rawUplink = parseRaw(body);
            if (rawUplink === null) return null;
            var rawReply = handleUplink(mode, devices, rawUplink, log);
            if (rawReply === null) return null;
            msg.payload = rawReply;
            return msg;
        }

        var tts = parser === "tts3";
        var uplink = tts ? parseTts3(msg.topic, body) : parseCs34(msg.topic, body);
        if (uplink === null) return null;
        var reply = handleUplink(mode, devices, uplink, log);
        if (reply === null) return null;
        var downlink = tts
            ? downlinkTts3(msg.topic, uplink, reply.port, reply.buffer)
            : downlinkCs34(msg.topic, uplink, reply.port, reply.buffer);
        if (downlink === null) return null;
        msg.data = reply;
        msg.topic = downlink.topic;
        msg.payload = downlink.payload;
        return msg;
    }

    // --------------------------------------------------------------------
    // Main
    // --------------------------------------------------------------------

    function field_tester_service(config) {

        RED.nodes.createNode(this, config);

        var node = this;

        this.name = config.name || "";

        // Nodes created with an old editor got "ttsv3", which matched no option.
        var parser = config.parser || "tts3";
        if (parser === "ttsv3") parser = "tts3";

        var mode = (typeof config.protocol === "string") ? config.protocol.trim().toLowerCase() : "";
        var usable = true;
        if (mode === "") {
            mode = DEFAULT_PROTOCOL;
            node.log("Protocol not set: answering classic (v1) devices only. " +
                "Select Auto to serve v1 and v2 (Field Tester Pad / Plus) devices.");
        } else if (PROTOCOL_MODES.indexOf(mode) === -1) {
            usable = false;
            node.error("Unknown protocol '" + config.protocol + "' (use auto, v1 or v2)");
            node.status({ fill: "red", shape: "ring", text: "unknown protocol" });
        }
        if (["raw", "tts3", "cs34"].indexOf(parser) === -1) {
            usable = false;
            node.error("Unknown parser '" + parser + "'");
            node.status({ fill: "red", shape: "ring", text: "unknown parser" });
        }

        // Per-device records live here, in memory only: they start empty when the
        // node is deployed or Node-RED restarts, and detection simply runs again.
        var devices = Object.create(null);
        var log = {
            info: function(m) { node.log(m); },
            debug: function(m) { node.debug(m); }
        };

        this.on("input", function(msg, send, done) {
            send = send || function() { node.send.apply(node, arguments); };
            // Nothing a single message contains may stop the node: a failure is
            // reported (and reaches Catch nodes) and the next message is processed.
            try {
                if (usable) {
                    var out = handleMessage(parser, mode, devices, msg, log);
                    if (out) send(out);
                }
                if (done) done();
            } catch (err) {
                if (done) {
                    done(err);
                } else {
                    node.error(err, msg);
                }
            }
        });

    }

    RED.nodes.registerType("field_tester_service", field_tester_service);

};
