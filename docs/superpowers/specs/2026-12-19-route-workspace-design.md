# Route workspace — approved list + detail and design B

Keep the global left navigation and add a persistent route list inside Routes.
The selected route is edited inline on the right, with Appareil & commande and
Source audio mesurée side by side, MQTT below, and secondary identity/limits in
an advanced section. Preserve native provider configuration and actions. New,
duplicate, save, cancel and delete remain available without replacing other pages.

Route audio source is a route-owned setting, independent of MQTT enablement.
Read-only local metering uses the existing worker; MQTT forwards the same samples.
Migrate schema-13 embedded MQTT source into schema 14 without changing source
identity, topic identities or empty Input. Do not silently substitute default
hardware. Show unavailable/disabled distinctly from zero and never show mock data.

Polling updates live labels/meters without replacing fields or focus. Keep drafts
per route across selection/navigation, guard async form/source responses against
stale selections, and disable save during loading or validation failure. Save
through existing primary-owned APIs; no direct hardware work from the web child.
Use the existing language/theme/accessibility mechanisms, responsive column
collapse, and no new dependencies. No app/hardware/broker launch for validation.
