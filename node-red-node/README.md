@rakwireless/field-tester-server
================================

A [Node-RED](http://nodered.org) node to process and report LoRaWAN gateway coverage data to Field Tester devices like the RAK10701 Field Tester, the RAK10701 Field Tester Plus and the RAK7590 Field Tester Pad. It's an implementation of Paul Pinault [backend service](https://github.com/disk91/WioLoRaWANFieldTester/blob/master/doc/DEVELOPMENT.md).

[![version](https://img.shields.io/npm/v/@rakwireless/field-tester-server.svg?logo=npm)](https://www.npmjs.com/package/@rakwireless/field-tester-server)
[![downloads](https://img.shields.io/npm/dm/@rakwireless/field-tester-server.svg)](https://www.npmjs.com/package/@rakwireless/field-tester-server)

---

## Install

The easiest way to install this node from Node-RED is to go to the top right menu (three horizontal lines) and then select `Manage palette` option. Then select the `Install` tab and search for **@rakwireless/field-tester-server**. Click on the small `install` button next to the node. 

You can also install it manually on your Node-RED server by running the following command in your Node-RED user directory, typically `~/.node-red`:

```
npm install "@rakwireless/field-tester-server"
```

Finally, you can also install it from the source code (this repository), again from the Node-RED user directory:

```
npm install "path-to-workspace/field-tester-server/node-red-node"
```

Once installed the node will be available from the node library under the `rakwireless` section.

## Usage
 
The node is pretty self explanatory. The node exposes three properties: the name, the parser and the protocol. The name, like with every other node in Node-RED, lets you identify the node in your flow. The parser lets you specify what kind of input the node should expect. The protocol tells the node which devices to answer:

* **Auto**: works out the protocol of each device from its uplinks, so classic RAK10701 devices (v1) and Field Tester Pad / Plus devices (v2) can share the same application. New nodes use this.
* **v1**: classic RAK10701 protocol only (uplinks on fPort 1 or 11, replies on fPort 2 or 12). Use it for third-party testers that speak this protocol.
* **v2**: Field Tester Pad / Plus protocol only (handshake on fPort 5, data on fPort 1, replies on fPort 10 and 3).

See the [Protocols](../README.md#protocols) section of the main README for the frame formats and how Auto decides. Each decision is written to the Node-RED log.

**Upgrading from 0.2.x:** nodes saved with an earlier version have no protocol and keep answering v1 devices only, exactly as before. Open the node and select Auto to serve both kinds of device.

The node expects an application that contains only field testers. Frames of the wrong length or on other ports are ignored, and a message that cannot be processed is reported as an error (which a Catch node can pick up) without stopping the node.

![Node-RED flow](assets/flow.png)

### Input

Depending on the "Parser" option in the node configuration, the node expects a certain payload as input:

* **The Things Stack v3**: feed the node directly to the output of an *mqtt in* node connected to an instance of The Things Stack (like TTN). The payload can be a parsed object, a JSON string or a buffer.
* **ChirpStack v3 or v4**: feed the node directly to the output of an *mqtt in* node connected to an instance of ChirpStack. This will work also for the embedded server in RAKwireless gateways.
* **Raw data**: the node expects a specific input format, see below.

The format for the **Raw data** parser must be:

* port: 1 (default) or 11 for v1 devices (11 gives a higher precision, 10m), 1 or 5 for v2 devices
* bytes: array with the device payload (10 bytes on port 1, 11 on port 11, at least 7 on port 5)
* uplink_counter: the uplink frame counter
* deveui: optional device identifier, so the node can tell several devices apart (all messages without it share one record)
* gateways: array of gateways, each gateway object must have:
    * rssi: signal quality as received by that gateway
    * snr: optional signal-to-noise ratio (used in v2 replies)
    * eui: optional gateway EUI (used in v2 replies)
    * location: object with latitude and longitude properties with the location of the gateway

Example:

```
{
    "bytes": [0x1d, 0x63, 0x67, 0x81, 0xdc, 0x67, 0x04, 0x41, 0x08, 0x0b],
    "uplink_counter": 13,
    "deveui": "70B3D57ED0000001",
    "gateways": [
        { "rssi": -119, "location": { "latitude": 41.42, "longitude": 2.13 } },
        { "rssi": -108, "location": { "latitude": 41.30, "longitude": 2.22 } }
    ]
}
```

### Output

Again, depending on the parser used the output will change to match the specific LNS downlink format. For the The Things Stack and ChirpStack parsers the node will take care not only of the payload format but also of the default topic, so you can feed the output directly to an *mqtt out* node connected to the same broker.

For the **Raw data** parser, the node will output all the parsed information along with processed information to the payload, including the `protocol` used, the reply `port` and the reply `buffer`. It's up to the user to format it further. An example of the output payload for a v1 device can be:

```
{
    "protocol":"v1",
    "port":2,
    "has_gps":true,
    "latitude":41.6014325,
    "longitude":2.6221077,
    "altitude":95,
    "accuracy":0.8,
    "hdop":0.6,
    "sats":15,
    "num_gateways":2,
    "min_distance":19,
    "max_distance":120,
    "min_rssi":-104,
    "max_rssi":-98,
    "buffer":[36,96,102,0,1,2]
}
```

When using the higher resolution (port 11), <code>min_distance</code> and <code>max_distance</code> are reported in the <code>buffer</code> as 2 bytes each (10m resolution).

Please note that, according to the original definition of the service, the distances (`min_distance` and `max_distance`) are values from 1 to 128 (so 250m to 32km, since they mean 250m steps). 

For a v2 device the reply is either the version string on port 10 (answering a port 5 label) or 11 bytes on port 3:

```
{
    "protocol":"v2",
    "port":3,
    "seq":118,
    "has_gps":true,
    "latitude":41.6014325,
    "longitude":2.6221077,
    "altitude":95,
    "plr":0,
    "best_rssi":-71,
    "best_snr":14.75,
    "dl_seq":110,
    "num_gateways":2,
    "min_distance":119,
    "max_distance":320,
    "buffer":[0,0,129,1,1,32,110,14,0,0,1]
}
```

## Contribute

There are several ways to contribute to this project. You can [report](http://github.com/rakwireless/field-tester-server/issues) bugs or [ask](http://github.com/rakwireless/field-tester-server/issues) for new features directly on GitHub.
You can also submit your own new features of bug fixes via a [pull request](http://github.com/rakwireless/field-tester-server/pr).

## License

This project is licensed under [Apache 2.0](http://www.apache.org/licenses/LICENSE-2.0) license.
