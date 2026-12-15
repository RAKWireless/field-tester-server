# --------------------------------------------------------------------
# Implementation of Paul's (@disk91) field tester server in Python3
# --------------------------------------------------------------------
#
# Two device protocols are served:
#
#   v1  RAK10701 Field Tester with the classic firmware: fPort 1 (10 bytes)
#       or fPort 11 (11 bytes), answered on fPort 2 or 12.
#   v2  RAK7590 Field Tester Pad and RAK10701 Field Tester Plus: fPort 5
#       label/handshake answered on fPort 10, fPort 1 data answered on fPort 3.
#
# In `auto` mode the protocol of each device is worked out from its uplinks.
# See the "Protocols" section of the repository README for the details.

import os
import sys
import re
import flatdict
import yaml
import logging
import json
import base64
import binascii

from math import radians, sin, cos, sqrt, atan2
from yaml.loader import SafeLoader
from paho.mqtt.client import Client

class Config():

    _data = {}

    def __init__(self):
        try:
            with open("config.yml", "r") as f:
                self._data =  flatdict.FlatDict(yaml.load(f, Loader=SafeLoader), delimiter='.')
        except FileNotFoundError:
            None

    def get(self, name, default=None):
        env_name = name.upper().replace('.', '_').replace('-', '_')
        value = os.environ.get(env_name)
        if value:
            return value
        return self._data.get(name, default)


class MQTTClient(Client):

    MQTTv31 = 3
    MQTTv311 = 4
    MQTTv5 = 5

    def __init__(self, broker="localhost", port=1883, username=None, password=None, userdata=None):

        def connect_callback_default(client, userdata, flags, rc):
            if rc == 0:
                logging.debug("[MQTT] Connected to MQTT Broker!")

        def subscribe_callback_default(client, userdata, mid, granted_qos):
            logging.debug("[MQTT] Subscribed")

        def disconnect_callback_default(client, userdata, rc):
            if rc == 0:
                logging.debug("[MQTT] Disconnected from MQTT Broker")
            else:
                logging.warning("[MQTT] Connection lost (rc=%s), reconnecting" % rc)

        Client.__init__(self,
            client_id = "",
            clean_session = None,
            userdata = userdata,
            protocol = self.MQTTv311,
            transport = "tcp",
            reconnect_on_failure = True
        )

        self.on_connect = connect_callback_default
        self.on_disconnect = disconnect_callback_default
        self.on_subscribe = subscribe_callback_default
        if username and password:
            self.username_pw_set(username, password)
        self.connect(broker, port)


VERSION = "v1.1.0"  # sent to v2 devices on fPort 10 to complete their handshake
VERSION_BYTES = list((VERSION + "\0").encode('utf-8'))
EARTH_RADIUS = 6371000  # metres

MAX_DISTANCE = 1e6
MIN_DISTANCE = 0
MAX_RSSI = 200
MIN_RSSI = -200

PROTOCOL_MODES = ('auto', 'v1', 'v2')

# Without a setting the service answers the way released versions did (classic
# protocol only), so an upgrade never changes what deployed devices receive.
DEFAULT_PROTOCOL = 'v1'

# Packet loss is measured over the last 50 distinct sequence ids of a v2 device.
PLR_WINDOW = 50

# Evidence strength for protocol detection. Strong evidence always wins; weak
# evidence only replaces a decision that was itself made on weak evidence.
STRONG = 2
WEAK = 1

BASE64_RE = re.compile(r'[A-Za-z0-9+/]*={0,2}')
HEX_EUI_RE = re.compile(r'[0-9a-fA-F]{16}')


# --------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------

def constrain(value, lower, upper):
    return min(upper, max(lower, value))


def half_up(value):
    """Round a non-negative number with halves going up, as JavaScript's
    Math.round does. Python's round() sends halves to the even neighbour, which
    made the two implementations disagree on distances like 625 m (2.5 steps)."""
    return int(value + 0.5)


def is_int(value):
    """True for JSON integers. An integral float counts too, because JavaScript
    cannot tell 1.0 from 1 and both implementations must accept the same input."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, float) and value.is_integer()


def is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def as_dict(value):
    return value if isinstance(value, dict) else {}


def first_text(*values):
    for value in values:
        if isinstance(value, str) and value:
            return value
    return None


def decode_base64(text):
    """Strict standard base64: None for anything else. Node's decoder silently
    skips invalid characters, so both implementations reject them up front."""
    if not isinstance(text, str) or len(text) % 4 or not BASE64_RE.fullmatch(text):
        return None
    return base64.b64decode(text)


def b64(buffer):
    return base64.b64encode(bytes(buffer)).decode('utf-8')


def eui_to_bytes(eui):
    """Gateway EUI (hex, or base64 as ChirpStack v3 sends it) as 8 bytes."""
    if not isinstance(eui, str) or not eui:
        return bytes(8)
    clean = eui.replace(':', '').replace('-', '').strip()
    if HEX_EUI_RE.fullmatch(clean):
        return bytes.fromhex(clean)
    decoded = decode_base64(eui.strip())
    if decoded is not None and len(decoded) == 8:
        return decoded
    return bytes(8)


def make_gateway(rssi, snr, eui, location):
    """Normalize one gateway of an uplink. A gateway at (0,0) has no position
    configured, so it gets no location rather than a distance across the globe."""
    loc = None
    location = as_dict(location)
    lat, lon = location.get('latitude'), location.get('longitude')
    if is_number(lat) and is_number(lon) and (lat != 0 or lon != 0):
        loc = (float(lat), float(lon))
    return {
        'rssi': rssi if is_number(rssi) else None,
        'snr': float(snr) if is_number(snr) else 0.0,
        'eui': eui if isinstance(eui, str) else '',
        'location': loc,
    }


def decode_position(data):
    lon_sign = -1 if ((data[0] >> 7) & 0x01) else 1
    lat_sign = -1 if ((data[0] >> 6) & 0x01) else 1
    enc_lat = ((data[0] & 0x3f) << 17) + (data[1] << 9) + (data[2] << 1) + (data[3] >> 7)
    enc_lon = ((data[3] & 0x7f) << 16) + (data[4] << 8) + data[5]
    return (lat_sign * (enc_lat * 108 + 53) / 10000000,
            lon_sign * (enc_lon * 215 + 107) / 10000000)


def haversine_distance(loc1, loc2):
    """Distance in whole metres between two (lat, lon) pairs. The operations are
    written in the same order as in the Node-RED node so both round alike."""
    lat1, lon1 = radians(loc1[0]), radians(loc1[1])
    lat2, lon2 = radians(loc2[0]), radians(loc2[1])
    s1 = sin((lat2 - lat1) / 2)
    s2 = sin((lon2 - lon1) / 2)
    a = s1 * s1 + cos(lat1) * cos(lat2) * (s2 * s2)
    return int(2 * EARTH_RADIUS * atan2(sqrt(a), sqrt(1 - a)))


def encode_v2_distance(metres):
    """v2 distance byte: 250 m steps, 1 for anything closer than 250 m. Values
    past 63.75 km are clamped to 255; wrapping them would show 64 km as 0."""
    if metres == 0:
        return 0
    if metres < 250:
        return 1
    return min(255, metres // 250)


# --------------------------------------------------------------------
# Frame validation and protocol detection
# --------------------------------------------------------------------

def frame_is_valid(mode, port, data):
    """Only well-formed field tester frames are processed. Other devices in the
    same application send on the same ports (a button sending 2 bytes on fPort 1
    once stopped the service), so nothing reads a byte before this check."""
    if port == 1:
        return len(data) == 10
    if port == 11:
        return mode != 'v2' and len(data) == 11
    if port == 5:
        return mode != 'v1' and len(data) >= 7
    return False


def shape_evidence(data):
    """What a 10-byte fPort 1 frame says about its protocol by its shape alone.

    The classic (v1) firmware only builds a frame with a real fix: HDOP below 2.0
    (byte 8 is HDOP x 10, so 0-19) and more than 5 satellites (byte 9), at a
    position other than (0,0). A forced uplink before the first fix sends the
    zeroed frame. Anything else cannot come from it and is v2, whose bytes 8-9
    hold a sequence id instead.

    Byte 8 is 0 when the receiver reports HDOP below 0.1, which can happen at
    first fix, and it is also what a v2 device sends below sequence 256. That
    case is only weak evidence, so a later sequence mismatch can undo it.

    Returns None for frames a v1 device can send, else (protocol, strength)."""
    if not any(data):
        return None
    if not any(data[0:6]):
        return ('v2', STRONG)
    if data[8] >= 20 or data[9] <= 5:
        return ('v2', STRONG)
    if data[8] == 0:
        return ('v2', WEAK)
    return None


def new_record():
    return {
        'protocol': None,    # None until decided, then 'v1' or 'v2'
        'strength': 0,       # strength of the evidence behind the decision
        'last_fcnt': 0,
        'prev': None,        # (fcnt, sequence id) of the last valid fPort 1 frame
        'matches': 0,        # consecutive frames whose sequence followed fcnt
        'dl_seq': 0,         # 12-bit downlink counter of v2 replies
        'window': [],        # last distinct sequence ids, for packet loss
        'label': None,
        'label_count': 0,    # sequence ids received since the label test started
    }


def get_record(devices, key, fcnt):
    """Per-device record, kept in memory only. A frame counter going back means
    the device rejoined or restarted, so what we knew about it no longer holds."""
    record = devices.get(key)
    if record is not None and fcnt < record['last_fcnt']:
        logging.debug("[DETECT] Frame counter of %s went back (%d -> %d), starting over"
                      % (key, record['last_fcnt'], fcnt))
        record = None
    if record is None:
        record = new_record()
        devices[key] = record
    record['last_fcnt'] = fcnt
    return record


def decide(record, key, protocol, strength, evidence):
    if strength < record['strength']:
        return
    if protocol != record['protocol']:
        logging.info("[DETECT] Device %s detected as %s (%s)" % (key, protocol, evidence))
    record['protocol'] = protocol
    record['strength'] = strength


def detect_protocol(record, key, port, fcnt, data):
    if port == 5:
        # Only v2 devices send labels. A label may restart their sequence ids,
        # so the next frame must not be compared with the ones before it.
        decide(record, key, 'v2', STRONG, 'port')
        record['prev'] = None
        record['matches'] = 0
        return
    if port == 11:
        decide(record, key, 'v1', STRONG, 'port')
        return

    seq = (data[8] << 8) | data[9]
    shape = shape_evidence(data)
    if shape:
        decide(record, key, shape[0], shape[1], 'shape' if shape[1] == STRONG else 'hdop-zero')

    # A v2 sequence id moves in lockstep with the frame counter; the HDOP and
    # satellite bytes of a v1 frame almost never do. Two matching steps in a row
    # mean v2, one mismatch means v1. A repeated frame counter (a confirmed
    # uplink delivered twice) says nothing.
    if (shape is None or shape[1] == WEAK) and record['prev'] is not None:
        prev_fcnt, prev_seq = record['prev']
        delta = fcnt - prev_fcnt
        if delta > 0:
            if (seq - prev_seq) % 65536 == delta % 65536:
                record['matches'] += 1
                if record['matches'] >= 2:
                    decide(record, key, 'v2', WEAK, 'sequence')
            else:
                record['matches'] = 0
                decide(record, key, 'v1', WEAK, 'sequence')
    record['prev'] = (fcnt, seq)


# --------------------------------------------------------------------
# Packet loss (v2)
# --------------------------------------------------------------------

def update_window(record, seq):
    """Add a v2 sequence id to the packet-loss window.

    Ids are compared modulo 65536 so the wrap from 65535 to 0 continues the
    span. A repeated id (a retry) is answered but not counted twice, which
    would otherwise make the loss negative. An id behind the newest one means
    the device restarted its sequence, so the window starts again."""
    window = record['window']
    if window:
        ahead = (seq - window[-1]) % 65536
        if ahead == 0 or seq in window:
            return
        if ahead >= 32768:
            window.clear()
    window.append(seq)
    if len(window) > PLR_WINDOW:
        window.pop(0)
    record['label_count'] += 1


def window_plr(window):
    """Packet loss over the window, in tenths of a percent (integer arithmetic,
    so both implementations truncate identically)."""
    if len(window) < 2:
        return 0
    span = ((window[-1] - window[0]) % 65536) + 1
    return constrain((span - len(window)) * 1000 // span, 0, 1000)


# --------------------------------------------------------------------
# Replies
# --------------------------------------------------------------------

def process_v1(data, port, fcnt, gateways):
    """Classic reply: fPort 2 for fPort 1 frames, fPort 12 for fPort 11 frames."""
    output = {'protocol': 'v1', 'num_gateways': len(gateways)}
    output['hdop'] = data[8] / 10
    output['sats'] = data[9]
    output['has_gps'] = (output['hdop'] <= 2) and (output['sats'] >= 5)

    position = None
    if output['has_gps']:
        position = decode_position(data)
        output['latitude'], output['longitude'] = position
        output['altitude'] = ((data[6] << 8) + data[7]) - 1000

    min_distance = MAX_DISTANCE if output['has_gps'] else MIN_DISTANCE
    max_distance = MIN_DISTANCE
    min_rssi = MAX_RSSI
    max_rssi = MIN_RSSI
    for gateway in gateways:
        if gateway['rssi'] is not None:
            min_rssi = min(min_rssi, gateway['rssi'])
            max_rssi = max(max_rssi, gateway['rssi'])
        if position and gateway['location']:
            distance = haversine_distance(position, gateway['location'])
            min_distance = min(min_distance, distance)
            max_distance = max(max_distance, distance)

    output['min_distance'] = min_distance
    output['max_distance'] = max_distance
    output['min_rssi'] = min_rssi
    output['max_rssi'] = max_rssi

    if port == 1:
        # 250 m steps from 1 to 128, as in the original service definition
        lo = constrain(half_up(min_distance / 250.0), 1, 128) if output['has_gps'] else 0
        hi = constrain(half_up(max_distance / 250.0), 1, 128) if output['has_gps'] else 0
        output['buffer'] = [
            fcnt % 256,
            int(min_rssi + 200) % 256,
            int(max_rssi + 200) % 256,
            lo,
            hi,
            len(gateways) % 256,
        ]
        output['port'] = 2
    else:
        # higher resolution: 10 m steps in two bytes each
        lo = constrain(half_up(min_distance / 10.0), 1, 65535) if output['has_gps'] else 0
        hi = constrain(half_up(max_distance / 10.0), 1, 65535) if output['has_gps'] else 0
        output['buffer'] = [
            fcnt % 256,
            int(min_rssi + 200) % 256,
            int(max_rssi + 200) % 256,
            (lo >> 8) & 0xFF, lo & 0xFF,
            (hi >> 8) & 0xFF, hi & 0xFF,
            len(gateways) % 256,
        ]
        output['port'] = 12
    return output


def process_v2(data, gateways, record):
    """v2 data reply on fPort 3 (11 bytes): PLR, best gateway RSSI, min/max
    distance, gateway count + downlink counter, best gateway SNR and the last
    three bytes of its EUI."""
    output = {'protocol': 'v2', 'port': 3, 'num_gateways': len(gateways)}
    output['seq'] = (data[8] << 8) | data[9]
    output['has_gps'] = any(data[0:6])
    position = decode_position(data) if output['has_gps'] else None
    if position:
        output['latitude'], output['longitude'] = position
        output['altitude'] = ((data[6] << 8) + data[7]) - 1000

    plr = window_plr(record['window'])

    # best gateway by a composite of SNR and RSSI
    best = None
    best_score = None
    for gateway in gateways:
        rssi = gateway['rssi'] if gateway['rssi'] is not None else MIN_RSSI
        score = gateway['snr'] * 12 + rssi
        if best_score is None or score > best_score:
            best, best_score = gateway, score
    if best:
        best_rssi = int(best['rssi'] if best['rssi'] is not None else MIN_RSSI)
        best_snr = best['snr']
        best_eui = eui_to_bytes(best['eui'])
    else:
        best_rssi = MIN_RSSI
        best_snr = 0.0
        best_eui = bytes(8)

    min_distance = 0
    max_distance = 0
    if position:
        distances = [haversine_distance(position, g['location']) for g in gateways if g['location']]
        if distances:
            min_distance = min(distances)
            max_distance = max(distances)

    record['dl_seq'] = (record['dl_seq'] + 1) % 4096
    dl_seq = record['dl_seq']
    gw_count = min(len(gateways), 15)

    output.update({'plr': plr, 'best_rssi': best_rssi, 'best_snr': best_snr, 'dl_seq': dl_seq,
                   'min_distance': min_distance, 'max_distance': max_distance})
    output['buffer'] = [
        (plr >> 8) & 0xFF,
        plr & 0xFF,
        (best_rssi + 200) & 0xFF,
        encode_v2_distance(min_distance),
        encode_v2_distance(max_distance),
        ((gw_count << 4) | (dl_seq >> 8)) & 0xFF,
        dl_seq & 0xFF,
        int(best_snr) & 0xFF,
        best_eui[5],
        best_eui[6],
        best_eui[7],
    ]
    return output


def process_v2_label(data, record, key):
    """fPort 5: a label test starts (flag set) or ends (flag clear, with the
    number of frames sent). Every label frame is answered with the version
    string on fPort 10; the device repeats its boot handshake until it gets it."""
    label = bytes(data[0:6]).rstrip(b'\x00').decode('utf-8', 'replace')
    if (data[6] >> 7) & 0x01:
        record['window'] = []
        record['label'] = label
        record['label_count'] = 0
        logging.debug("[V2] Device %s started label test %s" % (key, label))
    else:
        sent = data[6] & 0x7F
        if sent > 0:
            received = record['label_count']
            final = constrain((sent - received) * 1000 // sent, 0, 1000)
            logging.info("[V2] Device %s label test %s ended: %d sent, %d received, PLR %d.%d%%"
                         % (key, label, sent, received, final // 10, final % 10))
        record['label'] = None
    return {'protocol': 'v2', 'port': 10, 'buffer': list(VERSION_BYTES)}


def handle_uplink(mode, devices, uplink):
    """Validate one normalized uplink, update the device record, and build the
    reply. Returns a dict with 'port' and 'buffer', or None to stay silent."""
    key = uplink['key']
    port = uplink['port']
    fcnt = uplink['fcnt']
    data = uplink['data']
    gateways = uplink['gateways']

    if not frame_is_valid(mode, port, data):
        logging.debug("[MAIN] Ignoring fPort %d frame of %d bytes from %s" % (port, len(data), key))
        return None

    if mode == 'v1':
        return process_v1(data, port, fcnt, gateways)

    record = get_record(devices, key, fcnt)
    if port == 1:
        # Kept whatever the decision, so PLR is right as soon as v2 is known.
        update_window(record, (data[8] << 8) | data[9])
    if mode == 'auto':
        detect_protocol(record, key, port, fcnt, data)

    if port == 5:
        return process_v2_label(data, record, key)
    if port == 11:
        return process_v1(data, port, fcnt, gateways)
    if mode == 'v2' or record['protocol'] == 'v2':
        return process_v2(data, gateways, record)
    # v1 or not decided yet: a v2 device ignores a v1 reply, so this is safe
    return process_v1(data, port, fcnt, gateways)


# --------------------------------------------------------------------
# LNS parsers: envelope -> normalized uplink, reply -> envelope
# --------------------------------------------------------------------

def parse_tts3(topic, body):
    """The Things Stack v3 uplink."""
    uplink = body.get('uplink_message')
    if not isinstance(uplink, dict):
        return None
    port = uplink.get('f_port')
    fcnt = uplink.get('f_cnt', 0)  # left out of the JSON when it is 0
    if not is_int(port) or not is_int(fcnt) or fcnt < 0:
        return None
    data = decode_base64(uplink.get('frm_payload', ''))
    if data is None:
        return None
    ids = as_dict(body.get('end_device_ids'))
    key = first_text(ids.get('dev_eui'), ids.get('device_id'))
    if key is None:
        return None
    rx = uplink.get('rx_metadata')
    gateways = [make_gateway(g.get('rssi'), g.get('snr'), as_dict(g.get('gateway_ids')).get('eui'), g.get('location'))
                for g in (rx if isinstance(rx, list) else []) if isinstance(g, dict)]
    logging.debug("[TTS3] Received port %d: 0x%s" % (port, binascii.hexlify(data).decode('utf-8')))
    return {'key': key, 'port': int(port), 'fcnt': int(fcnt), 'data': data, 'gateways': gateways}


def downlink_tts3(config, topic, uplink, port, buffer):
    # Replace only the trailing /up: an application or device id may start with "up".
    if not topic.endswith('/up'):
        return None
    # replace (not push) keeps at most one pending reply per device, so a reply
    # that misses its receive window never queues stale data for the next one
    return topic[:-len('/up')] + '/down/replace', json.dumps({
        'downlinks': [{
            'f_port': port,
            'frm_payload': b64(buffer),
            'priority': 'HIGH'
        }]
    })


def parse_cs34(topic, body):
    """ChirpStack v3 and v4 uplink (v4 has deviceInfo), also used for the RAK LNS."""
    port = body.get('fPort')
    fcnt = body.get('fCnt', 0)
    if not is_int(port) or not is_int(fcnt) or fcnt < 0:
        return None
    data = decode_base64(body.get('data', ''))
    if data is None:
        return None
    version = 4 if 'deviceInfo' in body else 3
    info = as_dict(body.get('deviceInfo'))
    match = re.search(r'/device/([0-9a-fA-F]+)/', topic or '')
    key = first_text(match.group(1) if match else None, info.get('devEui'), body.get('devEUI'))
    if key is None:
        return None
    rx = body.get('rxInfo')
    rx = [g for g in (rx if isinstance(rx, list) else []) if isinstance(g, dict)]
    if version == 4:
        gateways = [make_gateway(g.get('rssi'), g.get('snr'), g.get('gatewayId'), g.get('location')) for g in rx]
        dev_eui = first_text(info.get('devEui'), key)
    else:
        gateways = [make_gateway(g.get('rssi'), g.get('loRaSNR'), g.get('gatewayID'), g.get('location')) for g in rx]
        dev_eui = key
    logging.debug("[CS34] ChirpStack v%d port %d: 0x%s" % (version, port, binascii.hexlify(data).decode('utf-8')))
    return {'key': key, 'port': int(port), 'fcnt': int(fcnt), 'data': data, 'gateways': gateways,
            'dev_eui': dev_eui}


def downlink_cs34(config, topic, uplink, port, buffer):
    for up_suffix, down_suffix in (('/event/up', '/command/down'), ('/rx', '/tx')):
        if topic.endswith(up_suffix):
            return topic[:-len(up_suffix)] + down_suffix, json.dumps({
                'confirmed': False,
                'fPort': port,
                'data': b64(buffer),
                'devEui': uplink['dev_eui']
            })
    return None


def parse_aws(topic, body):
    """AWS IoT Core for LoRaWAN uplink. Its gateway metadata carries no location."""
    lora = as_dict(as_dict(body.get('WirelessMetadata')).get('LoRaWAN'))
    port = lora.get('FPort')
    fcnt = lora.get('FCnt', 0)
    if not is_int(port) or not is_int(fcnt) or fcnt < 0:
        return None
    data = decode_base64(body.get('PayloadData', ''))
    if data is None:
        return None
    key = first_text(lora.get('DevEui'), body.get('WirelessDeviceId'))
    if key is None:
        return None
    rx = lora.get('Gateways')
    gateways = [make_gateway(g.get('Rssi'), g.get('Snr'), g.get('GatewayEui'), None)
                for g in (rx if isinstance(rx, list) else []) if isinstance(g, dict)]
    logging.debug("[AWS] Received port %d: 0x%s" % (port, binascii.hexlify(data).decode('utf-8')))
    return {'key': key, 'port': int(port), 'fcnt': int(fcnt), 'data': data, 'gateways': gateways,
            'device_id': first_text(body.get('WirelessDeviceId')) or ''}


def downlink_aws(config, topic, uplink, port, buffer):
    downlink_topic = config.get('mqtt.downlink_topic')
    if not downlink_topic:
        logging.error("[AWS] mqtt.downlink_topic not configured, cannot send downlink")
        return None
    return downlink_topic, json.dumps({
        'deviceID': uplink['device_id'],
        'confirmed': False,
        'fPort': port,
        'data': b64(buffer)
    })


PARSERS = {
    'TTS': (parse_tts3, downlink_tts3),
    'CS':  (parse_cs34, downlink_cs34),
    'RAK': (parse_cs34, downlink_cs34),
    'AWS': (parse_aws, downlink_aws),
}
PARSER_LABELS = {
    'TTS': "The Things Stack v3",
    'CS':  "ChirpStack v3+",
    'RAK': "RAK LNS",
    'AWS': "AWS IoT Core",
}
PARSER_ALIASES = {
    'TheThingsStack_v3': 'TTS',
    'ChirpStack_v3+':    'CS',
}
DEFAULT_UPLINK_TOPICS = {
    'TTS': 'v3/+/devices/+/up',
    'CS':  'application/+/device/+/event/up',
    'RAK': 'application/+/device/+/rx',
    'AWS': None,
}


def handle_message(config, parser_type, mode, devices, topic, payload):
    """Turn one MQTT message into the downlinks to publish: a list of (topic,
    payload) with at most one entry. Nothing a single message contains may stop
    the service, so any failure is logged and the message is dropped."""
    try:
        if isinstance(payload, (bytes, bytearray)):
            # Invalid UTF-8 is replaced, as Node-RED does when it decodes a Buffer.
            payload = payload.decode('utf-8', 'replace')
        try:
            body = json.loads(payload)
        except ValueError:
            logging.debug("[MAIN] Ignoring a message that is not JSON on %s" % topic)
            return []
        if not isinstance(body, dict):
            return []

        parse, build_downlink = PARSERS[parser_type]
        uplink = parse(topic, body)
        if uplink is None:
            return []
        reply = handle_uplink(mode, devices, uplink)
        if reply is None:
            return []
        logging.debug("[MAIN] Reply for %s: %s" % (uplink['key'], reply))
        downlink = build_downlink(config, topic, uplink, reply['port'], reply['buffer'])
        return [downlink] if downlink else []
    except Exception:
        logging.exception("[MAIN] Error while handling a message on %s" % topic)
        return []


def read_protocol_mode(config):
    value = config.get('device.protocol')
    if value is None or not str(value).strip():
        return DEFAULT_PROTOCOL
    value = str(value).strip().lower()
    if value not in PROTOCOL_MODES:
        raise ValueError("Unknown device.protocol '%s' (use auto, v1 or v2)" % value)
    return value


# --------------------------------------------------------------------
# MQTT
# --------------------------------------------------------------------

def mqtt_on_connect(client, userdata, flags, rc):
    # paho does not restore subscriptions after a reconnect on a clean session,
    # so subscribing only once would leave the service connected but deaf.
    if rc == 0:
        logging.info("[MQTT] Connected, subscribing to %s" % userdata['topic'])
        client.subscribe(userdata['topic'])
    else:
        logging.error("[MQTT] Connection refused (rc=%s)" % rc)


def mqtt_on_message(client, userdata, msg):
    # An exception escaping this callback would kill paho's network loop.
    try:
        logging.debug("[MQTT] Received for %s" % msg.topic)
        results = handle_message(userdata['config'], userdata['parser'], userdata['mode'],
                                 userdata['devices'], msg.topic, msg.payload)
        for (topic, payload) in results:
            logging.debug("[MQTT] Topic: %s" % topic)
            logging.debug("[MQTT] Payload: %s" % payload)
            client.publish(topic, payload)
    except Exception:
        logging.exception("[MQTT] Error while answering a message on %s" % msg.topic)


def main():

    # load configuration file
    config = Config()

    # set logging level based on settings (10=DEBUG, 20=INFO, ...)
    level = config.get("logging.level", logging.DEBUG)
    logging.basicConfig(format='[%(asctime)s] %(message)s', level=level)
    logging.debug("[MAIN] Setting logging level to %d" % level)

    # protocol mode: auto, v1 or v2
    try:
        mode = read_protocol_mode(config)
    except ValueError as e:
        logging.error("[MAIN] %s" % e)
        sys.exit(1)
    logging.info("[MAIN] Protocol mode: %s" % mode)

    # configure parser
    parser_type = config.get('parser.type', 'TTS')
    parser_type = PARSER_ALIASES.get(parser_type, parser_type)
    if parser_type not in PARSERS:
        logging.error("[MAIN] Unknown parser type %s" % parser_type)
        sys.exit(1)
    logging.debug("[MAIN] Using %s parser" % PARSER_LABELS[parser_type])

    uplink_topic = config.get('mqtt.uplink_topic') or config.get('mqtt.topic') or DEFAULT_UPLINK_TOPICS[parser_type]
    if not uplink_topic:
        logging.error("[MAIN] mqtt.uplink_topic not configured and no default for parser type %s" % parser_type)
        sys.exit(1)

    userdata = {
        'config': config,
        'parser': parser_type,
        'mode': mode,
        'devices': {},  # per-device records, in memory only
        'topic': uplink_topic,
    }
    mqtt_client = MQTTClient(
        config.get('mqtt.server', 'localhost'),
        int(config.get('mqtt.port', 1883)),
        config.get('mqtt.username'),
        config.get('mqtt.password'),
        userdata=userdata
    )
    mqtt_client.on_connect = mqtt_on_connect
    mqtt_client.on_message = mqtt_on_message

    # The network loop runs in this thread: if anything escapes it, the process
    # ends with an error and its supervisor (Docker's restart policy, systemd...)
    # starts it again, instead of it staying alive without answering.
    try:
        mqtt_client.loop_forever()
    except Exception:
        logging.exception("[MAIN] MQTT loop stopped, exiting")
        sys.exit(1)

if (__name__ == '__main__'):
    main()
