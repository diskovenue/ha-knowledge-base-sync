# ha-knowledge-base-sync
Home Assistant to Notion synchronization

## Status

Experimental version 0.1.0: read-only registry probe for Home Assistant OS (aarch64). The app runs manually, counts registry entries, logs only counts, and exits. No Notion connection or external data transfer yet.

## Installation

[Add repository to Home Assistant](https://my.home-assistant.io/redirect/supervisor_add_addon_repository/?repository_url=https%3A%2F%2Fgithub.com%2Fdiskovenue%2Fha-knowledge-base-sync)

Install **Knowledge Base Sync (Test)**, start it manually, and inspect its log. It stops automatically after the probe. Alternatively, add the repository URL manually in the Home Assistant app store.

The app uses the internal Supervisor proxy for the Home Assistant WebSocket API. This access has administrative privileges; the probe code performs only registry reads. No extra credentials, network ports, or Notion tokens are needed for this test.

## Planned

- Select relevant devices, areas, and integrations for a concise knowledge base.
- Describe automations and notifications in plain language.
- Synchronize changes with Notion without overwriting manually maintained instructions.
- Link to relevant Home Assistant pages.

Keep credentials, personal inventory, actual configuration and logs out of this public repository.
