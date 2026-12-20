# wattpilot-mqtt-bridge

Docker bridge from the **Fronius Wattpilot (Flex)** wallbox to **MQTT**. The wallbox has no local
HTTP/JSON API, only a WebSocket (`ws://<host>/ws`, bcrypt login on the Flex). The bridge logs in, publishes
the wallbox state to an MQTT broker and, if enabled, accepts commands from there. Any MQTT client can use
it, for example Home Assistant, Node-RED, openHAB or FHEM (see [docs/fhem.md](docs/fhem.md) for a FHEM
`MQTT2_DEVICE` example).

The bridge is a thin wrapper around [`wattpilot-api`](https://github.com/tinkerologie/wattpilot-api)
1.6.1 (Apache-2.0, pinned in `requirements.txt`). It reuses the library's `Wattpilot` client and
`MqttBridge`, but not the interactive `wattpilotshell`: that needs a TTY and always executes `…/set` commands.

## Behaviour

- **Read-only by default.** The bridge does not subscribe to `…/set`; commands on the broker are ignored.
  `WATTPILOT_WRITE_ENABLED=true` enables writes (start/stop charging, current, mode). Leave it off until
  you want that.
- **Password via environment or file.** `WATTPILOT_PASSWORD` (e.g. in a private `.env`) or `WATTPILOT_PASSWORD_FILE`
  (Docker secret, `docker-compose.secret.yml`). If `WATTPILOT_PASSWORD_FILE` is set, it wins; otherwise
  `WATTPILOT_PASSWORD`; otherwise `/run/secrets/wattpilot_password` if it exists. The password is never logged;
  error messages name only the file path.
- **No login retry loop.** If the wallbox rejects the login, the bridge logs it once, stays idle and does
  not try again (avoids lock-outs). Fix the file and restart.
- Wallbox connection loss: the library reconnects with backoff. Broker loss: with `wattpilot-api` 1.9 the
  library reconnects to the broker with backoff and the bridge publishes `available` and all properties again;
  a failed publish still ends the process (code 1) so Docker restarts it. MQTT last will sets
  `<base>/available` to `offline`.
- `<base>/available` follows the wallbox connection (retained): `offline` from the start until the login
  succeeded and the properties are known, `offline` again as soon as the connection to the wallbox drops,
  `online` after the reconnect. Last published values stay as retained messages; evaluate `available`.
  The reconnect pauses of `wattpilot-api` (5 s up to 300 s) are unchanged. A silently lost WLAN link is
  noticed only after the WebSocket ping timeout (about 40 s).
- State is published retained on start and on every change.

## Setup

```sh
# Option A: password in a private .env (ignored by Git)
cp .env.example .env   # then set WATTPILOT_PASSWORD and WATTPILOT_HOST in .env
# Option B: Docker secret file (wins over WATTPILOT_PASSWORD); readable by uid 65532
mkdir secrets && umask 077 && printf "%s" "<wattpilot password>" > secrets/wattpilot_password
sudo chown 65532 secrets/wattpilot_password
#   docker compose -f docker-compose.yml -f docker-compose.secret.yml up -d
cp docker-compose.override.yml.example docker-compose.override.yml   # join an existing Docker network, set the broker URL
docker compose up -d --build
```

For local tests without a wallbox: `docker compose -f docker-compose.yml -f docker-compose.test.yml up --build`
starts a fake wallbox (`tests/mock_wattpilot.py`), Mosquitto and the bridge. `docker-compose.mqtt.yml`
adds only a Mosquitto.

## Configuration

| Variable | Default | Meaning |
| --- | --- | --- |
| `WATTPILOT_HOST` | – | Wallbox host/IP (required) |
| `WATTPILOT_PASSWORD` | – | Wallbox password (alternative to the file) |
| `WATTPILOT_PASSWORD_FILE` | `/run/secrets/wattpilot_password` if present | Password file; wins over `WATTPILOT_PASSWORD` |
| `MQTT_URL` | `mqtt://fhem:1883` | Broker URL, set it to your broker (no TLS, no credentials in the URL) |
| `MQTT_USERNAME` (alias `MQTT_USER`), `MQTT_PASSWORD` or `MQTT_PASSWORD_FILE` | – | Optional broker login, user and password together. `MQTT_PASSWORD_FILE` wins over `MQTT_PASSWORD`; `MQTT_USERNAME` over `MQTT_USER` |
| `MQTT_CLIENT_ID` | `wattpilot2mqtt` | MQTT client id |
| `MQTT_TOPIC_BASE` | `wattpilot` | Base topic |
| `MQTT_PROPERTIES` | `nrg car wh eto amp alw lmo err frc psm ftt fte esk cco fre fwv rssi` (optional override) | Published properties |
| `WATTPILOT_WRITE_ENABLED` | `false` | Allow `…/set` |
| `WATTPILOT_LOG_CHANGES` | `false` | Log property changes (diagnosis, sensitive values hidden) |
| `LOG_LEVEL` | `info` | |

## Topics

All topics are below `<base>` (`MQTT_TOPIC_BASE`, default `wattpilot`) and retained unless noted.

| Topic | Direction | Meaning |
| --- | --- | --- |
| `<base>/available` | read | `online` / `offline` (follows the wallbox connection) |
| `<base>/properties/<name>/state` | read | value of a published property (see below) |
| `<base>/properties/<name>/set` | write | set a writable property (needs `WATTPILOT_WRITE_ENABLED=true`) |
| `<base>/nexttrip/departure/set`, `…/energy/set`, `…/continue/set` | write | next trip, see below |
| `<base>/refresh/set` | command | publish the last known state again, see below |

Values are plain text; boolean and array properties are JSON (`true`/`false`, `[1, 2]`), properties with
a value map are published by name (for example `car` as `Idle`, `Charging`, `WaitCar`, `Complete`, `lmo`
as `Default`, `Awattar`, `AutomaticStop`). `nrg` also yields the split values `nrg_ul1` ... `nrg_ptotal`
(voltages, currents, powers in W, power factors).

Default `MQTT_PROPERTIES` (`nrg car wh eto amp alw lmo err frc psm ftt fte esk cco fre fwv rssi`):

| Property | Meaning |
| --- | --- |
| `nrg` | electrical values (array) plus split values such as `nrg_ptotal` (W) |
| `car` | car state |
| `wh`, `eto` | energy of the current session / total, in Wh |
| `amp` | charging current limit, A |
| `alw` | charging allowed |
| `lmo` | logic mode (`Default`, `Awattar`, `AutomaticStop`) |
| `err` | error state |
| `frc` | force state (`Neutral`, `Off`, `On`) |
| `psm` | phase switch mode (`Auto`, `Force_1`, `Force_3`) |
| `ftt`, `fte` | next trip: departure (seconds since midnight, raw) and minimum energy (Wh) |
| `esk` | next trip unit in the app: `true` = kWh, `false` = km |
| `cco` | car consumption (kWh/100 km), used by the app to convert km |
| `fre` | next trip "continue charging" (see below) |
| `fwv` | firmware version |
| `rssi` | WLAN signal strength, dBm |

Writable through `<base>/properties/<name>/set`: the properties the library marks as read/write, for example
`amp`, `lmo`, `frc`, `psm`, `esk`, `cco`. `ftt`, `fte` and `fre` are written only through the `nexttrip/*`
topics; the generic topic rejects them (`wattpilot-api` 1.9 marks them writable, the bridge blocks them).

## Next trip, refresh and change log

**Next trip** (only with `WATTPILOT_WRITE_ENABLED=true`; otherwise these topics are not subscribed):

| Topic | Payload | Effect |
| --- | --- | --- |
| `<base>/nexttrip/departure/set` | `HH:MM` (00:00-23:59, strict) | writes `ftt` (seconds since midnight) |
| `<base>/nexttrip/energy/set` | kWh, decimal point or comma, 0-100 | writes `fte` in **Wh** (`21.6` -> `21600`), `esk` is not touched |
| `<base>/nexttrip/continue/set` | `true`/`false` (also `1`/`0`, `on`/`off`, any case) | writes `fre` ("Laden fortsetzen") as boolean |

Invalid payloads are rejected and logged; a command the wallbox refuses is logged and does not stop the bridge.
`wattpilot-api`'s `set_next_trip_energy` (kWh) is deliberately not used, `fte` is in Wh.

`fre`: from observation of a real wallbox it is the app setting "Laden fortsetzen" (next trip); it flips at the
switch times and `lps` changes 5 -> 6 with it. This is not documented by `wattpilot-api`, which lists `fre`
without description. The generic `properties/fre/set` topic rejects it
("not writable here"); only `nexttrip/continue/set` writes it. It is published in the default `MQTT_PROPERTIES`
(state topic `<base>/properties/fre/state`, `true`/`false`).

Daylight saving time: with `tds` = 1 or 2 and local summer time active, 3600 s are added to `ftt`.
`wattpilot-api` 1.6.1 intends this too but never applies it (its `dst()` check is always empty), so the
bridge does it. Set `TZ` (e.g. `Europe/Berlin`) in the container, otherwise UTC is assumed and no
correction happens. This rule is not yet verified against a real wallbox in summer.
`ftt` is published as the raw wallbox value (without the summer-time correction).

**Refresh:** any payload on `<base>/refresh/set` publishes all configured `MQTT_PROPERTIES` (and `available`)
again, retained, from the library's last known state. This is **not** a new query to the wallbox, only the
last state the bridge has seen. It helps, for example, after a subscriber (or broker) restart. It is always subscribed, also
without write access.

**`WATTPILOT_LOG_CHANGES`** (default `false`): diagnosis only. When `true`, every change of any wallbox
property (also those not in `MQTT_PROPERTIES`) is logged on INFO with name and new value, values over 60
characters are shortened. Values of sensitive properties (cloud key, WLAN/SSID/MAC data, cards, names
matching `wifi*`, `ssid*`, `pass*`, `pwd*`, `key*`, `token*`, `auth*`, `hash*` and more) are shown as
`<hidden>`. Initial values after a connect are not logged. Leave it off in normal operation.

## Development

`make verify` (needs Python 3.13 and the packages from `requirements.txt`) or `make test-docker`.
Releases: see `RELEASE_POLICY.md` (version in `VERSION`, image `ghcr.io/<owner>/wattpilot-mqtt-bridge`).

Runtime image: Python 3.13 on distroless (`python3-debian13`). `bcrypt` ships an abi3 wheel and works
there (checked), so no change from the base image of the other bridges was needed.
