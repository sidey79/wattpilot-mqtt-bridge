# Using the bridge with FHEM (MQTT2_DEVICE)

The bridge publishes to an MQTT broker; FHEM reads and writes through its `MQTT2_SERVER` (or any broker
connected through an `MQTT2_CLIENT`). The example below is a complete `MQTT2_DEVICE` that is known to work
with the default `MQTT_PROPERTIES` of the bridge (release 0.2.2). Names such as the IO device
`MQTT2_FHEM_Server`, the group and the room are examples, adjust them.

## Prerequisites

- The bridge runs with `WATTPILOT_WRITE_ENABLED=true` if you want the `set` commands below. Without it the
  device is read-only and the `setList` entries do nothing.
- The base topic is the default `wattpilot` (`MQTT_TOPIC_BASE`). The example uses it both in
  `devicetopic` and literally in a few `setList` entries; change both if you use another base topic.
- The MQTT client id of the bridge (`MQTT_CLIENT_ID`, default `wattpilot2mqtt`) is the name of the
  `MQTT2_DEVICE` (`define <name> MQTT2_DEVICE wattpilot2mqtt`), so that FHEM assigns the messages to it.
- `attr <name> autocreate 0` stops the MQTT2 autocreate from creating extra devices for topics that are
  not in the `readingList`.
- Set `TZ` (for example `Europe/Berlin`) in the bridge container for the summer-time handling of the
  departure time (see below).

## Example device

```
define pv.Wattpilot MQTT2_DEVICE wattpilot2mqtt
attr pv.Wattpilot IODev MQTT2_FHEM_Server
attr pv.Wattpilot autocreate 0
attr pv.Wattpilot devicetopic wattpilot
attr pv.Wattpilot event-min-interval availability:0,current_limit:0,mode:0,force_state:0,phase_mode:0,nexttrip_.*:0,car_consumption:0,.*:900
attr pv.Wattpilot event-on-change-reading power:50,energy_session:0.1,energy_total:0.1,Voltage_L.:2,Current_L.:0.5,Power_L.:50,wifi_rssi:3,.*
attr pv.Wattpilot jsonMap nrg_1:Voltage_L1 nrg_2:Voltage_L2 nrg_3:Voltage_L3 nrg_4:0 nrg_5:Current_L1 nrg_6:Current_L2 nrg_7:Current_L3 nrg_8:Power_L1 nrg_9:Power_L2 nrg_10:Power_L3 nrg_11:0 nrg_12:0 nrg_13:0 nrg_14:0 nrg_15:0 nrg_16:0
attr pv.Wattpilot readingList wattpilot2mqtt:$DEVICETOPIC/available:.* availability\
wattpilot2mqtt:$DEVICETOPIC/properties/car/state:.* car_state\
wattpilot2mqtt:$DEVICETOPIC/properties/nrg_ptotal/state:.* power\
wattpilot2mqtt:$DEVICETOPIC/properties/wh/state:.* { { energy_session => looks_like_number($EVENT) ? round($EVENT/1000,2) : 0 } }\
wattpilot2mqtt:$DEVICETOPIC/properties/eto/state:.* { looks_like_number($EVENT) ? { energy_total => round($EVENT/1000,2) } : {} }\
wattpilot2mqtt:$DEVICETOPIC/properties/amp/state:.* current_limit\
wattpilot2mqtt:$DEVICETOPIC/properties/alw/state:.* allow_charging\
wattpilot2mqtt:$DEVICETOPIC/properties/lmo/state:.* { { mode => ($EVENT eq "Awattar" ? "Eco" : $EVENT eq "AutomaticStop" ? "NextTrip" : $EVENT) } }\
wattpilot2mqtt:$DEVICETOPIC/properties/err/state:.* error\
wattpilot2mqtt:$DEVICETOPIC/properties/frc/state:.* force_state\
wattpilot2mqtt:$DEVICETOPIC/properties/psm/state:.* phase_mode\
wattpilot2mqtt:$DEVICETOPIC/properties/ftt/state:.* { looks_like_number($EVENT) ? { nexttrip_departure => sprintf("%02d:%02d", int((($EVENT - ((localtime)[8] ? 3600 : 0)) % 86400) / 3600), int((($EVENT - ((localtime)[8] ? 3600 : 0)) % 3600) / 60)) } : {} }\
wattpilot2mqtt:$DEVICETOPIC/properties/fte/state:.* { looks_like_number($EVENT) ? { nexttrip_energy => round($EVENT/1000,1), nexttrip_range => round($EVENT/10/ReadingsNum($NAME,"car_consumption",18),0), nexttrip_amount => (ReadingsVal($NAME,"nexttrip_unit","km") eq "kWh" ? round($EVENT/1000,1) : round($EVENT/10/ReadingsNum($NAME,"car_consumption",18),0)) } : {} }\
wattpilot2mqtt:$DEVICETOPIC/properties/esk/state:.* { { nexttrip_unit => ($EVENT eq "true" ? "kWh" : "km"), nexttrip_amount => ($EVENT eq "true" ? ReadingsVal($NAME,"nexttrip_energy",0) : ReadingsVal($NAME,"nexttrip_range",0)) } }\
wattpilot2mqtt:$DEVICETOPIC/properties/cco/state:.* car_consumption\
wattpilot2mqtt:$DEVICETOPIC/properties/fre/state:.* nexttrip_continue\
wattpilot2mqtt:$DEVICETOPIC/properties/fwv/state:.* firmware_version\
wattpilot2mqtt:$DEVICETOPIC/properties/rssi/state:.* wifi_rssi\
wattpilot2mqtt:$DEVICETOPIC/properties/nrg/state:.* { json2nameValue($EVENT, 'nrg_', $JSONMAP) }
attr pv.Wattpilot setList current_limit:slider,6,1,16 $DEVICETOPIC/properties/amp/set $EVTPART1\
mode:Default,Eco,NextTrip { "wattpilot/properties/lmo/set ".($EVTPART1 eq "Eco" ? "Awattar" : $EVTPART1 eq "NextTrip" ? "AutomaticStop" : "Default") }\
force_state:Neutral,Off,On $DEVICETOPIC/properties/frc/set $EVTPART1\
phase_mode:Auto,Force_1,Force_3 $DEVICETOPIC/properties/psm/set $EVTPART1\
nexttrip_departure:time wattpilot/nexttrip/departure/set $EVTPART1\
nexttrip_amount { "wattpilot/nexttrip/energy/set ".sprintf("%.3f", ReadingsVal($NAME,"nexttrip_unit","km") eq "kWh" ? $EVTPART1 : $EVTPART1*ReadingsNum($NAME,"car_consumption",18)/100) }\
nexttrip_continue:true,false wattpilot/nexttrip/continue/set $EVTPART1\
car_consumption:slider,10,0.5,40 $DEVICETOPIC/properties/cco/set $EVTPART1\
refresh:noArg wattpilot/refresh/set 1
attr pv.Wattpilot stateFormat {ReadingsVal($name,"availability","offline") ne "online" ? "offline" : ReadingsVal($name,"car_state","?").", ".ReadingsVal($name,"power",0)." W, Ladung ".ReadingsVal($name,"energy_session",0)." kWh"}
```

Optional attributes (`group`, `room`, `icon`, `DbLogInclude`, ...) depend on your installation and are left out.

## Readings

| Reading | Source topic (`wattpilot/properties/…/state`) | Note |
| --- | --- | --- |
| `availability` | `wattpilot/available` | `online` / `offline`, follows the wallbox connection |
| `car_state` | `car` | `Idle`, `Charging`, `WaitCar`, `Complete`, ... |
| `power` | `nrg_ptotal` | total charging power in W |
| `Voltage_L1..3`, `Current_L1..3`, `Power_L1..3` | `nrg` (array, via `jsonMap`) | V, A, W per phase; the neutral and power-factor entries are mapped to `0` and dropped |
| `energy_session`, `energy_total` | `wh`, `eto` | Wh from the wallbox, shown in kWh |
| `current_limit` | `amp` | A |
| `allow_charging` | `alw` | `true` / `false` |
| `mode` | `lmo` | `Default`, `Eco`, `NextTrip` (see renaming below) |
| `error` | `err` | `None` when ok |
| `force_state` | `frc` | `Neutral`, `Off`, `On` |
| `phase_mode` | `psm` | `Auto`, `Force_1`, `Force_3` |
| `nexttrip_departure` | `ftt` | `HH:MM`, summer-time corrected |
| `nexttrip_energy`, `nexttrip_range` | `fte` | minimum energy in kWh and the range in km derived from `car_consumption` |
| `nexttrip_unit`, `nexttrip_amount` | `esk`, `fte` | the unit the app uses (`kWh` or `km`) and the amount in that unit |
| `nexttrip_continue` | `fre` | next trip "continue charging" |
| `car_consumption` | `cco` | kWh per 100 km |
| `firmware_version` | `fwv` | |
| `wifi_rssi` | `rssi` | dBm |

`event-min-interval` and `event-on-change-reading` in the example limit event noise: measured values only
create an event when they change by the given amount or after 900 s, while commands and their feedback
(`availability`, `current_limit`, `mode`, `force_state`, `phase_mode`, `nexttrip_*`, `car_consumption`) always
create events immediately.

## Set commands

| Set | Value | Effect on the bridge topic |
| --- | --- | --- |
| `current_limit` | slider 6-16 A | `properties/amp/set` |
| `mode` | `Default`, `Eco`, `NextTrip` | `properties/lmo/set` (`Default`, `Awattar`, `AutomaticStop`) |
| `force_state` | `Neutral`, `Off`, `On` | `properties/frc/set` |
| `phase_mode` | `Auto`, `Force_1`, `Force_3` | `properties/psm/set` |
| `nexttrip_departure` | time `HH:MM` | `nexttrip/departure/set` |
| `nexttrip_amount` | number in the current unit | `nexttrip/energy/set` (kWh) |
| `nexttrip_continue` | `true`, `false` | `nexttrip/continue/set` |
| `car_consumption` | slider 10-40 kWh/100 km | `properties/cco/set` |
| `refresh` | none | `refresh/set`: publishes the last known state again |

## Notes

- **Mode renaming.** The wallbox calls its modes `Default`, `Awattar` and `AutomaticStop`. The example
  shows them as `Default`, `Eco` and `NextTrip` (the names the app uses) and translates them in both
  directions in `readingList` and `setList`. If you want the raw names, remove the translation.
- **Summer time.** The bridge adds 3600 s to `ftt` while local summer time is active (`TZ` of the container)
  when it writes the departure time, and the `readingList` entry subtracts them again when it displays it
  (`(localtime)[8]` is true during summer time on the FHEM host). This is based on how the library
  describes the field and is not verified against a real wallbox in summer. Check the departure time in the
  app after the first change of the clock.
- **Next trip amount follows the app unit.** `nexttrip_amount` is in `kWh` or `km` depending on `esk`
  (`nexttrip_unit`). The wallbox stores the amount in Wh (`fte`). In `km` mode the value is converted with
  `car_consumption`: `Wh = km * consumption / 100 * 1000`. The `set nexttrip_amount` command does the same
  conversion and sends kWh to the bridge. Setting `nexttrip_unit` itself is not part of the example, change
  it in the app (or write `esk` with `properties/esk/set`).
- **After a FHEM restart** the retained messages usually restore the readings. `set <name> refresh` publishes
  the bridge's last known state again if some readings are missing. It does not query the wallbox again.
- **Offline display.** `stateFormat` shows `offline` as long as `availability` is not `online`. The bridge
  sets `offline` when the wallbox connection drops and when the bridge itself disconnects from the broker
  (MQTT last will); the last values stay as retained messages.
- **Writing requires care.** Every client that may publish on the broker can control the wallbox when
  `WATTPILOT_WRITE_ENABLED=true`. If your broker supports ACLs, allow only FHEM to publish on
  `wattpilot/properties/+/set`, `wattpilot/nexttrip/+/set` and `wattpilot/refresh/set`.
