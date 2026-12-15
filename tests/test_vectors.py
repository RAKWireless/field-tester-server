"""Shared-vector tests for the Python field tester server.

Every file in tests/vectors describes uplink sequences and the downlinks the
service must answer with. The Node-RED node is checked against the same files
by vectors.test.js, so both implementations are held to identical bytes.

Run from the python folder (so the service dependencies are importable):

    python3 -m unittest discover -s ../tests -v
"""

import base64
import glob
import importlib.util
import json
import logging
import os
import re
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
VECTORS = os.path.join(HERE, 'vectors')


def load_server():
    spec = importlib.util.spec_from_file_location('server', os.path.join(REPO, 'python', 'server.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


server = load_server()

PARSER_TYPES = {'tts3': 'TTS', 'cs3': 'CS', 'cs4': 'CS', 'rak': 'RAK', 'aws': 'AWS'}
DEFAULT_RUNNERS = {'raw': ['node'], 'rak': ['python'], 'aws': ['python']}
DECISION_RE = re.compile(r'Device (\S+) detected as (v1|v2) \(([a-z-]+)\)')
FINAL_PLR_RE = re.compile(r'PLR (\d+\.\d)%')
DEFAULT_CONFIG = {'mqtt.downlink_topic': 'test/lorawan/downlink'}


class StubConfig:

    def __init__(self, values):
        self.values = values

    def get(self, name, default=None):
        return self.values.get(name, default)


class LogCapture(logging.Handler):

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def info_messages(self):
        return [r.getMessage() for r in self.records if r.levelno >= logging.INFO]


# --------------------------------------------------------------------
# Envelope builders (mirrored in vectors.test.js)
# --------------------------------------------------------------------

def b64(data):
    return base64.b64encode(bytes(data)).decode()


def location(gw):
    if gw.get('lat') is None:
        return {}
    return {'location': {'latitude': gw['lat'], 'longitude': gw['lon']}}


def build_compact(parser, step, gateways):
    dev = step['dev']
    data = bytes.fromhex(step['hex'])
    port = step['port']
    fcnt = step['fcnt']

    if parser == 'tts3':
        dev_id = 'dev-' + dev.lower()
        rx = []
        for i, gw in enumerate(gateways):
            ids = {'gateway_id': 'gw-%d' % i}
            if gw.get('eui'):
                ids['eui'] = gw['eui']
            rx.append(dict({'gateway_ids': ids, 'rssi': gw['rssi'], 'snr': gw['snr']}, **location(gw)))
        uplink = {'f_port': port, 'rx_metadata': rx}
        # The Things Stack leaves zero and empty values out of its JSON.
        if fcnt:
            uplink['f_cnt'] = fcnt
        if data:
            uplink['frm_payload'] = b64(data)
        body = {
            'end_device_ids': {
                'device_id': dev_id,
                'application_ids': {'application_id': 'test-app'},
                'dev_eui': dev,
            },
            'uplink_message': uplink,
        }
        return 'v3/test-app@ttn/devices/%s/up' % dev_id, body

    if parser == 'cs4':
        rx = [dict({'gatewayId': gw.get('eui', '').lower(), 'rssi': gw['rssi'], 'snr': gw['snr']}, **location(gw))
              for gw in gateways]
        body = {'deviceInfo': {'devEui': dev.lower(), 'applicationId': 'test-app'},
                'fPort': port, 'fCnt': fcnt, 'data': b64(data), 'rxInfo': rx}
        return 'application/test-app/device/%s/event/up' % dev.lower(), body

    if parser in ('cs3', 'rak'):
        rx = [dict({'gatewayID': b64(bytes.fromhex(gw['eui'])) if gw.get('eui') else '',
                    'rssi': gw['rssi'], 'loRaSNR': gw['snr']}, **location(gw))
              for gw in gateways]
        if parser == 'cs3':
            body = {'applicationID': '1', 'devEUI': dev.lower(),
                    'fPort': port, 'fCnt': fcnt, 'data': b64(data), 'rxInfo': rx}
            return 'application/1/device/%s/event/up' % dev.lower(), body
        body = {'applicationName': 'test-app', 'fPort': port, 'fCnt': fcnt, 'data': b64(data), 'rxInfo': rx}
        return 'application/test-app/device/%s/rx' % dev.lower(), body

    if parser == 'aws':
        gws = [{'GatewayEui': gw.get('eui', '').lower(), 'Rssi': gw['rssi'], 'Snr': gw['snr']} for gw in gateways]
        body = {'WirelessDeviceId': 'wd-' + dev.lower(), 'PayloadData': b64(data),
                'WirelessMetadata': {'LoRaWAN': {'DevEui': dev.lower(), 'FPort': port, 'FCnt': fcnt,
                                                 'Gateways': gws}}}
        return 'test/lorawan/uplink', body

    raise ValueError('no Python builder for parser %s' % parser)


def encode_step(vector, case, step):
    """Return (topic, payload bytes) as the MQTT client would deliver them."""
    if 'json' in step:
        return step['topic'], json.dumps(step['json']).encode('utf-8')
    if 'raw' in step:
        return step['topic'], step['raw'].encode('utf-8')
    if 'raw_b64' in step:
        return step['topic'], base64.b64decode(step['raw_b64'])
    gateways = vector.get('gateways', {}).get(step['gw'], []) if step.get('gw') else []
    topic, body = build_compact(case['parser'], step, gateways)
    return topic, json.dumps(body).encode('utf-8')


def reply_port_and_hex(parser, payload):
    body = json.loads(payload)
    if parser == 'tts3':
        downlink = body['downlinks'][0]
        return downlink['f_port'], base64.b64decode(downlink['frm_payload']).hex()
    return body['fPort'], base64.b64decode(body['data']).hex()


# --------------------------------------------------------------------
# Vector cases
# --------------------------------------------------------------------

class VectorCase(unittest.TestCase):

    def setUp(self):
        self.capture = LogCapture()
        root = logging.getLogger()
        self.previous_level = root.level
        root.setLevel(logging.DEBUG)
        root.addHandler(self.capture)

    def tearDown(self):
        root = logging.getLogger()
        root.removeHandler(self.capture)
        root.setLevel(self.previous_level)

    def run_case(self, vector, case):
        parser = case['parser']
        config = StubConfig(case.get('config', DEFAULT_CONFIG))
        devices = {}
        for index, step in enumerate(case['steps']):
            with self.subTest(step=index):
                topic, payload = encode_step(vector, case, step)
                self.capture.records.clear()
                out = server.handle_message(config, PARSER_TYPES[parser], case['mode'], devices, topic, payload)

                expect = step.get('expect')
                if expect is None:
                    self.assertEqual(out, [], 'no downlink expected')
                else:
                    self.assertEqual(len(out), 1, 'exactly one downlink expected')
                    out_topic, out_payload = out[0]
                    if 'json' in expect:
                        self.assertEqual(out_topic, expect['topic'])
                        self.assertEqual(json.loads(out_payload), expect['json'])
                    else:
                        self.assertEqual(reply_port_and_hex(parser, out_payload), (expect['port'], expect['hex']))

                decisions = [DECISION_RE.search(m) for m in self.capture.info_messages()]
                decisions = [d for d in decisions if d]
                if step.get('decision'):
                    self.assertEqual([d.group(2) for d in decisions], [step['decision']], 'decision log')
                    if step.get('evidence'):
                        self.assertEqual(decisions[0].group(3), step['evidence'], 'decision evidence')
                else:
                    self.assertEqual(decisions, [], 'no decision log expected')

                if 'final_plr' in step:
                    values = [FINAL_PLR_RE.search(m) for m in self.capture.info_messages()]
                    values = [v.group(1) for v in values if v]
                    self.assertEqual(values, [step['final_plr']], 'final PLR log')


def add_vector_tests():
    for path in sorted(glob.glob(os.path.join(VECTORS, '*.json'))):
        with open(path) as f:
            vector = json.load(f)
        stem = os.path.splitext(os.path.basename(path))[0].replace('-', '_')
        for number, case in enumerate(vector['cases']):
            runners = case.get('runners', DEFAULT_RUNNERS.get(case['parser'], ['python', 'node']))
            if 'python' not in runners:
                continue
            slug = re.sub(r'[^a-z0-9]+', '_', case['name'].lower()).strip('_')

            def test(self, vector=vector, case=case):
                self.run_case(vector, case)
            test.__doc__ = '%s: %s' % (os.path.basename(path), case['name'])
            setattr(VectorCase, 'test_%s_%03d_%s' % (stem, number, slug), test)


add_vector_tests()


# --------------------------------------------------------------------
# Python-only behaviour: configuration, fault isolation, MQTT lifecycle
# --------------------------------------------------------------------

V2_HANDSHAKE = json.dumps({
    'end_device_ids': {'device_id': 'dev-1', 'application_ids': {'application_id': 'test-app'},
                       'dev_eui': '70B3D57ED0000001'},
    'uplink_message': {'f_port': 5, 'f_cnt': 1, 'frm_payload': b64(b'NULL\x00\x00\x80'), 'rx_metadata': []},
}).encode()
V2_TOPIC = 'v3/test-app@ttn/devices/dev-1/up'


class ProtocolSetting(unittest.TestCase):

    def test_missing_setting_keeps_released_v1_behaviour(self):
        self.assertEqual(server.read_protocol_mode(StubConfig({})), 'v1')
        self.assertEqual(server.read_protocol_mode(StubConfig({'device.protocol': ''})), 'v1')

    def test_accepted_values(self):
        for value, expected in (('auto', 'auto'), ('AUTO', 'auto'), (' v2 ', 'v2'), ('v1', 'v1')):
            self.assertEqual(server.read_protocol_mode(StubConfig({'device.protocol': value})), expected)

    def test_unknown_value_is_refused(self):
        for value in ('rak7590', 'v3', 'detect'):
            with self.assertRaises(ValueError):
                server.read_protocol_mode(StubConfig({'device.protocol': value}))


class FaultIsolation(unittest.TestCase):

    def test_failure_in_one_message_does_not_stop_the_next(self):
        def broken_parser(topic, body):
            raise RuntimeError('parser bug')

        devices = {}
        config = StubConfig({})
        broken = dict(server.PARSERS, TTS=(broken_parser, server.PARSERS['TTS'][1]))
        with mock.patch.dict(server.PARSERS, broken), self.assertLogs(level='ERROR'):
            self.assertEqual(server.handle_message(config, 'TTS', 'auto', devices, V2_TOPIC, V2_HANDSHAKE), [])
        out = server.handle_message(config, 'TTS', 'auto', devices, V2_TOPIC, V2_HANDSHAKE)
        self.assertEqual(len(out), 1)

    def test_message_callback_never_raises(self):
        class FailingClient:
            def publish(self, topic, payload):
                raise OSError('socket gone')

        class Message:
            topic = V2_TOPIC
            payload = V2_HANDSHAKE

        userdata = {'config': StubConfig({}), 'parser': 'TTS', 'mode': 'auto', 'devices': {}, 'topic': '#'}
        with self.assertLogs(level='ERROR'):
            server.mqtt_on_message(FailingClient(), userdata, Message())


class MqttLifecycle(unittest.TestCase):

    class RecordingClient:

        def __init__(self):
            self.subscriptions = []

        def subscribe(self, topic):
            self.subscriptions.append(topic)

    def test_every_successful_connection_subscribes(self):
        client = self.RecordingClient()
        userdata = {'topic': 'v3/+/devices/+/up'}
        server.mqtt_on_connect(client, userdata, {}, 0)
        server.mqtt_on_connect(client, userdata, {}, 0)
        self.assertEqual(client.subscriptions, ['v3/+/devices/+/up'] * 2)

    def test_refused_connection_does_not_subscribe(self):
        client = self.RecordingClient()
        with self.assertLogs(level='ERROR'):
            server.mqtt_on_connect(client, {'topic': 'v3/+/devices/+/up'}, {}, 5)
        self.assertEqual(client.subscriptions, [])

    def test_error_escaping_the_network_loop_exits_non_zero(self):
        class EscapingClient:
            def __init__(self, *args, **kwargs):
                self.on_connect = None
                self.on_message = None

            def loop_forever(self):
                raise RuntimeError('network loop died')

        config = StubConfig({'parser.type': 'TTS', 'device.protocol': 'auto', 'logging.level': 40})
        with mock.patch.object(server, 'Config', return_value=config), \
                mock.patch.object(server, 'MQTTClient', EscapingClient), \
                self.assertLogs(level='ERROR'):
            with self.assertRaises(SystemExit) as raised:
                server.main()
        self.assertEqual(raised.exception.code, 1)

    def test_unknown_protocol_setting_stops_startup(self):
        config = StubConfig({'parser.type': 'TTS', 'device.protocol': 'rak7590', 'logging.level': 40})
        with mock.patch.object(server, 'Config', return_value=config), self.assertLogs(level='ERROR'):
            with self.assertRaises(SystemExit) as raised:
                server.main()
        self.assertEqual(raised.exception.code, 1)


if __name__ == '__main__':
    unittest.main()
