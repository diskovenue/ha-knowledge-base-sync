# Knowledge Base Sync (Test)

Version 0.6.0 compares Home Assistant areas, existing mapped device names and device details with configured Notion data sources. Write modes are separately opt-in.

1. Create an internal Notion connection with read content access. For write mode, enable update and insert content capabilities, and share only the intended data source.
2. Enter the connection token in `notion_token` and the data source UUID (or a database UUID with exactly one source) in `notion_areas_data_source_id` in the local app configuration.
3. Choose `notion_sync_mode`: `dry_run` (default; read-only), `verify_write` (one same-value update to an already matching area; may change the page's last-edited timestamp), or `apply` (create and update managed fields).
4. Save, start manually, and inspect the log. The app stops automatically. Return to `dry_run` if you want to disable writing.

Required properties: text `HA-Bereich-ID`, `HA-Name`, `HA-Etagen-ID`; select `Etage`; title `Bereich`. The app uses stable area IDs, never titles, to match records. It creates a new row for a new HA area, updates only changed HA-managed fields, and updates the display title only when it was identical to the previous HA name. The app never changes manual places, unrelated fields, page content, or relations. It does not archive/delete rows for removed areas. Unassigned floors use "Unbekannt"; new floor labels may be added by Notion. Duplicate IDs, a new HA name matching a manual place, unexpected schema or a plan above 20 writes stop the entire plan before mutation. It rechecks existing rows before updates and verifies the result. A mid-run failure can leave completed writes in place; the next run reads the current state and plans remaining changes. Do not run `verify_write` repeatedly or schedule it.

A 404 can mean an incorrect UUID or missing access; grant access to the intended database. A 403 in write mode can mean the connection lacks update/insert capabilities. The Notion API receives only authentication, selected read requests and, in explicitly enabled write modes, room names, IDs and assigned floors. With device apply enabled, only the current HA device names for already mapped inventory rows are additionally submitted. With device details apply enabled, known hardware metadata and area relations are also submitted. No live states, full device registry, secrets or unrelated HA data are exported. Logs contain summary counts only. The token stays in local app options (which may be included in protected HA backups).

The Home Assistant Supervisor API proxy grants administrative access; implemented HA commands are read-only. No exposed ports. Supported architecture: aarch64.

## Device name synchronization (optional)

Set `notion_devices_data_source_id` to an explicitly shared inventory source (or database with one source). Required rich-text fields: `HA-Geräte-ID`, `Weitere HA-Geräte-IDs` (one UUID per line), and `HA-Name`; title property `Gerät`. Leave empty to disable.

- `notion_devices_sync_mode: dry_run` (default): compare without changing Notion, including visible titles.
- `notion_devices_sync_mode: apply`: update only `Gerät` and `HA-Name` to the current primary HA registry name (user-defined name takes precedence). Run once in dry-run first; then select apply and run again. A successful scheduled start repeats the same idempotent comparison and updates changed names only.

The device mode is independent of the area mode. Existing row identity is determined by primary ID, not name; additional IDs reserve related registrations but do not override the primary name. No changes are made to rows without a primary HA ID, missing registrations, or unavailable names; missing registrations are reported. No new rows, name-based merging, archiving, deletion, or writes to other fields. Other device fields have a separate optional scope described below; device lifecycle synchronization is outside this release.

Duplicate IDs, unexpected schema, wrong parent, concurrent changes on a managed row, or more than 20 planned updates stop writes rather than guess. The full plan is built before mutation; each updated row is re-read and verified for identity and prior values, and all mapped names are verified after the run. Completed writes may remain after a mid-run failure; repeat the run to reconcile. The logs show aggregate counts only, never actual names, IDs, secrets, or private metadata. The public repository contains generic code and synthetic test fixtures only; configure credentials and inventory data locally.

## Device details synchronization (optional)

Requires the same two data sources configured for area and device name synchronization. The device source must additionally contain rich-text properties `Hersteller`, `Modell` and a relation `Bereich` targeting the configured area data source. Share both data sources with the internal Notion connection. The app validates the relation schema's target ID, the room mappings and the page identity before modifying the relation.

- `notion_device_details_mode: dry_run` (default): read and report differences without modifying these properties.
- `notion_device_details_mode: apply`: update only the three managed fields for existing mapped device rows. Run dry first to verify counts. The device's primary registration is authoritative; available hardware fields follow HA. Pure FRITZ-only network trackers do not provide actual hardware metadata, and unavailable hardware fields are left unchanged and counted. Explicitly unassigned HA areas result in an empty Notion relation. No fallback to a guessed area, or to a differently assigned additional registration. Assign the area in HA itself.

Unknown or duplicate IDs in scope, incomplete relation reads, a wrong relation target, concurrent changes or more than 30 planned detail updates prevent unsafe writes. The app checks results after applying. Device names keep their independent mode; no new devices are created or archived.
