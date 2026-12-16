# The ePIC Hardware Database

This is a Django implementation of the Hardware Database inspired by *The Component
Database User Guide* (Argonne National Laboratory). The Hardware Database is the
candidate central repository for documenting, organizing, and tracking components used
in ePIC and EIC project.

Salient features:

* Inventory items are created based on the description in the _Component Catalog_
* Location and custody of each items is managed
* Locations are described as a hierarchy of the following
  1. Institution
  2. Building
  3. Room
  4. Cabinet
  5. Shelf

  Inventory items must always have a location, and it must be a room or something
  inside one (cabinet, shelf) — a building is only the parent a room sits in.
* Roles: all items are categorized based on _Groups_ and _Systems_, the latter providing a more detailed level of granularity
* Users can be members of multiple groups. Any operations on the catalog and inventory items owned by a Group are limited to members of that group.
* The Database supports complex entities (assemblies), termed _Designs_.
* Designs are based on _Templates_ and become complete units once all elements inside the template are populated with inventory items.

---

## Table of Contents

1. [Overview](#overview)
2. [Project Structure](#project-structure)
3. [Quick Start](#quick-start)
4. [Data Model](#data-model)
   - [Institutions and Locations](#institutions-and-locations)
   - [Domain 1 — Component Catalog](#domain-1--component-catalog)
   - [Domain 2 — Component Inventory](#domain-2--component-inventory)
   - [Domain 3 — Designs](#domain-3--designs)
   - [Cross-Domain: Properties and Logs](#cross-domain-properties-and-logs)
   - [Ownership](#ownership)
5. [Django Admin](#django-admin)
6. [Web UI](#web-ui)
7. [Python Client, CLI, and MCP Server](#python-client-cli-and-mcp-server)
8. [Seed Data](#seed-data)
9. [Schema Diagram](#schema-diagram)
10. [Design Decisions](#design-decisions)
11. [Note for testers/developers](#note-for-testersdevelopers) — resetting the database
12. [Deployment](#shell-environment-for-deployment) — environment and updating the running code

---

## Overview

This database captures three interrelated domains:

| Domain | Purpose |
|--------|---------|
| **Component Catalog** | Reference library of every component *type* — custom-fabricated or commercial — with metadata, drawings, vendors, and properties. |
| **Component Inventory** | Physical instances of catalog items, each with a unique tag, tracked to a specific room, cabinet, or shelf at a specific institution. |
| **Design Library** | Bill-of-Materials groupings: named assemblies of components and sub-assemblies, with hierarchical nesting and installed-instance tracking — plus reusable **Design Templates** for planning an assembly before any of it physically exists. |

A **Property catalog** (curated by admins) lets operators attach typed,
unit-aware metadata (weight, dimensions, datasheets, ...) to components,
inventory items and designs by picking from a list. A unified **Log** system records maintenance, inspection, and
lifecycle events across all domains.

---

## Project Structure

```
epic-hdb/
├── manage.py
├── hdb_project/                 # Django project (settings, root URLconf)
│   ├── settings.py
│   ├── urls.py
│   ├── asgi.py
│   └── wsgi.py
├── hdb/                         # The "hdb" Django app — all models, views, admin
│   ├── models.py                # All data models
│   ├── admin.py                 # Django admin configuration
│   ├── views_web.py             # Server-rendered web UI views
│   ├── urls_web.py              # Web UI URL routes
│   ├── views.py / serializers.py  # Optional REST API (only if djangorestframework is installed)
│   ├── migrations/              # tracked in git; production is upgraded with these
│   │   └── 0001_initial.py ... 0010_*.py
│   ├── management/commands/
│   │   └── seed_hdb.py          # Sample data loader
│   └── templates/cdb/           # Web UI templates — NOTE: this directory is still
│                                 # named "cdb" (pre-dating the project's cdb→hdb
│                                 # rename); the app itself is fully "hdb", only this
│                                 # template subdirectory's name is a known, pending
│                                 # cleanup, not a functional issue.
├── client/                      # hdb_client library, CLI, and MCP server — see client/README.md
│   ├── hdb.py                   # Command-line interface (incl. nuke-database)
│   ├── mcp_server.py            # MCP server (for AI assistants / MCP clients)
│   ├── smoke_test.py            # End-to-end test for the MCP server
│   ├── requirements.txt
│   ├── README.md                # Full client/CLI/MCP reference — usage mechanics live here
│   └── hdb_client/              # Programmatic query client (package)
│       ├── client.py            # HDBClient (combined entry point)
│       ├── catalog.py           # CatalogClient
│       ├── inventory.py         # InventoryClient
│       ├── designs.py           # DesignClient (designs + design templates)
│       ├── locations.py         # LocationClient
│       ├── systems.py           # SystemClient
│       ├── access.py            # Ownership/permission checks shared by all writes
│       ├── maintenance.py       # Superuser-only database reset (CLI only, not in MCP)
│       └── serializers.py       # Plain-dict output shaping (no DRF dependency)
├── data/                        # YAML input files for the client (loaded by seed_hdb too)
│   ├── new_crystal.yaml
│   ├── bemc_tower_template.yaml
│   ├── btof_split/              # BTOF Stave/Half-Stave/Stavelet, one template per file
│   └── btof_stave_templates.yaml   # DEPRECATED, superseded by btof_split/
├── deploy/                      # Versioned deployment files (env.example, httpd, systemd)
└── assets/
    ├── docs/The_Legacy_Component_Database_User_Guide.pdf   # The original ANL inspiration
    └── images/                  # Reference photos used by seed_hdb.py
```

---

## Quick Start

**Requirements:** Python 3.12+, Django 6.0.x, plus `qrcode[pil]` (the
web UI's inventory QR-code page needs it — everything else only needs Django).

> Upgraded from Python 3.10 / Django 5.2 to Python 3.12 / Django 6.0.8 in
> 2026-08. The codebase needed one code change for the jump to Django 6
> (`CheckConstraint`'s `check=` argument was removed in favor of
> `condition=`); everything else carried over unchanged. To set up a
> matching Python 3.12 environment via `uv`, see `setup_py312_env.sh` and
> `requirements-py312.txt` in `attic/`.

```bash
pip install django "qrcode[pil]"

# Apply all migrations (creates db.sqlite3):
python manage.py migrate

# Load sample ePIC detector data:
python manage.py seed_hdb

# Start the development server:
python manage.py runserver

# Web UI:
#   http://127.0.0.1:8000/           (login, then Dashboard)
# Admin interface:
#   http://127.0.0.1:8000/admin/
# Either way, log in as:
#   Username: admin   Password: admin
#   (or: maxim / maxim — also a superuser, see Seed Data below)
```

To use the Python client from the Django shell, add `client/` to the path first:

```bash
PYTHONPATH=client python manage.py shell
```

```python
from hdb_client import HDBClient
client = HDBClient()

# Find where a component is located (pass a UUID primary key)
client.where_is("5a2c5c0e-479b-4e2f-a7cb-caea37435506")

# Get a full Bill of Materials
client.designs.bom("BEMC tower")
```

See [Python Client, CLI, and MCP Server](#python-client-cli-and-mcp-server)
below for where to go for the complete reference.

---

## Data Model

### Institutions and Locations

**`Institution`** is the top-level geographic anchor, representing a
collaborating lab or facility (e.g. BNL, CUA, UIC). Every location
must belong to an institution, enabling inventory tracking across multiple
sites.

| Field | Description |
|-------|-------------|
| `name` | Full name (unique) |
| `abbreviation` | Short code, e.g. `BNL` |
| `country` / `city` | Site geography |
| `url` | Homepage |

**`Location`** represents a physical place within an institution, organized
in a self-referential hierarchy: Building → Room → Cabinet → Shelf → Other.

| Field | Description |
|-------|-------------|
| `name` | Location name |
| `location_type` | `building`, `room`, `cabinet`, `shelf`, `other` |
| `institution` | FK to owning Institution (required — deleting an Institution with Locations still attached is blocked, not cascaded) |
| `parent` | FK to parent Location (self-referential) |

`Location.full_path()` (used by `__str__`) returns the full slash-separated
path, e.g.: `BNL / Bldg.510A`.

Every `User` also has a **`UserProfile`** with a mandatory `institution` FK —
a user's home institution, used to group "who's at which site" (e.g. the
`users_at_institution()` client method).

---

### Domain 1 — Component Catalog

**`Component`** — one entry per unique component *type*.

| Field | Description |
|-------|-------------|
| `name` | Unique together with `project` |
| `alternate_name` | Optional secondary name |
| `model_number` | Vendor or internal model number |
| `description` | Free-text description |
| `project` | e.g. `ePIC` (default) |
| `technical_system` | FK → `TechnicalSystem` |
| `sources` | M2M → `Source` via `ComponentSource` |
| *(OwnedModel)* | Ownership + timestamps — see [Ownership](#ownership) |

**`TechnicalSystem`** — an engineering subsystem (e.g. `BEMC-CRYSTAL`,
`BTOF-Sensor`). Acts as a chapter in the catalog, and carries its own `group`
FK (a Django `Group`) identifying the team responsible for it —
`ComponentInstance` inherits its `technical_system` from its `Component`
automatically if not set explicitly.

`TechnicalSystem.name` and `Group.name` are independent, unrelated strings —
there's no naming convention or code that ties them together, and nothing
requires a `TechnicalSystem` to be named after its `group` (or vice versa).
This repo's seed data just happens to *look* related because it follows an
informal `<GROUP>-<ROLE>` convention (`BEMC-CRYSTAL`/`BEMC-PM` → group
`BEMC`; `BTOF-Sensor`/`BTOF-Readout` → group `BTOF`; `PFRICH-HRPPD` → group
`PFRICH`) purely for human readability. The actual link between the two
models is only the one nullable FK, `TechnicalSystem.group`, set once at
creation — see the Django-admin note below for how that field is (and isn't)
kept in sync.

**`Source`** — vendor or manufacturer. The `ComponentSource` through-table
adds `part_number`, `cost`, and `role` (`vendor` / `manufacturer` / `both`)
per (component, source) pair.

---

### Domain 2 — Component Inventory

**`ComponentInstance`** — one row per physical item.

| Field | Description |
|-------|-------------|
| `tag` | Human-readable label |
| `serial_number` | Vendor serial number |
| `component` | FK → `Component` (catalog type) — `PROTECT`ed, so a Component with instances can't be deleted out from under them |
| `technical_system` | FK → `TechnicalSystem`, auto-inherited from `component` if left unset |
| `location` | FK → `Location` (where it currently is) |
| *(OwnedModel)* | Ownership + timestamps |

Each instance inherits all properties of its parent `Component` and may
override the ordinary ones with its own value (`InstanceValue`); properties the
component marks **fixed** cannot be overridden.
`ComponentInstance.effective_properties()` merges the two (the override if
there is one, else the component's value).

---

### Domain 3 — Designs

This is the most structurally interesting part of the schema, because it's
actually **two related but distinct models** — mixing up their capabilities
is the easiest way to be surprised by this part of the database. This
section is the authoritative explanation; `client/README.md` covers the
`hdb_client`/CLI *mechanics* for working with both and links back here for
the *why*.

#### `Design` — a real, buildable assembly

| Field | Description |
|-------|-------------|
| `name` | Unique design name |
| `description` | Functional description |
| `project` | e.g. `ePIC` |
| `template` | FK → `DesignTemplate`, nullable — set if this design was instantiated from one |
| `location` | FK → `Location`, nullable — a design lives in exactly one place; placeholder-filling only offers inventory stored there |
| *(OwnedModel)* | Ownership + timestamps |

**`DesignElement`** — one slot within a design.

| Field | Description |
|-------|-------------|
| `element_name` | Unique within the design |
| `component` | FK → `Component`, nullable — set for a leaf element |
| `child_design` | FK → `Design`, nullable — set for a sub-assembly element (**real nesting**, arbitrarily deep) |
| `quantity` | Number of this element required (applies to either kind) |

Exactly one of `component` or `child_design` is set per element
(`element_type()` returns `"COMPONENT"` or `"DESIGN"` based on which), and
`quantity` is at least 1. A design also can never contain itself, directly
or through deeper nesting. All three rules are enforced the same three ways
as for template elements: `DesignElement.clean()` (so the admin shows a
friendly error), `save()` (which always calls `clean()`, covering the web
views, `hdb_client` and scripts), and database `CheckConstraint`s as a
backstop against anything that bypasses `save()` (`bulk_create`, raw SQL).
The deeper-cycle check compares across rows, so it is Python-only; the DB
constraint only catches a design that is directly its own child.

**`DesignElementInstance`** — a separate join table, *not* a field on
`DesignElement`: one row per physical `ComponentInstance` installed into one
slot. A `DesignElement` with `quantity=4` (e.g. "SiPM x 4") can accept up to
four of these, each pointing at a distinct instance. A `ComponentInstance`
can be installed in at most one slot anywhere in the whole database at a
time — enforced by a database-level `unique` constraint on `instance`, not
just a UI check.

#### `DesignTemplate` — a reusable blueprint

| Field | Description |
|-------|-------------|
| `name` | Globally unique |
| `description` | Free-text |
| `project` | e.g. `ePIC` |
| `product_component` | FK → `Component`, nullable — the catalog entry for one physically completed instance of this template's assembly (e.g. the "BTOF Stavelet" template's `product_component` is the "BTOF Stavelet" `Component`), so it can be tracked as inventory once built. Independent of nesting — see below. |
| *(OwnedModel, minus `owner_user`)* | Group ownership (`owner_group`, `group_writeable`) + audit timestamps. **No individual owner** — see [Ownership](#ownership). |
| `nesting_levels` | Computed property, not a DB column — depth of nested sub-templates beneath this one (1 = flat, every placeholder a leaf component) |

**`DesignTemplateElement`** — one placeholder line.

| Field | Description |
|-------|-------------|
| `element_name` | Unique within the template |
| `component` | FK → `Component`, nullable — set for a leaf placeholder |
| `child_template` | FK → `DesignTemplate`, nullable — set for a nested sub-assembly placeholder once resolved (**real nesting**, mirrors `child_design`) |
| `child_template_name` | The nested sub-assembly's name as uploaded, always set alongside a template-type placeholder — `child_template` may still be null if that name hasn't been uploaded yet (see "Asynchronous, order-independent loading" below) |
| `quantity` | Number needed (applies to either kind) |

Exactly one of `component` or a template reference (`child_template`/
`child_template_name`) is set per element (`element_type()` returns
`"COMPONENT"` or `"TEMPLATE"` based on which — the latter regardless of
whether the reference has resolved yet) and `quantity` is at least 1,
enforced three ways:
`DesignTemplateElement.clean()`/`save()` (a friendly `ValidationError` on
every write path — the web UI, `hdb_client`, direct ORM use), and a
database `CheckConstraint` as a backstop against anything that bypasses
`save()` (`bulk_create`, raw SQL).

#### Asynchronous, order-independent loading

A `child_template` reference doesn't have to already exist when its
parent is uploaded. YAML templates are loaded via `hdb_client`/the `hdb
load-template` CLI command (below), and that loading is asynchronous: a
parent's file can be uploaded before the sub-template it names has been
uploaded at all — from any file, by any uploader, in any order. When the
named template doesn't exist yet, the placeholder is created *pending*
(`child_template` null, `child_template_name` recording the intended
name) rather than failing, and is linked automatically — with the same
cycle/project/owner_group validation an already-existing reference gets
immediately — the moment a template with that name is eventually loaded
(`resolve_pending_template_references()`, called after every upload).

`DesignTemplate.is_complete()` is true only once every placeholder
anywhere beneath a template has resolved; **a Design can never be
instantiated from an incomplete template**, enforced server-side, not
just hidden in the UI. The template detail page shows an "Incomplete"
banner naming exactly what's still pending; the Design Templates list
page flags and can filter to incomplete templates the same way.

#### Templates nest, structurally identically to Designs

`DesignTemplateElement.child_template` mirrors `DesignElement.child_design`
exactly — real, schema-native, unlimited-depth nesting. The two models are
now structurally parallel:

| | `Design` | `DesignTemplate` |
|---|---|---|
| Represents | A real assembly, instantiated or in progress | A reusable pattern, not a design itself |
| Element model | `DesignElement` | `DesignTemplateElement` |
| An element can point at | A `Component` **or** another `Design` | A `Component` **or** another `DesignTemplate` |
| Nests its own kind? | Yes, natively (`child_design`) | Yes, natively (`child_template`) |
| Physical tracking | `DesignElementInstance` pins real `ComponentInstance`s into slots | None on the placeholder itself — but `product_component` lets the *template as a whole* have a trackable product |
| Can reference itself, at any depth? | **Never** — `DesignElement.save()` rejects a `child_design` link that would let a design (in)directly contain itself | **Never** — `DesignTemplateElement.save()` rejects a `child_template` link that would let a template (in)directly nest itself |
| Can nest a template from a different project or owner_group? | Not applicable | **Never** — `child_template` must share both `project` and `owner_group` with its parent template (`DesignTemplate.can_nest`) |
| Locking | None of its own | **Locked** once any `Design` references it as `template` |
| Who can delete it | Any `owner_group` member, or a superuser — and only if it is not a sub-assembly of another design | **Superuser only**, only while unlocked, and only while not nested inside another template (`child_template` is `PROTECT`ed) |

```
DesignTemplate "BTOF Stave"
  └─ element "Half-Stave Assemblies"  x144  → child_template: DesignTemplate "BTOF Half-Stave"
       ├─ element "Stavelet Modules"  x8  → child_template: DesignTemplate "BTOF Stavelet"
       │    ├─ "AC-LGAD Sensors"    x4 → component: "AC-LGAD Sensor"        (leaf)
       │    ├─ "FCFD Readout ASICs" x4 → component: "FCFDv2 Readout"        (leaf)
       │    ├─ "Interposer Boards"  x4 → component: "BTOF Interposer Board" (leaf)
       │    └─ "Flex Cable (FPC)"   x1 → component: "BTOF Flex Cable (FPC)" (leaf)
       │    (product_component: "BTOF Stavelet" -- one built+QA'd stavelet is trackable inventory)
       ├─ "Peripheral Board"      x1 → component: "BTOF Peripheral Board"       (leaf)
       └─ "Cooling Pipe Segment"  x1 → component: "BTOF Cooling Pipe Segment"   (leaf)
       (product_component: "BTOF Half-Stave")
```

Beyond the cycle rule, a `child_template` must also share the parent
template's `project` and `owner_group` (`DesignTemplate.can_nest`,
enforced by `DesignTemplateElement.clean()`/`save()` on every write path,
including a YAML load through `hdb_client`).
Nesting a sub-assembly from an unrelated project has no physical meaning,
and the group that owns a template is responsible for everything
physically built into it at every level — a BTOF assembly can't be built
out of a BEMC group's sub-assembly. There's no DB-level backstop for
either check (both compare across rows, which a `CheckConstraint` can't
do), same as the cycle rule.

`product_component` is what preserves the earlier flat-template scheme's
one real advantage — every intermediate assembly is independently
serial-trackable as its own `ComponentInstance` once actually built — while
keeping it a deliberate, explicit choice per template rather than an
implicit side effect of a naming coincidence. A template with no
`product_component` set is purely a nesting/BOM concept with nothing to
physically instantiate on its own (e.g. a top-level "BTOF Stave" template
might have none, if a whole stave is never itself installed into anything
larger and tracked as one serialized unit).

#### Instantiation and locking

A `DesignTemplate` starts **unlocked**. Its placeholders are defined in a
YAML file and loaded with `hdb_client` / `hdb load-template`; the web UI's
template page is read-only (see [Web UI](#web-ui)). Instantiating it —
via "New from Template" on the Designs page, or programmatically — creates a
real `Design` with `template` set and one `DesignElement` per placeholder.
For a `TEMPLATE`-type placeholder, instantiation **recurses**: a child
`Design` is auto-instantiated from that nested template the same way, and
the new `DesignElement`'s `child_design` points at it — so a multi-level
template produces a fully wired-up multi-level `Design` tree on the first
instantiation, not empty slots to fill in by hand later. `quantity` on a
`TEMPLATE`-type element means what it already means for `child_design` in a
hand-built `Design`: one exemplar child counted that many times when a BOM
is walked (`DesignBOMView.walk()` / `_build_bom()`), not that many separate
`Design` rows.

The instant **any** `Design` exists with that `template`, the template
**locks**. What the lock actually protects today is **deletion**: the
"Delete Template" control disappears and the delete is refused
server-side (`template.designs.exists()`), in both the web UI and
`hdb_client`. The lock isn't a stored flag, so it's automatically
reversible — delete the last `Design` built from a template and the
template becomes deletable again immediately. See "Known limitations"
below for what the lock does *not* cover.

**Deleting a template** is further restricted to **superusers only** (even
more restrictive than editing, which any `owner_group` member can do), and
is blocked while it's referenced as another template's `child_template`
placeholder (`PROTECT`ed at the database level — remove the placeholder, or
delete the referencing template, first). See `client/README.md` for the
exact CLI/API/web-UI mechanics and real output.

#### How it all fits together: from template to built design

The two models answer different questions. A **template** says *what an
assembly is made of* — a list of placeholders ("4 sensors, 4 readout
ASICs, 8 stavelets"), with no physical items in it. A **design** is *one
real attempt to build it* — the same list of slots, which people then fill
with specific serialized inventory items as the physical parts arrive.
Templates are reusable blueprints maintained as YAML; designs are working
records that change as the build progresses.

```
YAML file ──load──▶ DesignTemplate ──instantiate──▶ Design ──install──▶ ComponentInstances
 (git)              (blueprint)      (once per       (slots, one        (physical items from
                    + nested         build)          location)          inventory, one slot each)
                    sub-templates
```

1. **Define the template.** Write the YAML (format in `client/README.md`)
   and load it with `hdb load-template`. The file is the source of truth;
   the template records the file's path, SHA-256 and git commit so
   `hdb verify-template` can later report drift between file and database.
   Sub-assemblies are named by `child_template`, and may be uploaded in
   any order (see "Asynchronous, order-independent loading").
2. **Wait for completeness.** A template is usable only when it is
   *complete* — every placeholder beneath it, at every level, resolves to
   a real component or a complete sub-template. The template page names
   whatever is still pending.
3. **Instantiate.** "New from Template" on the Designs page, by a member
   of the template's `owner_group` (or a superuser), with a unique design
   name. The whole tree is created in one transaction (all or nothing):
   one `Design` per template level, one `DesignElement` per placeholder,
   `quantity` copied over. The requester becomes `owner_user`; the
   `owner_group` comes from the template. Auto-created sub-designs are
   named `<parent design> / <element name>` (with ` (2)`, ` (3)` … on a
   name clash). A log entry is written on the new design. From here on the
   design is an independent copy: later template changes do not reach it.
4. **Choose the assembly location.** A design is built in exactly one
   place. Until one is picked, the page asks for it and offers no
   installation controls. Moving a design moves **everything in it**
   together, atomically: sub-designs at every depth and every installed
   inventory item (which also get their own log entries). The move is
   refused, changing nothing, if a sub-design is also used by a design
   outside this tree, if the target is blank or not a room (or a cabinet
   or shelf in one) while items are installed, or if the user may not edit
   every design and instance in the tree. Installed items cannot be moved
   on their own — their location follows the design.
5. **Install inventory items into slots.** On a design's own page, each
   component slot shows a `k/N` progress badge (`N` = `quantity`) and a
   picker. An item is accepted only if **all** of these hold, otherwise
   the request is ignored: the design has a location; the item is an
   instance of that slot's component; it is stored at the design's
   location; it is not installed anywhere else in the database (also
   enforced by a unique constraint); and the slot has a free place. The
   "x" next to an installed tag frees the slot again. Each install and
   removal is logged on the design. Rows belonging to a sub-design are
   edited on that sub-design's own page. An installed item cannot be
   deleted from inventory until it is removed from its slot.
6. **Read the Bill of Materials.** The design page lists the full tree,
   indented, with installed items shown against their slots. The API
   (`/api/designs/<id>/bom/`) flattens it: component quantities are
   multiplied down through nesting (a sub-design element with `quantity`
   144 counts its child's contents 144 times — one exemplar child
   design, not 144 rows) and summed per component.
7. **Delete, if needed.** Any `owner_group` member (or a superuser) may
   delete a design, unless it is a sub-assembly of another design (remove
   it from there first). Its elements, slot assignments, properties and
   log entries go with it; the inventory items that were installed stay
   in inventory and become free. Sub-designs created for it are deleted
   too — unless a design outside the deleted tree also uses them, in
   which case they are kept. Deleting the last design built from a
   template unlocks that template.

**Who may do what** (enforced server-side on every POST): instantiating,
editing slots, setting the location and deleting a design all need
membership of the design's `owner_group`, or superuser. Creating a
template needs membership of the chosen group (any group for a
superuser); deleting one is superuser-only.

**Where the structure comes from.** The web UI has no control to add or
remove elements of an existing design, or placeholders of a template —
the structure of a design comes from its template (or the admin), and
the structure of a template comes from YAML. This keeps the git-tracked
file the single source of truth.

#### Known limitations

* **The template lock covers deletion, not content.** Reloading a YAML into
  a template that already has designs *adds* any new placeholders in the
  file, leaves existing placeholders' quantities untouched (a changed
  quantity in the file is ignored), and does **not** remove placeholders
  that were dropped from the file. Designs already built are not affected,
  but the template can quietly stop matching what they were built from;
  `hdb verify-template` reports the drift.
* **Designs do not record a template version.** `Design.template` names the
  template only; there is no revision number, so "instantiated from BEMC
  tower" cannot say *which revision* of it.

---

### Cross-Domain: Properties and Logs

Properties come from a **global catalog** maintained by catalog admins
(superusers, or users holding the `hdb.change_propertydef` permission) in the
Django admin. Operators never invent a property: they pick one from the
catalog, grouped by category, or apply a whole **property group** (e.g. "DAQ
Server" brings OS, DB, Power Consumption, ...) in one click.

**`Unit`** — a symbol and the dimension it measures (`mm`/length, `kg`/mass,
`W`/power, `V`, `nA`, `ps`, `°C`, ...).

> **Unit convention.** There is no unit conversion. A property's unit is fixed
> when it is defined, and values are entered in that unit (a weight defined in
> `kg` takes `0.001`, not `1 g` and not `0.001kg`). Keep **one standard unit
> per dimension** (lengths in `mm`, masses in `kg`, ...) so values of
> different properties stay comparable; the admin warns when a new definition
> breaks this. A definition's unit and value type are locked once it is
> attached anywhere; to change them, create a new definition and retire the
> old one.

**`PropertyDef`** — one catalog entry.

| Field | Description |
|-------|-------------|
| `name` | Unique, e.g. `Weight`, `Datasheet`, `Dark Current` |
| `category` | Picker section: physical, documentation, qa, lattice, safety, maintenance, design, status, other |
| `value_type` | `text`, `number`, `choice`, `boolean`, `date`, `file`, `link` |
| `unit` | FK → `Unit` (numbers only) |
| `options` | Allowed values (choice only) |
| `min_value` / `max_value` | Optional limits (numbers only) |
| `default_value` | Pre-filled when the property is attached with no value |
| `retired` | Hidden from the picker; existing values stay |

Each document slot is its own entry (Datasheet, Photo, Drawing, Manual, Test
Report, "Voltage curve", ...) because a component carries **one value per
property**. Definitions in use cannot be deleted (retire them), and changing
limits or options is refused if a stored value would no longer be valid.
**`PropertyGroup`** is a named set of definitions.

Values live in three tables, each with typed columns (a check constraint
guarantees only the column matching the type is filled):

| Model | Holds | Unique on |
|-------|-------|-----------|
| `ComponentProperty` | A component's value, plus `fixed` | (component, definition) |
| `InstanceValue` | An instance's override of a component property | (instance, component property) |
| `DesignProperty` | A design's own plain value (no inheritance) | (design, definition) |

**Fixed values.** `fixed` marks a value that belongs to the component itself
(e.g. the 5 V an IC requires): every instance reads it and cannot override it.
An operator may set it once, when attaching. Afterwards only a catalog admin
may correct the value, remove the property or toggle the flag, each with a
reason that goes to the activity log. A hardware change means a new component
revision, not a correction.

**Who may do what.** *Operator* = member of the object's owner group, or a
superuser (the same rule as everywhere else). *Catalog admin* = superuser or
`hdb.change_propertydef`.

| Action | Operator | Catalog admin |
|--------|----------|---------------|
| Create or edit catalog entries (units, definitions, groups) | no | yes |
| Attach a property or group to a component; edit a non-fixed value | yes | yes |
| Mark a property fixed at attach time | yes | yes |
| Correct a fixed value, toggle `fixed`, remove a fixed property or one that instances override | no | yes, with a reason |
| Set or reset an instance override (non-fixed only) | yes | yes |
| Set or remove a design property | yes | yes |

Every change is written to the activity log of the object it touched. All
writes go through `hdb/properties.py`, which the web UI uses; the REST API is
read-only. `python manage.py check_properties` re-validates every stored value
against its definition (read-only, non-zero exit on problems) and is worth
running after a restore or any bulk edit.

REST endpoints: `/api/property-definitions/`, `/api/units/`,
`/api/property-groups/`; component, instance and design detail include their
properties (instances show the effective values with `fixed` / `overridden`).

**`LogEntry`** — lifecycle event log, attachable to Component,
ComponentInstance, or Design.

| Field | Description |
|-------|-------------|
| `topic` | `general` (blank), `installation`, `inventory`, `design`, `maintenance`, `inspection`, `repair`, `decommission`, `other` |
| `entry` | Free-text log message |
| `attachment` | Optional file upload |
| `logged_by` | FK → Django User |
| `timestamp` | Auto-set on creation |

There's a `/logs/` page (`log_list`) that browses and filters all of them,
and each Component/Instance/Design detail page shows its own via
`related_name="log_entries"`. As of this writing there's no "Add Log Entry"
form anywhere in the web UI — `log_list` is read-only, and a handful of
actions (e.g. deleting an inventory item) create a `LogEntry` automatically
as a side effect — so a free-form entry currently has to go through the
Django admin or direct ORM/client access.

---

### Ownership

Every domain model that can be written to (`Component`, `ComponentInstance`,
`Design`, `DesignTemplate`) inherits from the abstract `OwnedModel`, which
supplies the fields below. **`DesignTemplate` is the one exception: it has no
`owner_user`** (the inherited field is removed) — a template belongs to its
`owner_group` only, and the user who instantiates it becomes the `owner_user`
of the resulting `Design`.

| Field | Description |
|-------|-------------|
| `owner_user` | Individual owner (Django User) |
| `owner_group` | Owning group (Django `Group`) |
| `group_writeable` | Whether group members can edit |
| `created_by` / `created_on` | Creation audit trail |
| `modified_by` / `modified_on` | Modification audit trail |

**`Group`** — a named team or subsystem (this repo's seed data uses `BEMC`,
`BTOF`, `PFRICH`, `DAQ`, and `ADMIN` — the last is only a label; superuser
powers come from the `is_superuser` flag, never from group membership). A user may write to a row if they're its
`owner_user`, they're Django staff/superuser, or they're a member of
`owner_group` *and* `group_writeable` is `True` — see
`client/hdb_client/access.py` for the exact rule, shared by every write
path (web UI, client library, CLI, and MCP server alike).

---

## Django Admin

The admin interface at `/admin/` provides full CRUD access to every model:

- **Institution** pages include an inline table of all their locations.
- **Component** pages include inline tables for sources, properties,
  inventory instances, and log entries, plus a computed instance count.
- **ComponentInstance** pages include inline properties and logs, plus an
  Institution column in the list view for quick site identification.
- **TechnicalSystem** and **Source** have their own simple list/search pages.
  A `TechnicalSystem`'s `group` field is a plain dropdown of existing
  `Group`s (no free-text entry), but the "+" icon next to it opens a popup
  to create a new `Group` on the spot without leaving the page.
- **DesignTemplate** pages include an inline table of placeholders
  (`DesignTemplateElement`) and a computed placeholder count.
- **Design** pages include inline design elements, properties, and logs,
  plus a computed element count.
- **DesignElement** pages include inline installed
  instances (`DesignElementInstance`).
- **User** admin is customized to show institution and group columns, with
  an inline `UserProfile` (institution) editor.
- All list views support filtering and search.

---

## Web UI

A server-rendered web UI (separate from `/admin/`) lives at `/`, built from
`hdb/views_web.py` + `hdb/urls_web.py`. After logging in at `/`, it offers:

| Page | What it's for |
|------|----------------|
| Dashboard | At-a-glance counts across all domains |
| Components | Catalog browsing/search, add properties, create instances, transfer ownership |
| Inventory | Instance browsing/search, QR code page, delete (if not installed in a design), transfer ownership, update location/identifiers |
| Design Templates | Browse (placeholders are read-only — they come from YAML), create an empty template, and (superuser) delete unlocked, un-nested templates |
| Designs | Browse, "New from Template", assign/unassign installed instances, update location (moves the whole tree), delete |
| Systems | Technical systems with component/instance counts |
| Institutions | Institution list |
| Users | User list with institution/group info |
| Logs | Read-only browse/filter over every `LogEntry` |

Every write action goes through the same ownership rule described in
[Ownership](#ownership) above — group membership, `owner_user`, or
staff/superuser status — enforced server-side on every POST, not just by
hiding buttons in the template.

---

## Python Client, CLI, and MCP Server

`client/` holds three thin, interchangeable ways to talk to HDB
programmatically, all built on the same `hdb_client` query/write layer:

| Layer | File(s) | Use it when… |
|---|---|---|
| Python library | `client/hdb_client/` | Writing a script or Django-adjacent tool; direct ORM-speed access, in-process |
| CLI | `client/hdb.py` | Querying/updating from a terminal or shell script |
| MCP server | `client/mcp_server.py` | Letting an AI assistant or other MCP client query/update HDB over HTTP |

A minimal example (see [Quick Start](#quick-start) above for the full
bootstrap needed outside `manage.py shell`):

```python
from hdb_client import HDBClient
client = HDBClient()                    # or HDBClient(user=some_django_user) for writes

client.search_all("Crystal")
client.where_is(instance_pk)
client.designs.bom("BEMC tower")
client.designs.template_bom("BTOF Stave")   # see Domain 3 above for what this recurses through
```

`HDBClient` aggregates five sub-clients (`locations`, `systems`, `catalog`,
`inventory`, `designs`) plus the two cross-domain helpers shown above.

**For the complete method-by-method reference, the CLI command list
(including `load-template`/`bom-template`/`delete-template` for working
with Design Templates, and the superuser-only `nuke-database` reset), the YAML formats, and MCP server setup/auth/tools —
see [`client/README.md`](client/README.md).** That document is the
authoritative usage reference for all three layers; this section is
intentionally just an orientation, kept short so it can't drift out of sync
with the client code the way a duplicated method list would.

---

## Seed Data

`python manage.py seed_hdb` loads a realistic ePIC detector dataset
(verified against the current schema — counts below are exact, not
approximate):

| Object | Count | Examples |
|--------|-------|---------|
| Institutions | 3 | BNL, CUA, UIC |
| Locations | 8 | 3 buildings (Main Building at CUA and UIC, Bldg.510A at BNL) and 5 rooms: CUA Storage Room, UIC Test Lab, BNL Test Lab / Storage Room / Server Room |
| Groups | 5 | BEMC, BTOF, PFRICH, DAQ, ADMIN |
| Users | 6 | `admin`, `maxim` (superusers, group ADMIN); `crafts` (BEMC), `gnigmat` (BTOF), `arkhipkin` (DAQ), `ullrich` (BEMC+BTOF) |
| Technical Systems | 6 | BEMC-CRYSTAL, BEMC-PM, BTOF-Sensor, BTOF-Readout, DAQ-Servers, plus BTOF-Mechanical (created by the BTOF template files) |
| Components | 12 | PbWO4 Crystal, Hamamatsu S14160-3010PS, AC-LGAD Sensor, FCFDv2 Readout, DAQ server, plus 7 BTOF mechanical/assembly parts created by the BTOF template files (all owned by group BTOF / user `gnigmat`) |
| Instances | 17 | 3 crystals, 4 SiPMs, 2 AC-LGAD sensors, 5 FCFDv2 readout ASICs, 3 DAQ servers — all in rooms |
| Design Templates | 4 | BEMC tower; BTOF Stave, Half-Stave, Stavelet (group-owned, no individual owner) |
| Designs | 1 | BEMC tower (instantiated from its own template, owned by `crafts`) |
| Units | 7 | mm, kg, W, V, nA, ps, °C |
| Property definitions | 19 | Weight, Length, Width, Height (mm), Timing Constant, Dark Current, Gain, DAQ fields (OS, DB, Power Consumption, Dual Power, Manufacture Date), document slots (Datasheet, Photo, Drawing, Manual, Test Report), ... |
| Property groups | 4 | Mechanical, Documentation, Sensor, DAQ Server |
| Property values | 14 + 3 | Crystal/SiPM size and weight and photos, the DAQ server group (Dual Power fixed), plus 3 instance overrides (one crystal's weight, one server's power and date) |
| Sources | 0 | — |

Every account's initial password matches its username (e.g. `crafts`/`crafts`),
set only the first time each account is created. The command is
**idempotent** — safe to run repeatedly, never duplicates or clobbers
existing records (`get_or_create()` throughout).

The design templates come from the tracked YAML files under `data/`
(`bemc_tower_template.yaml` and `btof_split/*.yaml`), loaded through
`hdb_client` exactly as `client/hdb.py --user <name> load-template` would —
the BEMC one as `crafts`, the BTOF ones as `gnigmat`, which become their
`created_by`. See [Python Client, CLI, and MCP Server](#python-client-cli-and-mcp-server)
above and `client/README.md`.

---

## Schema Diagram

```
Institution ──► Location (self-FK: building → room → cabinet → shelf)
                    │
                    └──────────────────────────────────────┐
                                                             ▼
Group ──► TechnicalSystem ──► Component ──► ComponentInstance
                                   │                │
                                   ├─► ComponentSource ──► Source
                                   │
                                   ├─► ComponentProperty ──► PropertyDef ──► Unit
                                   │         └─► InstanceValue (FK: component_instance)
                                   ├─► LogEntry        (FK: component)
                                   └─► LogEntry        (FK: component_instance)

DesignTemplate ──► DesignTemplateElement ──┬─► Component                       (leaf)
      │                    │               └─► DesignTemplate (child_template)  (real nesting)
      │                    │
      │                    (exactly one of the two, never neither/both; never a cycle)
      │
      │   instantiate (recurses into child_template placeholders too)
      ▼
    Design ──► DesignElement ──┬─► Component                 (leaf)
      │             │          └─► Design (child_design)      (real nesting)
      │             │
      │             └─► DesignElementInstance ──► ComponentInstance
      │
      ├─► DesignProperty ──► PropertyDef
      └─► LogEntry        (FK: design)

UserProfile ──► User, Institution
```

---

## Design Decisions

**`OwnedModel` abstract base** — every writable domain model inherits a
consistent set of ownership (`owner_user`, `owner_group`, `group_writeable`)
and audit fields (`created_by/on`, `modified_by/on`), matching the CDB User
Guide's ownership model.

**`Institution` as a first-class model** — rather than a free-text field or
a special location type, `Institution` is its own model with country, city,
and URL. Every `Location` has a mandatory FK to an `Institution`, enabling
`location__institution__abbreviation=...`-style queries across the whole
inventory.

**Admin-curated property catalog** — operators choose from a global list of
typed, unit-aware definitions instead of defining properties themselves. This
keeps names and units consistent across the whole database and makes
"which components have a dark current" a query that works. See
[Cross-Domain: Properties and Logs](#cross-domain-properties-and-logs) for the
rules (units, fixed values, permissions).

**`DesignElement` / `DesignTemplateElement` dual-target pattern** — each
element sets either `component` (leaf) or `child_design`/`child_template`
(sub-assembly), never both. This enables unlimited BOM nesting depth for
both real `Design`s and, structurally identically, `DesignTemplate`s — see
[Domain 3](#domain-3--designs) for the full reasoning, the self-nesting
cycle prevention, and how `product_component` keeps every intermediate
assembly level independently serial-trackable without tying that to how
the placeholder is nested.

**Superuser-only template deletion** — editing an unlocked `DesignTemplate`
is open to any `owner_group` member (matching every other write in the
system), but *deleting* one is superuser-only. Removing a template removes
it for every group member at once, not just the deleter's own records — a
deliberately stricter bar than the usual ownership rule. Deletion is also
blocked while the template is nested inside another one (`child_template`
is `PROTECT`ed).

**QuerySet-returning client methods** — `hdb_client`'s domain clients return
lazy Django QuerySets wherever possible. Callers can chain additional
filters, annotations, or `values()` calls without re-querying the database.
Methods that return dicts or lists (for JSON-safe API/MCP output) are
explicitly documented as such in `client/README.md`.

---

## Note for testers/developers

To completely reset the **local SQLite development** database, either use the
built-in command (superuser password and typed confirmation required, makes a
timestamped backup of `db.sqlite3` first — see `client/README.md`):
```bash
python client/hdb.py nuke-database
python manage.py seed_hdb          # nobody can log in until you re-seed (or createsuperuser)
```
or the manual route. Do **not** delete `hdb/migrations/` -- the migrations are
tracked in git and are what production (Postgres) is upgraded with;
regenerating them locally produces a history that no longer matches the
deployed one.
```bash
# from your project root (where manage.py lives)
rm -f db.sqlite3
python manage.py migrate
python manage.py seed_hdb
```

`seed_hdb` creates accounts whose password equals the username, so it
refuses to run against anything but SQLite unless you pass
`--i-know-this-is-not-production`.

---

## Shell environment for deployment

The real file is `/etc/hdb/env` on the host (root-readable only, never
committed); `deploy/env.example` documents the keys with placeholders.

```bash
DJANGO_DB_TYPE=postgres      # REQUIRED on the host: unset silently means sqlite!
DJANGO_SECRET_KEY=some-long-random-string
DJANGO_DEBUG=0
DJANGO_ALLOWED_HOSTS=epic-hwdb.sdcc.bnl.gov,localhost,127.0.0.1
DJANGO_DB_NAME=hwdb
DJANGO_DB_USER=hwdb_user
DJANGO_DB_PASSWORD=XYZ
DJANGO_DB_HOST=127.0.0.1
DJANGO_DB_PORT=5432
```

## Setting the Django and other environment on the deployment machine

```bash
cd ~/projects/epic-hdb
source ~/.virtualenvs/hdb/bin/activate
set -a; source /etc/hdb/env; set +a
```

## Updating the running code on the deployment machine

Full procedure and gotchas are in `CLAUDE.md` ("Deployment"). In short, with the
environment above sourced in that same shell:

```bash
pg_dump ...                        # back up the database before any migration
git pull
pip3 install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
sudo systemctl restart hdb-gunicorn
```
