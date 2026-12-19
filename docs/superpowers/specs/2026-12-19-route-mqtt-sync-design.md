# Optional route MQTT sync

## Approved behavior

The user approved replacing MQTT as a route input with optional, bidirectional
MQTT sync, and explicitly requested that route Input may be empty.

- Input offers None plus the existing non-MQTT sources. Output remains required.
- MQTT sync is independent of Input; a route can have keyboard input, no input,
  MQTT sync, or keyboard input and MQTT sync together.
- Reuse saved broker profiles and per-route Home Assistant identity.
- Accept volume up/down, absolute volume, and explicit mute/unmute commands.
- Publish confirmed volume and mute state, never optimistic targets.
- Advertise matching Home Assistant controls; unavailable/unsupported state must
  not be represented as a successful value or as unmuted.
- Migrate old MQTT-input routes to empty Input plus MQTT sync, preserving route
  identity, parameters, command topics, and existing volume discovery identity.
- Do not add keyboard bindings during migration.

## Approach

Extend the existing MQTT plugin and route lifecycle rather than creating duplicate
routes or keeping MQTT as an exclusive input. Those alternatives prevent one
route from sharing keyboard and MQTT controls or duplicate output state.
Keep broker credentials in plugin-owned profiles, not new route records.

## Implementation decisions

Use settings schema 13, with an explicit empty input endpoint and optional
`mqtt_sync` parameters. Accept schema 12 and earlier through existing migration
paths. Validate malformed nonempty endpoints rather than treating them as None.
Preserve legacy inline broker parameters when migrating older MQTT routes.

Keep the existing volume command topic; add distinct relative-volume and mute
command topics plus volume/mute state and availability topics. Ignore retained
commands to prevent reconnect replay. Publish retained state only after confirmed
readback and invalidate availability after errors or disconnects. MQTT callbacks
enqueue route commands; hardware work stays on the existing serialized worker.
No Tk or hardware work runs from MQTT callbacks.

Explicit mute requires a provider read/set capability with confirmed readback;
never implement it by blindly toggling cached state. Providers without this
capability keep volume controls but do not expose an actionable MQTT mute switch.
State reflects app-confirmed reads/actions; continuous external-device polling is
not introduced by this change.

## Validation and exclusions

Use temporary settings and mocked MQTT/hardware only. Test migration, None input,
keyboard coexistence, confirmed-state feedback, retained-message rejection,
reconnect, deletion, and shutdown. No live broker or hardware validation, app
launch, push, tag, or release is included in this feature request.
