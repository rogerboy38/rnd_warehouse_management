# Changelog

All notable changes to the RND Warehouse Management app will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.0.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [2.5.0] - 2026-12

- **Powder receipt, TASKS-428 F.3 (decisions 473, 480, 531, 533).** New Single **Warehouse Quality Settings** (module RND Warehouse Management): Powder Receiving, Powder Rejected, QC hold (QC-006) and SFG powder warehouses (Link Warehouse, leaves only), kg per cuñete (Float) and the table **Powder Laboratory Pairs** (new child DocType Powder Laboratory Pair: powder item 030x, laboratory item A030x). Validate refuses a group warehouse, one warehouse in two fields, a negative kg and a pair of one item; it WARNS (does not refuse) when Powder Receiving, Powder Rejected or the QC hold warehouse lacks the hold flag. Read and write: Quality Manager and System Manager only. `powder_receipt.py`: `settings()`, `is_powder_item`, `laboratory_pair` (production item = a pair's laboratory item AND its BOM consumes that pair's powder item), `is_dry_work_order`, permission-free, for this app and the lot app. **Migrate needed** (two new DocTypes); no warehouse record and no settings value ships: the two new leaves and the values are a site step.
- **Powder receipt stock gates, TASKS-428 F.4.** Stock Entry `before_submit`, and `on_submit` when `ignore_validate` skipped it: **G1** a row out of Powder Receiving moves only a Container's stock Batch, to the QC hold warehouse when its Receipt certificate has every check OK or to Powder Rejected when one is Not OK (state from `amb_w_tds.receipt.receipt_states`, looked up when called; refused without it); only the split of cuñetes is exempt (see the QC hold gate line below). **G2** a row out of Powder Rejected needs Quality Manager. **G3** a row out of the QC hold warehouse into a Laboratory Work Order needs the QC hold gate's verdict and a release by a certificate whose specification is not of type Receipt (`amb_w_tds.receipt.specification_type`; refused without it). **G4** a Dry Work Order's target is Powder Receiving (Work Order `before_validate` fills an empty target, `validate` refuses another) and its Manufacture puts the powder into Powder Receiving on a Container's stock Batch. One sentence per refusal, English and Spanish (new `translations/es.csv`). **Every gate is inert while its settings are empty.**
- **QC hold gate and G1: only the split's Repack is exempt (corrected after review, findings 1 and 2).** Exempt is a Stock Entry that the lot app's server code flags `flags.powder_split` (Frappe never takes `flags` from a client: reserved key), whose purpose is Repack and whose rows are exactly one source row and one finished row, both in the settings' Powder Receiving. Any other Repack (in QC-006 or any other hold warehouse, in Receiving without the flag, with more rows) is judged like any other entry, at submit and at cancel. A cancel of the split's own Repack carries no flag, so the QC hold gate judges it (the new Container's Batch leaves Receiving) and refuses it unless that Batch is Passed or the user holds QC Hold Override. (The first 2.5.0 build exempted any Repack that kept every row in one warehouse.)
- **G2 at a cancel (review finding 4).** Cancelling a Stock Entry whose row put stock INTO Powder Rejected (from Powder Receiving, from anywhere else, or from nowhere) takes it out of Powder Rejected again: refused unless the user holds Quality Manager. Stock Entry `before_cancel`, and `on_cancel` when `ignore_validate` skipped it; the stored rows are judged. The QC hold gate's cancel line does not see a row between two hold warehouses (Receiving and Rejected both carry the flag), so this is the only check on it. G1, G3 and G4 are still not judged at a cancel. Inert while Powder Rejected is not set. One new sentence, English and Spanish.
- **The Laboratory Work Order's output goes to the SFG powder warehouse (review finding 7; F.5).** At the Manufacture of a Laboratory Work Order (`powder_receipt.laboratory_pair`), a finished row of the pair's laboratory item (A030x; `is_finished_item`, or that item with no source) whose target is not the settings' `sfg_powder_warehouse` is refused ("G3 output", beside G1-G4). On the Work Order, as G4 does for a Dry Work Order: `before_validate` fills an EMPTY target of a Laboratory Work Order with that warehouse, `validate` refuses another target. A Work Order being saved is recognised on its own production item and BOM (`powder_receipt.laboratory_pair_of`). Inert while `sfg_powder_warehouse` (or the pairs table) is empty. An existing draft Laboratory Work Order with another target is refused at its next save until corrected; submitted ones are not touched. Two new sentences, English and Spanish.
- Tests: `tests/test_powder_receipt_428.py`, `tests/test_powder_gates_428.py`.
- 2.5.0 also carries the entries below, down to [2.4.0], which were built without a version of their own (TASKS-384 to TASKS-419).

- **TASKS-419 (decisions 413, 416).** Tests the verifier found missing, no code change in the check: S3b (the nearest certificate in force is Approved with result Pass and not yet Certificate Shared: check 2 refuses; fails when the state test, or the docstatus test, is dropped) and S11 (a Delivery Note or Sales Invoice to an internal customer is judged like any other; fails when an exemption is added). The draft Quality Hold of a rejected Quality Inspection is now made by amb_w_spc's server-only `quality_hold.draft_for_inspection`, looked up when called: only a hold made through it carries origin "Quality Inspection" and the link, so a hand-made hold cannot suppress an inspection's draft. With an amb_w_spc that lacks the function, no draft is made and the failure is logged.
- Check 2's refusal names the nearest record's certificate in force by its own type and state ("the certificate in force on lot record X, the nearest record with one, is not a Certificate Shared COA AMB with result Pass: COA AMB2 N (Approved, Pass)").
- **Shipping check, behaviour change from TASKS-406 (review of TASKS-414).** Check 2 now finds the nearest record with a certificate in force by the certificates app's rule, which counts COA AMB2 as well (Approved, docstatus 0, approved by a person other than its filler); TASKS-406 read COA AMB only. So a sub-lot whose own Approved COA AMB2 is in force is the nearest record and refuses check 2 (a COA AMB2 is never Certificate Shared and lists no customer), even when the lot above has a shared Pass COA AMB listing the customer (decision 388 as built). Tests: the agreement test's data now carries COA AMB2 rows, so a divergence between the stand-in and the real rule on COA AMB2 is caught; an override under a hand hold passes the shipping check and leaves its Info Comment.
- **A rejected Quality Inspection proposes a hold (TASKS-414 Part B.3, decision 402).** On submit of a Quality Inspection that is Rejected and whose lot links a Batch AMB, a DRAFT Quality Hold (amb_w_spc) is created for that record: origin "Quality Inspection", linked to the inspection. A draft is not in force; Quality submits or discards it. One per inspection; a failure is logged ("Quality Hold Proposal Error") and never fails the inspection. **Inert until the site config key `rnd_qi_draft_hold` is 1**; nothing when amb_w_spc has no Quality Hold. Hooked beside the Non Conformance proposal. Tests: `tests/test_qi_draft_hold_414.py`.
- **Shipping check, TASKS-414 Part A (decisions 388–395).** Check 2 counts a certificate only if the certificates app's own rule counts it for a release (decision 395): `amb_w_tds.certificate_rules.standing_certificates`, looked up when called (`frappe.get_attr`, only when amb_w_tds is installed; never imported at module load, so this app still installs without it and check 2 then refuses). A certificate shared before the two-person record existed (no filler recorded), or approved by its own filler, does not count; the nearest record with a certificate IN FORCE decides (388). The refusal is an HTML list, one failing lot per line, each line escaped. Tests: the real rule from the certificates app is run against the same data and must agree with the tests' stand-in; a test fails on any repeated key in a dict literal of `hooks.py`.
- **Shipping check on Delivery Note and Sales Invoice with stock update (TASKS-406; decisions 295, 297, 298, 323; VM3's F9).** At submit (`before_validate`, which Frappe runs even under `ignore_validate`, and again at `on_submit`), every lot a Delivery Note or a Sales Invoice with `update_stock` ships (rows of `items` and `packed_items`; the batches of a Serial and Batch Bundle) must pass three checks, each with its own message naming the row, the Batch, the lot record and the check: (1) released: the QC hold gate's own verdict (Batch AMB Passed, no hand hold on the way up `parent_batch_amb`, loop guard); (2) a COA AMB in Certificate Shared (submitted) with result Pass on the NEAREST record, from the row's lot record up, that has a standing certificate (Approved or Certificate Shared): a record with its own certificate decides for everything below it, as in amb_w_spc's write-down; (3) the document's customer is on that certificate's customers list. Fails closed as the Stock Entry gate does: a Batch with no Batch AMB, and a batch-tracked row naming no lot, are refused. Returns and invoices without stock update are not judged; cancel is not judged. Override: the existing role `QC Hold Override`, recorded by the same Info Comment at `on_submit`. **Inert until the site config key `amb_shipping_check` is 1** (`bench --site <site> set-config amb_shipping_check 1`): no DocType, Custom Field, fixture, patch or migrate; restart. No version change in this branch.
- Tests: `tests/test_shipping_check_406.py`.
- **Work Order form: "Certificate" (TASKS-384 B2).** A saved Work Order shows Create > Certificate. The certificate belongs to the lot record (Batch AMB), so the button works through it: it looks for the lot records whose `work_order_ref` is this order; none: a message that a lot record is needed first; one: that lot; several: the user chooses. It then calls `amb_w_tds.api.certificate.make_certificate_for_lot` (the certificates app decides the type and fills the certificate on the server) and opens the returned document. Containers (level 3 and below) are not offered. A refusal is the server's own message. Form script only (`public/js/work_order.js`): no Python, fixture, patch or migrate; needs `bench build` / assets and the `amb_w_tds` function of the same task. No version change in this branch.
- Tests: `tests/test_work_order_certificate.py`.
- **QC hold gate walks up (TASKS-387 item 3.1, decision 323).** Besides requiring the lot's own Batch AMB (the record `Batch.custom_batch_amb` names) to be Passed, the gate walks up `parent_batch_amb` from it and refuses when any record on the way, the linked one included, has `status_source` "Hold action"; the refusal names the held record (and the override Comment shows "Hold action on <record>"). The lot app keeps the records below a held record at their own status, so the gate is the one place where that hold binds. One read per level (quality status, source, parent), cached per Stock Entry; the walk ends at a record without a parent, at a record already seen (a loop) or at a parent that does not exist (the lot is refused, naming it). A site whose Batch AMB has no `status_source` judges as before (one record's quality status, no walk); with `status_source` but no `parent_batch_amb`, the linked record's own hold is judged. Read errors are not caught. Override and Administrator as before. Python only: no fixture, patch or migrate; restart.
- Tests: `tests/test_qc_hold_gate.py` (`TestHoldAbove`).

## [2.4.0] - 2026-11

- **QC hold gate (TASKS-337 item 6, decision 59; TASKS-342):** a Stock Entry that takes a lot out of a warehouse flagged `custom_qc_hold` is refused at submit (first line `before_validate`, which Frappe runs even under `ignore_validate`; second line `on_submit`), and so is the CANCEL of a Stock Entry that put a lot into one (`before_cancel`; `on_cancel` when validation was skipped), unless that lot's Batch AMB `quality_status` is Passed. Flagging a GROUP warehouse is refused (the gate does not follow children: flag each leaf). A lot with no Batch AMB link, or a batch-tracked row naming no lot, is refused; transfers between two flagged warehouses, returns into one, receipts and finished-item rows are not judged. Override: role `QC Hold Override`, each override leaves one Info Comment on the Stock Entry with the user, the action and, per lot, its status, quantity and warehouse.
- **Inert until a warehouse is flagged.** New Custom Field `Warehouse.custom_qc_hold` (Check) and Role `QC Hold Override` ship as fixtures: **migrate needed**. Stock Entry only; Delivery Note and other stock documents are not gated. Group warehouses: flag each leaf.
- **TASKS-344:** the first line judges a submit on the rows as ERPNext's `validate_warehouse` will leave them (header `from_warehouse` / `to_warehouse` fallback and purpose rules, judging only: nothing on the document is changed), so an entry with header-only warehouses is stopped before the ledger posts; the override Comment of a submit is written at `on_submit` (a document submitted in one call has no row yet at `before_validate`); the flagged-group refusal also runs at the Warehouse `before_validate` (`ignore_validate` skips `before_save`).
- **TASKS-349 decision 94:** only Quality Manager and System Manager may change `custom_qc_hold` on a Warehouse (set, clear, or insert a new Warehouse with it set); anyone else is refused with a permission error. Server check at the Warehouse `before_validate`, so `ignore_validate` does not skip it; a save that does not touch the flag is not judged. Administrator passes (it holds every role); `QC Hold Override` alone does not. `frappe.db.set_value`/`db_set`/SQL run no doc event and are not covered.
- **TASKS-350 decision 102 (second layer):** `Warehouse.custom_qc_hold` is at permission level 1. Everybody who can read a Warehouse still reads the flag (read-only); only Quality Manager and System Manager can edit it in the form. A save by anyone else that carries a different flag value has the value put back by Frappe before the server check of decision 94 sees it (no error); the server check still refuses when the write bypasses permissions. **Migrate needed** (fixture row permlevel 0 -> 1, plus the post-model-sync patch `patches.v2_4.hold_flag_permlevel`, which adds Custom DocPerm rows at permission level 1 derived from the site's own level-0 rows and changes no level-0 row). Way back: `bench --site <site> execute rnd_warehouse_management.patches.v2_4.hold_flag_permlevel.rollback`, then migrate the older code.
- **TASKS-353 decision 108:** the way back (`hold_flag_permlevel.rollback`) also removes the patch's own Patch Log row, so a later migrate of this code runs the patch again and the level-1 rows come back with the field level, with no step by hand.
- **TASKS-361 (round 9a):** the hold-flag patch no longer fails on a Custom DocPerm row whose role was deleted (the row is left as it is and named in one log line); the flag's value is read with `cint` everywhere, so the text `"0"` is a cleared flag; the way back removes only rows the patch itself made (recorded in the site default `rnd_hold_flag_docperms`) and keeps the copy of the standard rows when a person has added or changed a row since.
- **TASKS-365 (round 9c):** the patch's lines (a row of a vanished role, a kept copy, an unreadable record) also go to a log file of their own, `logs/rnd_hold_flag.log` at the bench and under the site (stderr where the bench streams its logs); a record `rnd_hold_flag_docperms` that cannot be read (not JSON, `null`, a list) makes the patch and the way back say so plainly and change nothing, without failing the migrate; with the record deleted the way back says what it finds and what it cannot do; the "copy KEPT" line counts the rows added by hand, changed and deleted.
- Tests: `tests/test_qc_hold_gate.py`, `tests/test_hold_flag_permlevel.py`.

## [2.3.3] - 2026-11

- `qi_automation.py` (TASKS-335 D-10): the Manufacture hook no longer raises 1054 after inserting the inspection (it writes `custom_work_order` only where the Quality Inspection has that field; no repository ships it), and both `frappe.log_error` calls pass `title=` / `message=` (the Error Log class had been the per-document message). New optional site-config key `rnd_auto_quality_inspection`: absent = automatic inspection on (unchanged), `0` = off. No migrate, no fixture; restart.
- Not changed: the inspection still reads Rejected (ERPNext judges the empty readings); no neutral state exists in the Select.
- The switch `rnd_auto_quality_inspection` is read with care (TASKS-365, S-1): the text `"0"` or `"false"` typed in quotes in `site_config.json` turns it off, as the number `0` and `false` do.
- Tests: `tests/test_qi_automation_tasks335.py`.

## [2.3.2] - 2026-11

- `hooks.py`: removed the include of `warehouse_temperature.js` — `app_include_js` (`/assets/rnd_warehouse_management/js/warehouse_temperature.js`) and the `Warehouse` entry of `doctype_js` (`public/js/warehouse_temperature.js`). The file is in no commit of this repository (added to the hooks by `d640059`, 2026-01-25, never committed), so every Desk page requested it and got a 404. No behaviour change: nothing was ever loaded from it. No fixture, patch, DocType, Python or JS change. Tests: `tests/test_hooks_includes.py`.
- **Placeholder, not forgotten:** `warehouse_temperature.js` was the placeholder of a Warehouse temperature UI (added to the hooks by `d640059`, 2026-01-25; the file was never committed). It is intentionally NOT recreated here. It is planned for a later phase, to be built and re-registered together with the IoT bot fleet `bot_iot_l01` … `bot_iot_l34` (some of the bots are in warehouses); until then no Desk include points at it. See "Roadmap / placeholders" in the README.
- Noted, not changed: `d640059` also re-pointed `doctype_js["Warehouse"]` from the existing `public/js/warehouse.js` to the missing file, so `warehouse.js` (a "Warehouse Dashboard" button calling `rnd_warehouse_management.api.get_warehouse_dashboard`, which this repository does not define) has not loaded since 2026-01-25.

## [2.3.1] - 2026-11

- Stock Entry Approval Rule, button "View Applicable Stock Entries": the Stock Entry list is now filtered with an **equality** on the exact `custom_sap_movement_type` option (`<code> (<label>)`, read from the Stock Entry meta), not `like <code>%`. Frappe 16.17.5's filter UI lists `like` as an invalid condition for a Select field and drops it, so 2.3.0 opened an unfiltered list (measured on VPT: "20 of 373" instead of "20 of 42"). A code with no matching option (or an empty Movement Type) opens nothing and shows a message instead of an unfiltered list. JavaScript only: no fixture, hook, DocType, patch or Python change; the 2.3.0 migrate effects are unchanged. Tests: `tests/test_approval_rule_button.py` (needs `node`).

## [2.3.0] - 2026-11-03

- Stock Entry `custom_sap_movement_type` (Select) now lists all 16 codes in use, `code (description)`: 101, 102, 103, 104, 105, 106, 107, 108, 109, 261, 281, 311, 313, 501, 545, 561. 261/311 keep prod's labels; **561 is `561 (Initial Entry - Stock Balance)` — the string the 42 submitted Stock Entries on prod store** (the `… / Material Receipt` label of `0ca2d4e` would have left them un-editable: a Select value outside `options` throws on every save that is not a cancel; TASKS-272b); the rest take the Movement Type record's own description (313: its name + purpose; 108/109 read `108 (Send to Subcontractor)` and `109 (Stores Movement / Material Issue)` — the records' description text named a Stock Entry Type that contradicted their purpose and was corrected, TASKS-272d); 281 = "Goods Issue for Sampling" (prod's Movement Type Master MT-281; Hugh's ruling 2026-11-03); 501 = "Receipt without Purchase Order" (docs_TECHNICAL_SPECIFICATIONS.md MT-501).
- `fixtures/movement_type.json`: records `281` and `501` added (501 → Material Receipt; 281 → Material Issue, as 103 and 109 — Hugh's ruling 2026-11-03).
- One list, `rnd_warehouse_management/sap_movement_types.py`, now feeds `bootinfo.sap_movement_types` and the installer's Movement Type seed (which used to seed 101/261/311 only, keyed by purpose); `tests/test_sap_movement_types.py` asserts the fixture records, the Select options, boot and installer agree.
- `amb_w_spc/fixtures/custom_field.json` ships the same 25 Stock Entry Custom Fields and syncs after this app at every migrate, so it carries the identical options (its own PR); a change to this file alone is undone in the same migrate.
- In-app readers compare the leading code (`sap_code()`): the Jinja `format_sap_movement_type`, the approval dashboard's movement-type filter, the approval rule's "view applicable Stock Entries" link. Site-side readers that still compare bare `'261'`/`'311'` are reported in the PR, not changed.

## [2.2.0] - 2026-10-20

### Changed
- 2.2.0 — Work Order workflow `Work Order Scheduling` replaces `Starting Work Order`: Draft → Schedule (Planeacion) → Scheduled (docstatus 1) → Cancel (Planeacion, Manufacturing Manager) → Cancelled; Don't Override Status; new fixtures Workflow State / Workflow Action Master / Role Planeacion; `before_insert` resets `workflow_state` on amended Work Orders and Stock Entries; `after_migrate` maps existing Work Orders' states by docstatus, closes the old workflow's Open Workflow Actions (state not Draft / Scheduled / Cancelled; status Completed — Workflow Action allows only Open / Completed; pending actions of the new workflow are never touched), deletes the old workflow. Requires `bench migrate` on each site.
- Planeacion is granted in addition to Manufacturing User; it gates Schedule and Cancel and widens the Work Order list (every Work Order), it grants no document permission by itself.
- Rule: Workflows on Work Order and Stock Entry are edited in the repo only; a UI edit on a site is wiped at the next migrate.

## [2.1.1] - 2026-10-18

### Fixed
- 2.1.1 — hourly `update_zone_status` no longer re-saves Work Orders; writes the five zone fields with `db.set_value(update_modified=False)` only when they change; no Version, no notifications, no required_items re-derivation; manual endpoint uses the same path.

## [1.0.0] - 2025-08-15

### Added
- 🎆 Initial release of RND Warehouse Management
- 🏢 SAP Movement Type integration (261 FrontFlush, 311 BackFlush)
- ✍️ Dual-signature approval workflow for Stock Entry
- 🟢🔴 Red/Green zone logic for Work Order material tracking
- 📜 Professional GI/GT Slip print format with signature display
- 🏦 Advanced warehouse management with type classification
- 🔄 Transit warehouse support for material movement tracking
- 🌡️ Temperature control settings for sensitive materials
- 📊 Warehouse capacity management and utilization tracking
- 🔒 Role-based permissions (Warehouse Supervisor, Kitting Supervisor, Zone Manager)
- 🚀 Custom JavaScript enhancements for Stock Entry and Work Order forms
- 🎨 Professional CSS styling for zone status and signature fields
- 🔧 Server scripts for workflow automation and validation
- 📅 Scheduled tasks for zone status updates and maintenance
- 📧 Email integration for GI/GT Slip distribution
- 📱 Mobile-responsive design for field operations
- 🔌 Comprehensive API for integration and automation
- 📈 Dashboard enhancements with real-time zone status
- 🔍 Advanced material status tracking and shortage analysis
- 📝 Professional documentation and installation guides

### Features

#### SAP Movement Types
- **261 (FrontFlush)**: Goods Issue for Production
  - Single signature requirement (Warehouse Supervisor)
  - Validates source/target warehouse types
  - Automatic zone status calculation
- **311 (BackFlush)**: Transfer for Kitting  
  - Dual signature requirement (Warehouse + Kitting Supervisors)
  - Enhanced workflow with kitting approval
  - Complete material transfer tracking

#### Workflow Management
- Draft → Pending Warehouse Approval → Warehouse Approved → Kitting Approved
- Digital signature capture with timestamp
- Role-based state transitions
- Automatic GI/GT slip generation
- Email notifications and alerts

#### Zone Status Logic
- Real-time material availability calculation
- Automatic Red/Green zone assignment
- Work Order material completion percentage
- Missing materials tracking and reporting
- Integration with BOM requirements

#### Print Format
- Professional GI/GT Slip design
- Signature image display
- SAP movement type badges
- Zone status indicators
- Company branding support
- Mobile-optimized layout

#### Warehouse Management
- **Types**: Raw Material, Work In Progress, Finished Goods, Transit, Rejected
- Hierarchical warehouse structure
- Transit warehouse for movement tracking
- Temperature control configuration
- Capacity utilization monitoring
- Custom warehouse codes

#### Custom Fields Added

**Stock Entry**:
- `custom_sap_movement_type` - SAP Movement Type selection
- `custom_work_order_reference` - Link to Work Order
- `custom_zone_status` - Red/Green zone status
- `custom_material_completion_percentage` - Material completion %
- `custom_warehouse_supervisor_signature` - Warehouse supervisor signature
- `custom_kitting_supervisor_signature` - Kitting supervisor signature
- `custom_gi_gt_slip_number` - GI/GT slip reference number

**Work Order**:
- `custom_current_zone_status` - Current zone status
- `custom_material_completion_percentage` - Material completion %
- `custom_last_stock_entry` - Reference to last stock entry
- `custom_missing_materials_json` - JSON data of missing materials

**Warehouse**:
- `custom_temperature_control` - Temperature control flag
- `custom_target_temperature` - Target temperature setting
- `custom_warehouse_code` - Unique warehouse code
- `custom_is_zone_warehouse` - Zone warehouse flag
- `custom_max_capacity` - Maximum capacity setting

#### Server Scripts
- Stock Entry signature validation
- Work Order zone status automation
- SAP movement type validation
- Warehouse type enforcement
- Automatic field calculations

#### Scheduled Tasks
- **Hourly**: Zone status updates for active Work Orders
- **Daily**: Signature cleanup, warehouse utilization reports
- **Background**: Email notifications and alerts

#### API Endpoints
- Work Order material status checking
- Zone status updates
- Warehouse hierarchy creation
- Custom Stock Entry creation
- Dashboard data retrieval

### Technical Details

#### Dependencies
- ERPNext v15.0+
- Frappe Framework v15.0+
- Python 3.8+

#### Database Changes
- 13 custom fields across 3 DocTypes
- 5 new workflow states
- 5 workflow actions
- 7 workflow transitions
- 3 custom roles
- 1 comprehensive print format

#### File Structure
```
rnd_warehouse_management/
├── rnd_warehouse_management/
│   ├── warehouse_management/     # Core business logic
│   ├── fixtures/                  # Installation data
│   ├── patches/                   # Migration scripts
│   ├── public/                    # Client-side assets
│   └── templates/                 # Jinja templates
├── docs/                          # Documentation
└── README.md                      # Main documentation
```

### Installation

```bash
# Get the app
bench get-app https://github.com/minimax/rnd_warehouse_management.git

# Install on site
bench --site [site-name] install-app rnd_warehouse_management

# Migrate and restart
bench --site [site-name] migrate
bench restart
```

### Breaking Changes
None - This is the initial release.

### Migration Notes
- Existing Stock Entries will be updated with default SAP movement types
- New custom fields will be added to Stock Entry, Work Order, and Warehouse
- Workflow will be created for Stock Entry approval process
- Custom roles will be created for warehouse management

### Known Issues
None currently identified.

### Security
- Digital signature validation
- Role-based access control
- Warehouse type enforcement
- Workflow state validation
- Data encryption for sensitive fields

---

## Version Planning

### [1.1.0] - Planned Q1 2025
- Mobile app integration
- Barcode scanning support
- Advanced analytics dashboard
- Multi-language support

### [1.2.0] - Planned Q2 2025
- IoT sensor integration
- Machine learning forecasting
- External WMS integration
- Enhanced reporting engine

---

**Maintained by MiniMax Agent**