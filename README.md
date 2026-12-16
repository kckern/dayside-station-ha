# Dayside Station for Home Assistant

A Home Assistant integration for Dayside Station.
It adds one device, "Dayside Station", with the entities a Dayside Station
admin chose to share:

- **State gates, read-only.** Each shared gate and subject is a
  `binary_sensor` that is on while the gate is satisfied. Home Assistant
  cannot change a gate.
- **Inbound triggers.** A trigger marked "Press from HA" is a `button`.
  Pressing it fires the trigger in Dayside Station.
- **Outbound triggers.** A trigger shared outbound is an `event` entity. It
  fires each time the trigger fires in Dayside Station, and the integration
  also fires a `dayside_station_trigger` event on the Home Assistant bus.

Nothing polls. The integration keeps one Server-Sent Events stream open to
Dayside Station and updates entities as messages arrive (`iot_class:
local_push`).

## Requirements

- Home Assistant 2026.11 or newer.
- A Dayside Station that Home Assistant can reach over the network, with the
  Home Assistant bridge enabled.

## Install

### Home Assistant Marketplace (custom repository)

1. In Home Assistant, open Settings, then Marketplace.
2. Open the menu, choose "Custom repositories", and add
   `https://github.com/kckern/dayside-station-ha` with the category
   "Integration".
3. Find "Dayside Station" in the Marketplace, download it, and restart Home
   Assistant.

### Manual

Copy `custom_components/dayside_station` into the `custom_components` folder
of your Home Assistant configuration and restart Home Assistant.

## Pair with Dayside Station

1. In Dayside Station, open Admin, then System, Integrations, Home Assistant,
   then the "Dayside Station" link. Choose what to share under State gates
   and Triggers.
2. Under Connections, choose "Create pairing code". The code is 8 characters,
   valid for 10 minutes, and works once.
3. In Home Assistant, open Settings, Devices & services, Add integration, and
   pick "Dayside Station". Enter the address you open Dayside Station at (with
   `http://` or `https://` and the port) and the code.

Each pairing has its own token. Revoking it in Dayside Station Admin cuts
Home Assistant off at once; Home Assistant then asks you to pair again.

To point the integration at a new address, use "Reconfigure" on the
integration entry. The pairing stays the same.

## Entities

| Entity | Comes from | State | Notes |
|---|---|---|---|
| `binary_sensor.dayside_station_<name>` | An exposed gate and subject | `on` while the gate is satisfied | Attributes: `gate_id`, `subject`, and when available `state`, `reasons`, `expires_at`, `revision`. Unavailable when the gate has no current evaluation |
| `button.dayside_station_<name>` | An inbound trigger | | Pressing fires the trigger. The same trigger accepts one press every 2 s |
| `event.dayside_station_<name>` | An outbound trigger | Time of the last firing | Event type `fired`, with attributes `location`, `type`, `value`, `action`, `target` |

The names are the ones set in Dayside Station Admin. Entities are keyed on
Dayside Station's unique ids, so renaming one in Admin keeps its history.
When an admin changes what is shared, the integration reloads, adds the new
entities and removes the ones no longer shared.

### The `dayside_station_trigger` event

Fired on the Home Assistant bus for every outbound trigger:

| Field | Meaning |
|---|---|
| `entry_id` | The config entry |
| `unique_id` | Dayside Station's id for the trigger |
| `name` | The trigger's name |
| `location`, `type`, `value` | Where and how it fired (`type` is `nfc`, `state`, `barcode` or `voice`) |
| `action`, `target` | What Dayside Station did, when it reports it |

```yaml
automation:
  - alias: Story time lights
    triggers:
      - trigger: event
        event_type: dayside_station_trigger
        event_data:
          location: den
          type: nfc
    actions:
      - action: light.turn_on
        target:
          entity_id: light.den
```

A press from Home Assistant is never sent back as an outbound event, so an
automation that presses a button when its event fires cannot loop.

## Connection behavior

- When the stream drops, the integration reconnects with backoff from 1 s up
  to 60 s and asks Dayside Station to replay what it missed. When it cannot
  replay (for example after a Dayside Station restart), the integration
  re-reads the shared entities and their state.
- Entities stay available for the first 30 s of an outage, then show as
  unavailable until the stream is back.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Home Assistant asks to re-authenticate, or the log shows a refused token (401 `HA_TOKEN_INVALID`) | The pairing was revoked in Dayside Station Admin, or replaced. Create a new pairing code in Admin and enter it in the re-authentication prompt |
| "The code is unknown, used or expired" while pairing | Codes last 10 minutes and work once. Create a new one |
| "Too many pairing attempts" | Pairing allows 5 attempts a minute. Wait a minute |
| A shared gate has no entity, and the log says `skipped ... GATE_NOT_IN_POLICY` | The gate is not in the active State Gates policy in Dayside Station. Fix the policy or the exposure in Admin |
| A gate sensor is unavailable while others work | Dayside Station has no current evaluation for that gate and subject (none yet, indeterminate, or expired before re-evaluation) |
| Every entity is unavailable | The stream has been down for more than 30 s. Check that Home Assistant can reach the Dayside Station address; it reconnects on its own |
| A button press logs "pressed again too soon" | The same trigger was pressed within 2 s. The second press is ignored |
| An event entity never fires | The trigger must be shared as outbound in Admin, and fire successfully (not as a dry run). Presses from Home Assistant are not echoed back |

For more detail, turn on debug logging for `custom_components.dayside_station`.

## Development

Tests use `pytest-homeassistant-custom-component`, which needs Python 3.14:

```sh
python3.14 -m venv .venv
.venv/bin/pip install -r requirements_test.txt
.venv/bin/pytest
```

## License

MIT. See [LICENSE](LICENSE).
