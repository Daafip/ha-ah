# Changelog

All notable changes to this project are documented here.
Format: [Keep a Changelog](https://keepachangelog.com/). Versioning: [SemVer](https://semver.org/).

## [Unreleased]

## [0.10.0] - 2026-12-13

### Added

- **Customers ahead** sensor: how many customers the driver visits before
  you, as in the app's "er zijn x klanten voor je". Fetched on the delivery
  day alongside the arrival window, and also a `stops_left` attribute on
  **Delivery status**. The field (`stopsLeftBeforeThisOrder`) appeared in the
  AH schema only recently, so it has its own query: if AH changes it, only
  this sensor goes *unknown* and the ETA sensors keep working.
- README: the ETA notification mentions the customer count, and a new
  "almost your turn" example notifies for the last two stops.

## [0.9.0] - 2026-11-21

### Added

- **Delivery ETA end** sensor: the end of AH's arrival window as its own
  timestamp, next to **Delivery ETA** (the start).
- `delivery_day` attribute on **Delivery status**: true while the
  delivery-day polling runs.

### Changed

- Delivery tracking now also speeds up on the delivery day itself: from
  midnight it polls every 10 minutes, including the arrival window, because
  AH publishes that window during the day and can still move it. The 3-minute
  polling from an hour before the slot is unchanged. Before, the window was
  only fetched from an hour before the slot.
- The README notification automation listens to both ends of the window, so a
  shift of only the end time also sends a notification.

## [0.8.0] - 2026-11-15

### Added

- **Delivery ETA** sensor: the half-hour arrival window the AH app shows on the
  delivery day ("Onze bezorger verwacht tussen 15:15 en 15:45 uur bij je te
  zijn"), as a timestamp with `eta_start`, `eta_end` and `message` attributes.
  Made for a push notification automation; the README has an example.
- **Delivery status** sensor: status of the current or next delivery, with the
  track & trace type and message as attributes.
- A separate delivery coordinator with an adaptive interval: it idles at the
  regular update interval, and polls every 3 minutes from an hour before the
  slot starts until the order is delivered or the slot ended an hour ago.
  The calendar and **Next delivery** keep their own, unchanged query.
- `scripts/discover_delivery.py` captures the raw track & trace data during a
  delivery. The field names are validated against the live schema; the value
  formats and status names still have to be confirmed with such a capture.
- Diagnostics include the delivery tracking state.

## [0.7.0] - 2026-07-27

### Changed

- **Breaking (shopping list sync into an existing todo list):** the sync is now
  one-way and manual. It pushes Home Assistant → Albert Heijn only, and only
  when you ask for it. The continuous two-way sync did not hold up on longer
  lists: every HA state change and every AH poll started a full reconcile,
  each item was written as its own request, and the two directions kept
  re-reading each other's half-finished work.
- Nothing is written back into Home Assistant anymore: an item checked off or
  deleted in the AH app no longer completes the HA item.
- Items that only exist in the AH app, and check marks you set there, are left
  alone. An item that is open in HA but already on the AH list is not touched.
- No background polling at all in this mode: the AH list is read once, at the
  moment you push. The list scan interval now only applies to the dedicated
  `todo.albert_heijn_*` entity.

### Added

- `albert_heijn.sync_shopping_list` action, with optional `entity_id` (push a
  different to-do list) and `config_entry_id` (pick the account). It optionally
  returns what changed: `added`, `checked` and `unchanged`.
- **Sync shopping list** button entity, running the same push — created only
  when a to-do list to push is configured.
- `AhApiClient.async_write_list_items()` writes a whole push in one merge PATCH
  (batched at 25 items), instead of one request per item.

## [0.6.0] - 2026-07-21

### Added

- Options flow: pick an **existing todo list** (e.g. the built-in
  `todo.shopping_list`) to sync directly, instead of always creating a
  dedicated `todo.albert_heijn_*` entity. Leave the field empty to keep the
  previous (dedicated-entity) behavior. Switching between the two — or to a
  different target entity — reloads the entry, same as toggling the sync
  itself.
- New `AhListSyncManager` implements the sync directly against the chosen
  entity via the `todo` services (`get_items`/`add_item`/`update_item`): HA-side
  changes push additions and check-offs to the AH list; AH poll updates pull
  checked-off-or-deleted items into completions on the HA side. This is the
  same logic the README's manual automation used, now built in.
- Diagnostics report the configured sync target entity.

### Changed

- The options-flow entity selector excludes the integration's own dedicated
  todo entity (when one exists) to avoid pointing the sync at itself.

## [0.5.0] - 2026-07-14

### Added

- **Shopping list** ("Mijn lijst") as a todo entity with add/check/delete support.
  Opt-in via a new *Sync shopping list* toggle in the entry's Configure dialog
  (default off: existing installs get no new polling or entities on upgrade).
  Enabling/disabling takes effect without a restart.
- Items added from HA land in the AH app as free-text lines; checking an item in
  either place can be mirrored to the other. Renaming is not supported by the API.
- Separate poll interval for the list (default 120 s, min 60 s), configurable in
  the same dialog. The 6 h koopzegels interval is untouched.
- README: loop-safe two-way sync automation between `todo.shopping_list` and the
  AH list (compare-before-write, no resurrection of deleted items).
- Verification script `scripts/discover_list.py`: exercises the full
  add/check/uncheck/delete cycle against a real account with a self-cleaning
  test item.
- Diagnostics include the list items (descriptions unredacted on purpose — they
  are what needs debugging; account identifiers stay redacted).

### Notes

- All four list operations were live-verified on 2026-07-14. The shopping list
  turned out to be a REST-only resource (`shoppinglist/v2/items`): GraphQL's
  `favoriteListV2` cannot see free-text items, everything is a PATCH merge
  keyed on the item description, and quantity 0 deletes. Details in the
  shopping list section of `const.py`.

## [0.4.0] - 2026-07-04

### Added

- **Deliveries calendar**: all delivery slots as a calendar entity (past and planned).
- Five new best-effort sensors: **Air Miles**, **Premium savings**, **Open settlements**,
  **Saving goal** (with progress attributes), and **Basket** (total + item count).
  All endpoints verified against the live API on 2026-07-04; anything that doesn't apply
  to your account shows as *unknown* without affecting the other sensors.
- Monetary sensors display with 2-decimal precision (the API can return sub-cent values).
- Optional endpoints are now fetched concurrently, keeping the poll cycle fast.
- README examples: Lovelace card, balance-change notification, and a store-zone
  automation with a persistent notification that clears on leaving.

## [0.3.1] - 2026-07-04

### Added

- Entity icons via `icons.json` (postage stamp, receipt, cash, delivery truck).
- Checklist for the brand-logo and HACS default-store submissions
  (`docs/hacs-default-submission.md`).

## [0.3.0] - 2026-07-04

### Added

- Three new sensors reusing the same client/coordinator: **Last receipt** (total of the
  most recent in-store receipt), **Spent this month** (sum of this calendar month's
  receipts), and **Next delivery** (timestamp of the next planned delivery slot).
- Receipt and delivery endpoints degrade gracefully: if they fail, the sensors show
  *unknown* while koopzegels keeps working.
- Discovery script now also exercises the receipts and deliveries endpoints.

### Changed

- Coordinator data is now an aggregate (`AhData`); diagnostics include all fetched data
  with transaction and order ids redacted.

### Not included

- Bonus box sensor: the unofficial schema dump documents no usable query shape for it.

## [0.2.0] - 2026-07-03

### Added

- Options flow: configurable poll interval (1–24 h, default 6 h), applied without
  reloading the integration.
- Redacted diagnostics download (tokens and member id are scrubbed).
- Options-flow translations (English + Dutch) and debug logging around token refresh
  and GraphQL calls.

## [0.1.0] - 2026-07-03

### Added

- Initial release: `koopzegels` balance sensor with config flow (paste-the-code login),
  proactive token refresh, reauth flow, and English + Dutch translations.
