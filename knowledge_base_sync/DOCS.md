# Knowledge Base Sync (Test)

Version 0.2.1 extends the manual registry probe with a read-only comparison of Home Assistant areas against an existing Notion data source.

1. Create an internal Notion connection with read-content access. Share only the intended test database with it.
2. In the app Configuration tab, enter `notion_token` (the internal connection token) and `notion_areas_data_source_id` (the data source UUID or a database UUID with exactly one data source).
3. Save, start manually, and inspect the log. The app stops automatically.

The data source must have text properties `HA-Bereich-ID`, `HA-Name`, `HA-Etagen-ID`, and select property `Etage`. Area IDs match existing records; the other three fields are compared with the current HA registry. Unassigned floors use the select label "Unbekannt". Manual rows without IDs are left alone. Duplicate IDs are flagged rather than matched. No records are created, updated, or deleted.

A 404 can mean an incorrect UUID or missing access; grant the internal connection access to the intended database. The Notion API receives only authentication and read requests for the selected data source. No Home Assistant inventory is sent to Notion. The log shows counts only, never raw metadata or tokens. The token stays in local app options (which may be included in protected HA backups).

The Home Assistant Supervisor API proxy grants administrative access; implemented commands are read-only. No exposed ports. Supported architecture: aarch64.
