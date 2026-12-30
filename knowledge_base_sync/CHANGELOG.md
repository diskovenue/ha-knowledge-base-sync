# Changelog

## 0.16.1

- Remove the test suffix from the app display name and align the documentation. App slug, configuration, permissions and synchronization logic are unchanged.

## 0.16.0

- Optional local HA date-and-time helper heartbeat, only after full apply and verified successful Notion status. Single explicit target, local Supervisor proxy, read-back verification; failure preserves the confirmed Notion outcome and does not advance the helper on incomplete or failed runs. No new credentials or schema changes.

## 0.15.1

- Fix status heartbeat timestamps to match Notion date-property minute precision. Exact guarded verification remains unchanged.

## 0.15.0

- Optional single-row Notion heartbeat with validated target, start/result and last successful completion timestamps, dry-run default, strict full-apply check, guarded updates and read-back verification. A failed, incomplete or dry-run sync never advances last success. No HA write access added.

## 0.14.0

- Independent opt-in direct HA area and device label synchronization; additive multi-select schema, exact names, guarded writes, verification, no inherited or entity-level labels.

## 0.13.0

- Add independent dry-run/apply inventory of supported virtual helpers and named notification actions, guarded stable identity, direct structured automation references, and a shared-source scope boundary. Requires additive HA-Funktions-ID and Registriert status option. No YAML file access, recipient or live value export.

## 0.12.1

- Improve threshold direction, clock and solar-offset wording; explicitly describe local Knowledge Base Sync app-start actions when the static target is identified. Unknown app targets remain partial. No additional data exports or synchronization permissions.

## 0.12.0

- Independent opt-in HA automation documentation by stable configuration ID, native activation status, name, entity ID and confirmed editor URL. Generate conservative German When/Conditions/Then summaries locally; no AI API, raw YAML, notification body, or arbitrary payload export. Preserve legacy rows and mark unsupported or partial logic. Dry-run default, guarded writes, verification.

## 0.11.0

- Local automation read coverage audit: identify runtime and registry-only automations, configuration availability, stable IDs and structural features. Counts only; no automation state or configuration export, no automation/Notion mutations in this scope.

## 0.10.0

- Independent opt-in direct HA links for confirmed rooms, devices and configured integration domains; configured local origin only, no credentials in URLs. Clear removed links and use confirmed device aliases when the primary registration is missing. Dry-run, bounded writes and verification.

## 0.9.0

- Independent opt-in automatic device-to-integration relation synchronization from confirmed primary and additional device registrations. Validates bidirectional relation schema and complete current domain mappings; deduplicates links, preserves legacy fields, and verifies changes.

## 0.8.0

- Independent opt-in integration-domain membership and aggregated load status from configured entries; excludes ignored discoveries and preserves existing friendly titles.
- Dry-run default, schema and identity validation, no account/configuration details, no deletions, guarded writes and post-write verification.

## 0.7.0

- Independent opt-in inventory membership synchronization; create eligible new device rows with stable IDs and available details.
- Preserve all historical rows, record registry presence/partial presence/disabled/missing, and restore status when an ID returns. No deletion.
- Exclude unassigned services, network trackers, disabled entries and ambiguous device identity; cautiously attach only uniquely corroborated legacy records.
- Validate schema, reject large missing batches, replan each new/link operation and verify the completed result.

## 0.6.0

- Independent opt-in synchronization of available manufacturer/model fields and the primary device's actual HA area relation.
- Validate the room data source and complete area mappings before writing; explicitly unassigned HA areas clear the managed area relation.
- Keep hardware information unchanged for pure FRITZ network trackers and missing hardware metadata; report these limitations.

## 0.5.0

- Independent opt-in device name synchronization using existing primary HA IDs. The title and HA name are both HA-owned.
- Validate the complete plan, check the page identity and prior values before each patch, and verify after writing.
- Read-only remains the device default; no creation, deletion, name-based matching, or changes to manually recorded device rows.

## 0.4.0

- Optional read-only device inventory audit against a separate Notion data source.
- Recognize explicitly recorded primary and additional HA device IDs; report duplicate claims, missing registrations, and technical name differences.
- Classify unmapped registrations conservatively; no inventory writes or private device details in logs.

## 0.3.0

- Opt-in area synchronization with safe dry-run default, separate same-value write probe and apply modes.
- Create new area pages and update changed HA-managed properties by stable area ID; preserve manual notes, custom titles and unrelated properties.
- Stop on duplicate IDs, manual-name collisions, concurrent edits or excessive changes. Never archive or delete pages; verify the result after applying.

## 0.2.2

- Explicitly request area properties in Notion queries to support the title-only default introduced in API version 2026-12-01.
- Keep the comparison read-only and fail closed on missing properties.

## 0.2.1

- Accept a database UUID and resolve its single data source using the read-only Notion API.
- Clarify missing access and ambiguous data source errors.

## 0.2.0

- Optional Notion connectivity and room/area comparison (dry run).
- Match by stable area ID; flag missing, changed and duplicate records.
- No Notion writes or HA metadata export.

## 0.1.0

- Initial manually started registry connectivity probe.
- Log counts only; no Notion synchronization.
