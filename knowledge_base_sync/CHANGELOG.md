# Changelog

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
