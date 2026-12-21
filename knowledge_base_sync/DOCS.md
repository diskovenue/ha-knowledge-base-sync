# Knowledge Base Sync (Test)

Install the app, start it manually and open its log. It counts floors, areas, device and entity registry entries, integration entries and labels. It reports whether all six calls succeeded and then stops.

This is a connectivity test only; it does not change Home Assistant configuration or write data to Notion. Registry counts also include entries that may be disabled or unused. No runtime configuration is needed.

The Supervisor's API proxy grants administrative access; the implemented commands are read-only. The probe does not print tokens or registry contents.

Supported architecture: aarch64. The app has no exposed network ports.
