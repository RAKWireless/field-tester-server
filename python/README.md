Python Field Tester Server
==========================

The Field Tester Server is a service to process and forward the coverage data for RAK10701 Field Tester, RAK10701 Field Tester Plus, RAK7590 Field Tester Pad, or compatible devices. It's an implementation of Paul Pinault [backend service](https://github.com/disk91/WioLoRaWANFieldTester/blob/master/doc/DEVELOPMENT.md).

This folder contains a python script that fetches the data from the Field Tester device directly from your LNS via MQTT, processes it and returns it as a downlink also via MQTT.

## Configuration

The script gets the configuration information from a `config.yml` file in the same folder. You have a template for that file in the `config.yml.sample` file. This configuration file has the following options:

* `mqtt` section
    * `server`: IP or hostname of the MQTT broker to connect to
    * `port`: port of the MQTT server (defaults to 1883)
    * `username`: username to use in the MQTT connection
    * `password`: password to use in the MQTT connection
    * `uplink_topic`: topic to subscribe to — defaults to the standard pattern for the configured parser type; required when `parser.type` is `AWS`
    * `downlink_topic`: topic to publish downlinks to — required when `parser.type` is `AWS`; not used by other parsers (downlink topic is derived from the uplink topic)
* `logging` section
    * `level`: logging level (10:debug, 20:info, 30:warning, 40:error)
* `parser` section
    * `type`: parser to use to decode the incoming JSON envelope:
        * `TTS` — The Things Stack / The Things Industries (TTN/TTI)
        * `CS` — ChirpStack v3 and v4
        * `RAK` — RAK LNS (same payload format as ChirpStack v3, different topic pattern)
        * `AWS` — AWS IoT Core for LoRaWAN
        * `TheThingsStack_v3`, `ChirpStack_v3+` — accepted as aliases for `TTS` and `CS`
* `device` section
    * `protocol`: device protocol to answer (see the [Protocols](../README.md#protocols) section of the main README):
        * `auto` — work out the protocol of each device from its uplinks (used by `config.yml.sample`)
        * `v1` — classic RAK10701 protocol only (fPort 1 and 11, replies on fPort 2 and 12)
        * `v2` — RAK7590 Field Tester Pad / RAK10701 Field Tester Plus protocol only (fPort 5 and 1, replies on fPort 10 and 3)

      **Without this setting the service answers v1 devices only**, as earlier versions did, so an existing configuration keeps working unchanged after an upgrade. Set `protocol: auto` (or `DEVICE_PROTOCOL=auto`) to serve both kinds of device. The protocol detected for each device is written to the log at info level.

All configuration keys can alternatively be set as environment variables. Replace dots and hyphens with underscores and use uppercase (e.g. `mqtt.uplink_topic` → `MQTT_UPLINK_TOPIC`).

## Usage

### Python virtual environment

The recommended way to run the script is by using a virtual environment to install the dependencies in `requirements.txt`. We have provided a custom `Makefile` to help you run it in an isolated python environment by:

```
make init
make run
```

You only need to run `make init` the first time. `make test` runs the shared test vectors in `../tests` against the script.

### Docker

You can also use docker to run the service isolated from your system. We have provided custom `Dockerfile` and `docker-compose.yml` files for this. Please check the `docker-compose.yml` file for an example on the different ways to configure the service (mount a `config.yml` file or use environment variables).

```
docker compose build
docker compose up
```

## Contribute

There are several ways to contribute to this project. You can [report](http://github.com/rakwireless/field-tester-server/issues) bugs or [ask](http://github.com/rakwireless/field-tester-server/issues) for new features directly on GitHub.
You can also submit your own new features of bug fixes via a [pull request](http://github.com/rakwireless/field-tester-server/pr).

## License

This project is licensed under [Apache 2.0](http://www.apache.org/licenses/LICENSE-2.0) license.
