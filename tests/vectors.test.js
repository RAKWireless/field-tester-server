// Shared-vector tests for the Node-RED field tester node.
//
// Every file in tests/vectors describes uplink sequences and the downlinks the
// service must answer with. The Python server is checked against the same
// files by test_vectors.py, so both implementations are held to identical bytes.
//
// Run from the repository root (Node 18 or newer):
//
//     node --test tests/vectors.test.js

'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const VECTORS = path.join(__dirname, 'vectors');
const NODE_FILE = path.join(__dirname, '..', 'node-red-node', 'server', 'server.js');

const NODE_PARSERS = { tts3: 'tts3', cs3: 'cs34', cs4: 'cs34', raw: 'raw' };
const DEFAULT_RUNNERS = { raw: ['node'], rak: ['python'], aws: ['python'] };
const DECISION_RE = /Device (\S+) detected as (v1|v2) \(([a-z-]+)\)/;
const FINAL_PLR_RE = /PLR (\d+\.\d)%/;

// --------------------------------------------------------------------
// A minimal stand-in for the Node-RED runtime
// --------------------------------------------------------------------

function loadNodeType() {
    let constructor = null;
    const RED = {
        nodes: {
            createNode(node) {
                node.handlers = {};
                node.logs = [];
                node.statuses = [];
                node.sentByNode = [];
                node.on = (event, fn) => { node.handlers[event] = fn; };
                node.log = (m) => node.logs.push({ level: 'info', msg: String(m) });
                node.warn = (m) => node.logs.push({ level: 'warn', msg: String(m) });
                node.error = (m) => node.logs.push({ level: 'error', msg: String(m) });
                node.debug = (m) => node.logs.push({ level: 'debug', msg: String(m) });
                node.trace = (m) => node.logs.push({ level: 'trace', msg: String(m) });
                node.status = (s) => node.statuses.push(s);
                node.send = (m) => node.sentByNode.push(m);
            },
            registerType(name, ctor) { constructor = ctor; },
        },
    };
    delete require.cache[require.resolve(NODE_FILE)];
    require(NODE_FILE)(RED);
    return constructor;
}

const NodeType = loadNodeType();

function createNode(config) {
    const node = {};
    NodeType.call(node, Object.assign({ name: '' }, config));
    return node;
}

function input(node, msg) {
    const sent = [];
    const result = { sent, done: false, error: undefined };
    node.logs.length = 0;
    node.handlers.input.call(node, msg, (m) => { if (m) sent.push(m); }, (err) => {
        result.done = true;
        result.error = err;
    });
    for (const m of node.sentByNode.splice(0)) if (m) sent.push(m);
    return result;
}

function infoMessages(node) {
    return node.logs.filter((l) => l.level === 'info').map((l) => l.msg);
}

// --------------------------------------------------------------------
// Envelope builders (mirrored in test_vectors.py)
// --------------------------------------------------------------------

function b64(bytes) {
    return Buffer.from(bytes).toString('base64');
}

function withLocation(obj, gw) {
    if (gw.lat !== undefined && gw.lat !== null) {
        obj.location = { latitude: gw.lat, longitude: gw.lon };
    }
    return obj;
}

function buildCompact(parser, step, gateways) {
    const dev = step.dev;
    const data = Buffer.from(step.hex, 'hex');
    const port = step.port;
    const fcnt = step.fcnt;

    if (parser === 'tts3') {
        const devId = 'dev-' + dev.toLowerCase();
        const rx = gateways.map((gw, i) => {
            const ids = { gateway_id: 'gw-' + i };
            if (gw.eui) ids.eui = gw.eui;
            return withLocation({ gateway_ids: ids, rssi: gw.rssi, snr: gw.snr }, gw);
        });
        const uplink = { f_port: port, rx_metadata: rx };
        if (fcnt) uplink.f_cnt = fcnt;
        if (data.length) uplink.frm_payload = b64(data);
        return {
            topic: 'v3/test-app@ttn/devices/' + devId + '/up',
            body: {
                end_device_ids: {
                    device_id: devId,
                    application_ids: { application_id: 'test-app' },
                    dev_eui: dev,
                },
                uplink_message: uplink,
            },
        };
    }

    if (parser === 'cs4') {
        const rx = gateways.map((gw) => withLocation(
            { gatewayId: (gw.eui || '').toLowerCase(), rssi: gw.rssi, snr: gw.snr }, gw));
        return {
            topic: 'application/test-app/device/' + dev.toLowerCase() + '/event/up',
            body: {
                deviceInfo: { devEui: dev.toLowerCase(), applicationId: 'test-app' },
                fPort: port, fCnt: fcnt, data: b64(data), rxInfo: rx,
            },
        };
    }

    if (parser === 'cs3') {
        const rx = gateways.map((gw) => withLocation({
            gatewayID: gw.eui ? b64(Buffer.from(gw.eui, 'hex')) : '',
            rssi: gw.rssi, loRaSNR: gw.snr,
        }, gw));
        return {
            topic: 'application/1/device/' + dev.toLowerCase() + '/event/up',
            body: {
                applicationID: '1', devEUI: dev.toLowerCase(),
                fPort: port, fCnt: fcnt, data: b64(data), rxInfo: rx,
            },
        };
    }

    if (parser === 'raw') {
        const payload = {
            port: port,
            bytes: Array.from(data),
            uplink_counter: fcnt,
            gateways: gateways.map((gw) => withLocation({ rssi: gw.rssi, snr: gw.snr, eui: gw.eui || '' }, gw)),
        };
        if (dev !== null) payload.deveui = dev;
        return { topic: 'raw', body: payload };
    }

    throw new Error('no Node builder for parser ' + parser);
}

function shape(body, as) {
    if (as === 'string') return JSON.stringify(body);
    if (as === 'buffer') return Buffer.from(JSON.stringify(body), 'utf8');
    return body;
}

function encodeStep(vector, caseDef, step) {
    if ('json' in step) return { topic: step.topic, payload: shape(step.json, step.node_as) };
    if ('raw' in step) return { topic: step.topic, payload: step.raw };
    if ('raw_b64' in step) return { topic: step.topic, payload: Buffer.from(step.raw_b64, 'base64') };
    const gateways = step.gw ? (vector.gateways || {})[step.gw] || [] : [];
    const built = buildCompact(caseDef.parser, step, gateways);
    return { topic: built.topic, payload: shape(built.body, step.node_as) };
}

function replyPortAndHex(parser, msg) {
    if (parser === 'raw') {
        return [msg.payload.port, Buffer.from(msg.payload.buffer).toString('hex')];
    }
    if (parser === 'tts3') {
        const downlink = msg.payload.downlinks[0];
        return [downlink.f_port, Buffer.from(downlink.frm_payload, 'base64').toString('hex')];
    }
    return [msg.payload.fPort, Buffer.from(msg.payload.data, 'base64').toString('hex')];
}

// --------------------------------------------------------------------
// Vector cases
// --------------------------------------------------------------------

function runCase(vector, caseDef) {
    const node = createNode({ parser: NODE_PARSERS[caseDef.parser], protocol: caseDef.mode });
    caseDef.steps.forEach((step, index) => {
        const where = caseDef.name + ' / step ' + index;
        const result = input(node, encodeStep(vector, caseDef, step));
        assert.equal(result.error, undefined, where + ': handler reported an error: ' + result.error);
        assert.equal(result.done, true, where + ': handler did not call done()');

        if (step.expect === null || step.expect === undefined) {
            assert.deepEqual(result.sent, [], where + ': no downlink expected');
        } else {
            assert.equal(result.sent.length, 1, where + ': exactly one downlink expected');
            const msg = result.sent[0];
            if ('json' in step.expect) {
                assert.equal(msg.topic, step.expect.topic, where + ': topic');
                assert.deepEqual(JSON.parse(JSON.stringify(msg.payload)), step.expect.json, where + ': payload');
            } else {
                assert.deepEqual(replyPortAndHex(caseDef.parser, msg), [step.expect.port, step.expect.hex],
                    where + ': reply');
            }
        }

        const decisions = infoMessages(node).map((m) => DECISION_RE.exec(m)).filter(Boolean);
        if (step.decision) {
            assert.deepEqual(decisions.map((d) => d[2]), [step.decision], where + ': decision log');
            if (step.evidence) assert.equal(decisions[0][3], step.evidence, where + ': decision evidence');
        } else {
            assert.deepEqual(decisions, [], where + ': no decision log expected');
        }

        if ('final_plr' in step) {
            const values = infoMessages(node).map((m) => FINAL_PLR_RE.exec(m)).filter(Boolean).map((v) => v[1]);
            assert.deepEqual(values, [step.final_plr], where + ': final PLR log');
        }
    });
}

for (const file of fs.readdirSync(VECTORS).filter((f) => f.endsWith('.json')).sort()) {
    const vector = JSON.parse(fs.readFileSync(path.join(VECTORS, file), 'utf8'));
    for (const caseDef of vector.cases) {
        const runners = caseDef.runners || DEFAULT_RUNNERS[caseDef.parser] || ['python', 'node'];
        if (!runners.includes('node')) continue;
        test(file + ': ' + caseDef.name, () => runCase(vector, caseDef));
    }
}

// --------------------------------------------------------------------
// Node-only behaviour: configuration and fault isolation
// --------------------------------------------------------------------

const HANDSHAKE = {
    topic: 'v3/test-app@ttn/devices/dev-1/up',
    payload: {
        end_device_ids: { device_id: 'dev-1', application_ids: { application_id: 'test-app' }, dev_eui: '70B3D57ED0000001' },
        uplink_message: { f_port: 5, f_cnt: 1, frm_payload: b64(Buffer.from('NULL\0\0\x80', 'latin1')), rx_metadata: [] },
    },
};

test('a flow saved without a protocol runs as v1 and suggests Auto', () => {
    const node = createNode({ parser: 'tts3' });
    assert.ok(node.logs.some((l) => l.level === 'info' && /Auto/.test(l.msg)), 'suggestion logged');
    const result = input(node, JSON.parse(JSON.stringify(HANDSHAKE)));
    assert.deepEqual(result.sent, [], 'fPort 5 is not answered in v1 mode');
});

test('a node set to auto answers the v2 handshake', () => {
    const node = createNode({ parser: 'tts3', protocol: 'auto' });
    const result = input(node, JSON.parse(JSON.stringify(HANDSHAKE)));
    assert.equal(result.sent.length, 1);
    assert.equal(result.sent[0].payload.downlinks[0].f_port, 10);
});

test('an unknown protocol value is reported and nothing is answered', () => {
    const node = createNode({ parser: 'tts3', protocol: 'rak7590' });
    assert.ok(node.statuses.some((s) => s && s.fill === 'red'), 'red status');
    assert.ok(node.logs.some((l) => l.level === 'error'), 'error logged');
    const result = input(node, JSON.parse(JSON.stringify(HANDSHAKE)));
    assert.deepEqual(result.sent, []);
});

test('the old editor default parser value ttsv3 works as tts3', () => {
    const node = createNode({ parser: 'ttsv3', protocol: 'auto' });
    const result = input(node, JSON.parse(JSON.stringify(HANDSHAKE)));
    assert.equal(result.sent.length, 1);
});

test('a failure in one message is reported and the next message is answered', () => {
    const node = createNode({ parser: 'tts3', protocol: 'auto' });
    const exploding = { topic: HANDSHAKE.topic, payload: {} };
    Object.defineProperty(exploding.payload, 'uplink_message', { get() { throw new Error('boom'); }, enumerable: true });
    const failed = input(node, exploding);
    assert.ok(failed.error instanceof Error, 'error passed to done()');
    assert.deepEqual(failed.sent, []);
    const result = input(node, JSON.parse(JSON.stringify(HANDSHAKE)));
    assert.equal(result.error, undefined);
    assert.equal(result.sent.length, 1);
});

test('runtimes that do not pass send/done still get the reply', () => {
    const node = createNode({ parser: 'tts3', protocol: 'auto' });
    node.handlers.input.call(node, JSON.parse(JSON.stringify(HANDSHAKE)));
    assert.equal(node.sentByNode.filter(Boolean).length, 1);
});
