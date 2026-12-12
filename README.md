# wattpilot-mqtt-bridge

Docker bridge from the **Fronius Wattpilot (Flex)** wallbox to MQTT, built for the `MQTT2_SERVER` of
[FHEM](https://fhem.de). The wallbox has no local HTTP/JSON API, only a WebSocket (`ws://<host>/ws`,
bcrypt login on the Flex), so FHEM cannot read it directly.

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
- Wallbox connection loss: the library reconnects with backoff. Broker loss: the process exits (code 1)
  and Docker restarts it. MQTT last will sets `<base>/available` to `offline`.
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
cp docker-compose.override.yml.example docker-compose.override.yml   # smarthome network + FHEM broker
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
| `MQTT_URL` | `mqtt://fhem:1883` | Broker (no TLS, no credentials in the URL) |
| `MQTT_USERNAME` (alias `MQTT_USER`), `MQTT_PASSWORD` or `MQTT_PASSWORD_FILE` | – | Optional broker login, user and password together. `MQTT_PASSWORD_FILE` wins over `MQTT_PASSWORD`; `MQTT_USERNAME` over `MQTT_USER` |
| `MQTT_CLIENT_ID` | `wattpilot2mqtt` | MQTT client id |
| `MQTT_TOPIC_BASE` | `wattpilot` | Base topic |
| `MQTT_PROPERTIES` | `nrg car wh eto amp alw lmo err` | Published properties |
| `WATTPILOT_WRITE_ENABLED` | `false` | Allow `…/set` |
| `LOG_LEVEL` | `info` | |

## Topics and FHEM readings

Topics: `<base>/available` (`online`/`offline`), `<base>/properties/<name>/state` (retained).
Mapping for the MQTT2_DEVICE `pv.Wattpilot` (`fhem-config`, `cfg/fhem_2_energie.cfg`, `devicetopic wattpilot`):

| Topic | Reading | Note |
| --- | --- | --- |
| `wattpilot/available` | `availability` | `online`/`offline` |
| `wattpilot/properties/car/state` | `car_state` | text, e.g. `Idle`, `Charging`, `WaitCar`, `Complete` |
| `wattpilot/properties/nrg_ptotal/state` | `power` | W, child of `nrg` (the whole `nrg` array is published too) |
| `wattpilot/properties/wh/state` | `energy_session` | Wh → kWh in FHEM |
| `wattpilot/properties/eto/state` | `energy_total` | Wh → kWh in FHEM |
| `wattpilot/properties/amp/state` | `current_limit` | A |
| `wattpilot/properties/alw/state` | `allow_charging` | `true`/`false` |
| `wattpilot/properties/lmo/state` | `mode` | text, e.g. `Default`, `Eco`, `NextTrip` |
| `wattpilot/properties/err/state` | `error` | text, `None` when ok |

## Development

`make verify` (needs Python 3.13 and the packages from `requirements.txt`) or `make test-docker`.
Releases: see `RELEASE_POLICY.md` (version in `VERSION`, image `ghcr.io/<owner>/wattpilot-mqtt-bridge`).

Runtime image: Python 3.13 on distroless (`python3-debian13`). `bcrypt` ships an abi3 wheel and works
there (checked), so no change from the base image of the other bridges was needed.
