# Knowledge Base Sync (Test)

Version 0.4.0 compares Home Assistant areas with one existing Notion data source and can optionally synchronize changes.

1. Create an internal Notion connection with read content access. For write mode, enable update and insert content capabilities, and share only the intended data source.
2. Enter the connection token in `notion_token` and the data source UUID (or a database UUID with exactly one source) in `notion_areas_data_source_id` in the local app configuration.
3. Choose `notion_sync_mode`: `dry_run` (default; read-only), `verify_write` (one same-value update to an already matching area; may change the page's last-edited timestamp), or `apply` (create and update managed fields).
4. Save, start manually, and inspect the log. The app stops automatically. Return to `dry_run` if you want to disable writing.

Required properties: text `HA-Bereich-ID`, `HA-Name`, `HA-Etagen-ID`; select `Etage`; title `Bereich`. The app uses stable area IDs, never titles, to match records. It creates a new row for a new HA area, updates only changed HA-managed fields, and updates the display title only when it was identical to the previous HA name. The app never changes manual places, unrelated fields, page content, or relations. It does not archive/delete rows for removed areas. Unassigned floors use "Unbekannt"; new floor labels may be added by Notion. Duplicate IDs, a new HA name matching a manual place, unexpected schema or a plan above 20 writes stop the entire plan before mutation. It rechecks existing rows before updates and verifies the result. A mid-run failure can leave completed writes in place; the next run reads the current state and plans remaining changes. Do not run `verify_write` repeatedly or schedule it.

A 404 can mean an incorrect UUID or missing access; grant access to the intended database. A 403 in write mode can mean the connection lacks update/insert capabilities. The Notion API receives only authentication, selected read requests and, in explicitly enabled write modes, room names, IDs and assigned floors. No live states, device registry, secrets or unrelated HA data are exported. Logs contain summary counts only. The token stays in local app options (which may be included in protected HA backups).

The Home Assistant Supervisor API proxy grants administrative access; implemented HA commands are read-only. No exposed ports. Supported architecture: aarch64.

## Device inventory dry run (optional)

Set `notion_devices_data_source_id` to an explicitly shared inventory source (or database with one source). Required rich-text fields: `HA-Geräte-ID`, `Weitere HA-Geräte-IDs` (one UUID per line), and `HA-Name`. Leave empty to disable. The inventory is always read-only, even when area sync is in apply mode. Matches are based solely on explicitly stored IDs, including additional registrations of the same physical device. No name-based merges, updates, creation or deletion. Unmapped and missing IDs require review; FRITZ-only tracked devices, logical services and disabled registrations are counted separately. Unclassified entries and candidates may include existing equipment, not necessarily new devices. Duplicate claims return a nonzero result. Names, device IDs, live sensor values, identifiers, connection details and configuration contents are not sent from HA to Notion by this audit or printed in logs. Only aggregate diagnostic counts are logged. Existing area write mode remains unchanged.
