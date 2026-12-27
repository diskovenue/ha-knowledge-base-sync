# ha-knowledge-base-sync
Home Assistant to Notion synchronization

## Status

Experimental version 0.16.0: independent opt-in synchronization of HA areas, device names, available hardware details and HA registration membership (Home Assistant OS, aarch64). Stable primary and explicitly recorded additional device IDs identify existing rows. The inventory scope can create new relevant registrations and record whether a mapped device is registered, partially registered, disabled or no longer registered. Strong, unique legacy matches use a previously recorded HA name plus matching model, manufacturer evidence and area; ambiguous matches are skipped. Unmapped network trackers, logical services and disabled registrations are excluded. A separate integration scope groups configured entries by HA domain and reconciles load status, ignoring ignored discoveries. An independent relation scope reconciles the bidirectional Notion links between mapped devices and registered integration domains. An independent direct-link scope generates Home Assistant links for confirmed current area, device and integration registrations from a locally configured base URL. A local, read-only automation audit checks runtime and registry coverage, configuration availability, stable IDs and structural features without exporting raw configuration or state values. An independent opt-in automation scope synchronizes stable automation IDs, current activation status, names, editor links, and conservative German summaries of supported triggers, conditions and actions. Unsupported or dynamic logic is explicitly marked as partial; raw YAML, notification texts, templates, and arbitrary action payloads are not exported. There is no physical-disposal inference, page deletion, archival, automatic merging of unrelated devices, or raw state export.

## Installation

[Add repository to Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdiskovenue%2Fha-knowledge-base-sync)

Install **Knowledge Base Sync (Test)**, start it manually, and inspect its log. It stops automatically after the probe. Alternatively, add the repository URL manually in the Home Assistant app store.

The app uses the internal Supervisor proxy for the Home Assistant WebSocket API. This access has administrative privileges; the inventory probe code performs registry reads. An explicitly configured local date-and-time helper can additionally receive the last confirmed full-sync timestamp. No extra network ports are needed. For optional Notion synchronization, configure a restricted internal connection token and data source ID in local app options. See [configuration instructions](knowledge_base_sync/DOCS.md).

## Planned

- Select relevant devices, areas, and integrations for a concise knowledge base.
- Expand coverage of automation descriptions and helpers without exporting private configuration.
- Synchronize changes with Notion without overwriting manually maintained instructions.

Keep credentials, personal inventory, actual configuration and logs out of this public repository.

An independent opt-in function scope documents basic and selected virtual helpers, registered named notification actions and direct automation references without reading YAML group recipients, arbitrary state values or notification contents. See app documentation for the required additive schema before updating.

Version 0.14.0 independently synchronizes directly assigned HA labels on mapped areas and devices (union of confirmed additional device registrations). It does not infer inherited labels or aggregate entity labels. Configure the additive `HA-Labels` multi-select property on both sources, and review dry-run counts before applying.

Version 0.15.0 adds an optional one-row synchronization heartbeat. Last successful completion advances only if every supported scope is configured in apply mode and the complete run returns success. The separate status source is configured locally; no private data is exported to GitHub. See the app docs.

Version 0.16.0 optionally updates a locally configured HA date-and-time helper after a fully successful, read-back-verified Notion heartbeat. This supports a separate HA watchdog automation for failed or missed runs. No extra token, network port, or private configuration in this repository is required.
