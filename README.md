# ha-knowledge-base-sync
Home Assistant to Notion synchronization

## Status

Experimental version 0.4.0: manual area comparison and optional area synchronization for Home Assistant OS (aarch64). Dry run is the default. Write mode must be explicitly enabled and only sends area names, IDs and floors to the configured Notion data source. Optional read-only device inventory audit compares existing explicit IDs and logs aggregate counts only. No deletion, device inventory writes or raw state export.

## Installation

[Add repository to Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdiskovenue%2Fha-knowledge-base-sync)

Install **Knowledge Base Sync (Test)**, start it manually, and inspect its log. It stops automatically after the probe. Alternatively, add the repository URL manually in the Home Assistant app store.

The app uses the internal Supervisor proxy for the Home Assistant WebSocket API. This access has administrative privileges; the probe code performs only registry reads. No extra network ports are needed. For optional Notion synchronization, configure a restricted internal connection token and data source ID in local app options. See [configuration instructions](knowledge_base_sync/DOCS.md).

## Planned

- Select relevant devices, areas, and integrations for a concise knowledge base.
- Describe automations and notifications in plain language.
- Synchronize changes with Notion without overwriting manually maintained instructions.
- Link to relevant Home Assistant pages.

Keep credentials, personal inventory, actual configuration and logs out of this public repository.
