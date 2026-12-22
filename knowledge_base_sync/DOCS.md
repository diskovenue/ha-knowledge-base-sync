# Knowledge Base Sync (Test)

Version 0.8.0 compares Home Assistant areas, existing mapped device names, device details registration membership and integration domains with configured Notion data sources. Write modes are separately opt-in.

1. Create an internal Notion connection with read content access. For write mode, enable update and insert content capabilities, and share only the intended data source.
2. Enter the connection token in `notion_token` and the data source UUID (or a database UUID with exactly one source) in `notion_areas_data_source_id` in the local app configuration.
3. Choose `notion_sync_mode`: `dry_run` (default; read-only), `verify_write` (one same-value update to an already matching area; may change the page's last-edited timestamp), or `apply` (create and update managed fields).
4. Save, start manually, and inspect the log. The app stops automatically. Return to `dry_run` if you want to disable writing.

Required properties: text `HA-Bereich-ID`, `HA-Name`, `HA-Etagen-ID`; select `Etage`; title `Bereich`. The app uses stable area IDs, never titles, to match records. It creates a new row for a new HA area, updates only changed HA-managed fields, and updates the display title only when it was identical to the previous HA name. The app never changes manual places, unrelated fields, page content, or relations. It does not archive/delete rows for removed areas. Unassigned floors use "Unbekannt"; new floor labels may be added by Notion. Duplicate IDs, a new HA name matching a manual place, unexpected schema or a plan above 20 writes stop the entire plan before mutation. It rechecks existing rows before updates and verifies the result. A mid-run failure can leave completed writes in place; the next run reads the current state and plans remaining changes. Do not run `verify_write` repeatedly or schedule it.

A 404 can mean an incorrect UUID or missing access; grant access to the intended database. A 403 in write mode can mean the connection lacks update/insert capabilities. The Notion API receives only authentication, selected read requests and, in explicitly enabled write modes, room names, IDs and assigned floors. With device apply enabled, only the current HA device names for already mapped inventory rows are additionally submitted. With device details apply enabled, known hardware metadata and area relations are also submitted. With inventory apply enabled, new eligible device IDs, names, available hardware metadata, area relations and registration membership are submitted. No live states, full device registry, secrets or unrelated HA data are exported. Logs contain summary counts only. The token stays in local app options (which may be included in protected HA backups).

The Home Assistant Supervisor API proxy grants administrative access; implemented HA commands are read-only. No exposed ports. Supported architecture: aarch64.

## Device name synchronization (optional)

Set `notion_devices_data_source_id` to an explicitly shared inventory source (or database with one source). Required rich-text fields: `HA-Geräte-ID`, `Weitere HA-Geräte-IDs` (one UUID per line), and `HA-Name`; title property `Gerät`. Leave empty to disable.

- `notion_devices_sync_mode: dry_run` (default): compare without changing Notion, including visible titles.
- `notion_devices_sync_mode: apply`: update only `Gerät` and `HA-Name` to the current primary HA registry name (user-defined name takes precedence). Run once in dry-run first; then select apply and run again. A successful scheduled start repeats the same idempotent comparison and updates changed names only.

The device mode is independent of the area mode. Existing row identity is determined by primary ID, not name; additional IDs reserve related registrations but do not override the primary name. No changes are made to rows without a primary HA ID, missing registrations, or unavailable names; missing registrations are reported. No new rows, name-based merging, archiving, deletion, or writes to other fields. Other device fields and registration membership have separate optional scopes described below.

Duplicate IDs, unexpected schema, wrong parent, concurrent changes on a managed row, or more than 20 planned updates stop writes rather than guess. The full plan is built before mutation; each updated row is re-read and verified for identity and prior values, and all mapped names are verified after the run. Completed writes may remain after a mid-run failure; repeat the run to reconcile. The logs show aggregate counts only, never actual names, IDs, secrets, or private metadata. The public repository contains generic code and synthetic test fixtures only; configure credentials and inventory data locally.

## Device details synchronization (optional)

Requires the same two data sources configured for area and device name synchronization. The device source must additionally contain rich-text properties `Hersteller`, `Modell` and a relation `Bereich` targeting the configured area data source. Share both data sources with the internal Notion connection. The app validates the relation schema's target ID, the room mappings and the page identity before modifying the relation.

- `notion_device_details_mode: dry_run` (default): read and report differences without modifying these properties.
- `notion_device_details_mode: apply`: update only the three managed fields for existing mapped device rows. Run dry first to verify counts. The device's primary registration is authoritative; available hardware fields follow HA. Pure FRITZ-only network trackers do not provide actual hardware metadata, and unavailable hardware fields are left unchanged and counted. Explicitly unassigned HA areas result in an empty Notion relation. No fallback to a guessed area, or to a differently assigned additional registration. Assign the area in HA itself.

Unknown or duplicate IDs in scope, incomplete relation reads, a wrong relation target, concurrent changes or more than 30 planned detail updates prevent unsafe writes. The app checks results after applying. Device names and registration membership keep their independent modes; this detail scope creates and archives no devices.


## Device inventory synchronization (optional)

Requires the area and device sources above plus a select property `HA-Registrierung` with preconfigured choices `Registriert`, `Teilweise registriert`, `Deaktiviert`, and `Nicht mehr registriert`. This is a registration status, NOT an online/health/functional status or evidence of physical ownership/disposal.

- `notion_device_inventory_mode: dry_run` (default): review counts; no inventory writes.
- `notion_device_inventory_mode: apply`: add eligible new registrations by stable ID, attach IDs to uniquely corroborated legacy rows, and reconcile registration status of already mapped rows. The exact technical name, available manufacturer/model, current assigned area and stable ID are used for new records; all other fields and page content are untouched. Names and details for existing rows retain their independently configured modes.

Existing mapped rows retain all primary and additional IDs even when missing. A row is partially registered if at least one of its known registrations is missing, no longer registered if all are missing, disabled if all present registrations are disabled, otherwise registered. A returning ID restores the registration status. There is no automatic deletion or archival. Rows without a mapped ID have no automatically confirmed registration status.

Unmapped services, Hue room/zone groups, disabled registrations, pure FRITZ network trackers and unclassifiable registrations are excluded. Each eligible distinct registration may be represented, not necessarily a distinct physical device. Cross-integration duplicates are conservatively flagged using name/model/area evidence; the app never automatically merges two registered devices. Existing manual/legacy rows are not claimed based on display title alone. A unique strong match requires the previously recorded exact HA name, matching nonempty model, matching assigned area (including explicit no area), a known live manufacturer and no conflicting legacy manufacturer; any competing match remains unchanged. Other name/model collisions are excluded pending clarification. This cautious policy can leave some real devices outside the automated inventory; counts are reported. Do not equate the inventory with all HA device entries or a physical asset audit.

Before writing, validate the entire registry, schema, area mapping and unique identities. An empty registry, more than 60 status changes, more than 10 new/link operations, or newly missing/partial status for more than 20% of mapped rows (rounded up, capped at five) stop inventory writes. Each new/link operation is replanned against fresh Notion rows; each patch checks previous values and source. Verification re-plans after all writes. Partial writes may remain following an error and are reconciled on the next run. Do not automatically retry uncertain POST requests. Logs show aggregate counts only. No raw device metadata, personal inventory or identifiers are logged or committed to the public repository.

## Integration synchronization (optional)

Set `notion_integrations_data_source_id` to an explicitly shared integration data source or single-source database UUID. Required properties: title `Integration`, rich text `HA-Domain`, and select `HA-Ladestatus` with preconfigured choices `Geladen`, `Teilweise geladen`, `Nicht geladen`, `Deaktiviert`, and `Nicht im Register`.

- `notion_integrations_sync_mode: dry_run` (default): review planned counts without writing this source.
- `notion_integrations_sync_mode: apply`: reconcile configuration-entry load status per exact HA domain. Multiple entries of a domain form a single record; ignored discoveries are excluded. All loaded means Geladen, all disabled means Deaktiviert, a mix with loaded entries means Teilweise geladen, otherwise Nicht geladen. A previously recorded domain with no current configured entry is Nicht im Register, not proof of removal of YAML-only configuration. Registry load does not establish device availability or functional health.
- Existing domain-linked titles remain intact, including friendly labels; a newly discovered domain uses the technical domain as title. A literal escaped underscore in legacy domain values is normalized only on a confirmed match to the live domain. No inferred mappings to legacy titles, no automatic relation changes, no deletion or archiving. Clear collisions with domain-less manual titles are conservatively omitted and counted.
- Only domain, title on creation and aggregated status are written. No entry IDs, account titles, configuration data, entity counts or personal information. A nonempty well-formed register and valid Notion schema are required. Duplicate domains or entries, unexpectedly many newly absent domains, or >60 writes or >20 new rows stop the scope before mutations. Updates check prior fields and parent; creates are replanned immediately before writing; final re-read verifies the result. A mid-run failure can leave completed writes in place. Apply only after inspecting dry-run counts.
- This scope does not enumerate every loaded YAML-only component and does not yet update device-to-integration relations. Existing manual fields and notes remain untouched.
