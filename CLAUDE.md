# Logbook: notes for Claude

## Always

- **Update the documentation with every change.** README.md (English, the reference), the Portuguese user
  manual `docs/manual/manual-pt.tex` (rebuild `manual-pt.pdf` with `latexmk -pdf` in `docs/manual`; both are
  tracked) and, where the feature is a headline one, `docs/slides/slides-pt.tex`. Schema or `sample.json`
  changes also go in the README's data model / `sample.json` table (bump `FORMAT` in `backend/sample_backup.py`).
- Every user-visible string is translated: English in the code/templates, Portuguese in `backend/translations/`.
  In templates, don't put `"` inside a `_("...")` string.
- Schema changes are Alembic migrations in `backend/migrations/versions` (next number: `0049`).
- Add tests in `tests/` for new behaviour. They run on a throwaway SQLite DB; never touch the real DB or `uploads/`.
  This machine isn't the DB host: say what needs running there (e.g. migrations).
- Each new feature gets its own branch, always branched from `main`; commit on that branch. Only commit when asked.
- `todo` is a personal, git-ignored file: edit it, don't commit it.

## Running things

No system Python packages: make a venv (e.g. in the scratchpad), `pip install -r requirements.txt -r requirements-dev.txt`,
then `python -m pytest -q`. The app runs in Docker (see README); migrations run on startup.

## What it is

A lab logbook (FastAPI + async SQLAlchemy + Jinja2/Tailwind/HTMX, Postgres) for thin-film samples, in Portuguese
and English. Pages are server-rendered from `frontend/templates`; routes in `backend/routers`.

## Features so far

- **Samples** (`models.Sample`): generated ID `<initials>-<year>-<n>` (`sample_ids.py`; admins can recode, old IDs
  stay reserved, `recode.py`), types thin film / bulk / commercial / collaboration, tags, substrate library,
  collaboration projects, reference samples.
- **Timeline**: process steps and analyses share one ordered list (`timeline.py`, `position`, optional date).
  Entries have typed parameters (`params.py`, schemas in `seed_data.py`, admin-editable), shared dropdown lists
  (`choices.py`), performer, location, photos/files. One entry can be added to several samples (a "run"); the picker shows pieces as sample › piece › sub-piece label (`lineage.full_labels`).
  The entry form's "Save" next to Notes (Ctrl+S; hidden `stay` field) saves and returns to the edit form
  (`?saved=1`) for note-taking; a pasted screenshot is added to the Photos input. Shared `_save_stay.html`, also
  on procedures and study notes, where a pasted screenshot also goes in the Markdown as `pasted:<name>` (`utils.link_pasted`).
  An analysis can be duplicated onto other samples (`/analyses/{id}/duplicate`, `copy_of` in `entry_forms.py`):
  a new entry (a new run) prefilled from it, without its date, notes, files or device.
- **Cut into pieces** (`lineage.py`, `samples.py`): a `Cut` step creates piece samples (`-A`, `-B`, `-REF`) that
  inherit the parent's timeline up to the cut; entries are never copied.
- **Devices** (`routers/devices.py`, `models.Device`): "Process done: make devices" adds a `Devices made` step and
  devices D1, D2… (numbered on from the highest). Later steps apply to all devices; an analysis can name a device.
  `Cut`, `Devices made` and `Add membranes` are special step types (`lineage.SPECIAL_STEP_TYPES`) with their own forms.
- **Boxes in the substrate library** ("bulk sets" in the code: `routers/bulk_sets.py`, rules in `bulk_sets.py`,
  `models.BulkSet`; listed under their kind on Catalogue → Substrates, `substrates/_boxes.html`, `/bulk-sets/` redirects there,
  no tab of their own): `BulkSet.substrate_id` is the library kind the box holds (one general kind per material: "Gallium oxide",
  "Sapphire", "Fused silica" (amorphous SiO2), "Quartz" (crystalline): `MERGES` in migration `0047`, old entries' specs written into their samples' descriptions;
  doping/orientation/size on the box). A box of pieces with a typed code, substrate-like specs, `initial_count`, `missing_count` (not in the box nor the
  logbook; in box = initial − out − missing), `count_known` (false: no sheet, shown "of ?"), where the box is: `place_id` (a `StoragePlace`, as manifestos) + `storage_note` (column `storage`, where in it); `BulkSet.storage` is the label, owning team (WBS). Pieces in the box are a
  count; "Take out" makes bulk samples `<code>-<n>` (`Sample.bulk_set_id`/`bulk_piece_no`, lowest free numbers), or with
  `as=film` thin-film samples with the owner's usual ID (still piece n; needs the box's kind), all on the box's substrate, for a
  person or the team; "Put back in the box" deletes an unused piece (frees its number) or keeps a used one
  (`in_box`, team-owned). Take/put back: the set's team and admins (`bulk_sets.can_use`). A bulk sample already
  in the logbook can be linked as a piece (`bulk_sets.link`/`unlink`, `linked`: keeps its ID, comes off `missing_count`,
  never deleted on put back). "A piece you can't place?" (`/bulk-sets/find`, `bulk_sets.suggest`/`found`): matching sets
  from dopant/orientation/thickness/faded label; else a team (WBS) bulk sample tagged `UNKNOWN_SET_TAG` (no substrate needed). Files `bulk_set`;
  `uploads/bulk-sets/<code>/bulk_set.json`. In Import (`bulk_set`), the API (`routers/api_bulk_sets.py`), `sample.json`.
- **Membranes** (`membranes.py`, `routers/membranes.py`, `samples/membranes.html`, `models.MembraneSource`): the
  `Add membranes` step on the receiving sample names the bulk pieces (and counts) its membranes came from; draws a
  membrane layer (`layers.stack(..., membranes)`), the source shows a Membranes row. Import `membranes_from`.
- **Access**: visibility personal/team/public, shares (view/edit), teams with coordinators who have owner rights
  over members' samples (`auth.py`, `routers/team*.py`), proposed entries awaiting owner approval, access requests,
  hand-over of a sample to another owner with confirmation (`approvals.py`; listed on Approvals for both sides,
  counted in its badge: `user.approval_badge` includes `pending_badge`).
- **Access areas** (`backend/access.py`, `User.access`, `models.ACCESS_AREAS`): lab / calendar / opportunities per account
  (admins all; default all). `require_login` gates by path: open pages (`access.ALWAYS`), `/calendar`, `/opportunities`,
  everything else = lab (403 `errors/no_access.html`). Sidebar by area; initials only needed with lab; login lands on
  `access.home`. Set on Users & teams / My team (`access.can_set`: admins, coordinators for members), `_access.html` macros.
  `AreaRequest` from the profile (`/profile/access-request`), decided on Approvals (`/approvals/access/{id}`) by admins and
  the person's coordinators, e-mailed. API topics follow areas (`api_keys.TOPIC_AREAS`, checked in `allows`).
- **Profile** (`auth/profile.html`, `routers/auth.py` `_profile`): details with editable e-mail, access + requests, team
  card, account & settings (password, API key count, weekly digest via `/opportunities/digest` with `back=/profile`).
- **Activity log** of management actions for admins/coordinators (`activity.py`).
- **Add files** tab (`routers/attach.py`): find entries across samples (type, dates, done by me) and attach the
  same photos/files to all ticked ones; stored once and shared (`copy_attachment`).
- **Manage files** (`routers/sample_files.py`, `samples/files.html`): `/samples/{id}/files` lists a sample's own files by
  entry, opened from each step/analysis card with `?only=analysis:12` (that entry's files only); repeated uploads
  (same hash, or same name and size) are flagged, with "Tick the extra copies"; tick to delete or move to another of its entries, or rename (`utils.relocate_file` moves the file on disk
  unless shared). Photo vs file is `images.is_photo` / `PHOTO_TYPES` (Jinja test `is photo`), not any `image/*`
  (Windows sends XRD `.raw` as camera raw).
- **Planned entries** (`planned` on steps and analyses): "Plan a step" on the sample page; shown dashed on the
  timeline, left out of search, exports, rates and inheritance (`lineage.own_items(planned=False)` by default) until
  "Mark as done". The Deposition form works the duration out from Target thickness ÷ Rate used for the time, with
  "Use the last known rate" (`deposition_rate.last_rate`, `/samples/{id}/steps/last-rate`).
- **Layers** (`layers.py`, `_layers.html`): a thin-film sample's page draws its film stack (one layer per
  Deposition, thickness from measurements / typed / rate × duration / target, CMP takes off the top) with the
  process steps each layer went through since. The rate-over-time plot is on the search page only.
  A Deposition can go on a given layer or the substrate (`on_step_id`, `on_substrate`) and cover only part of it
  (`partial`, e.g. contacts): partial layers sit side by side, each film follows the surface it lands on.
- **Printable record** (`/samples/{id}/print`, `samples/print.html`): the sample page's data (`samples._page`)
  laid out for A4, printed or saved as PDF by the browser; photo previews, file names only.
- **Manifesto**, the "sleeve sheet" in the code (`routers/sleeve.py`, `samples/sleeve.html`, `_sleeve_button.html`): tick samples on the list or
  search page → `/samples/sleeve?ids=…`, one A4 page, a block each (summary, film stack, short timeline), built from `samples._page`.
- **Manifestos** (`backend/manifestos.py`, `routers/manifestos.py`, Catalogue tab, `models.Manifesto`/`ManifestoSample`):
  the manifesto is saved when printed ("Save and print" on the sheet, `/manifestos/save`) with its place (`StoragePlace`,
  a list with one level of boxes/drawers, two dropdowns `manifestos/_place.html`; `Manifesto.storage` is its label);
  a sample is in one manifesto at most (`elsewhere` warns, `move` to confirm), the one it leaves gets `outdated` (a new title only `changed`: `Manifesto.status`) (also on
  sample delete). The list filters by place (`?place=`, with its boxes: `manifestos.within`; API `place`). Sample page/printout "Kept in" row: missing/destroyed, manifesto storage, loose place
  (`Sample.place_id`, `POST /samples/{id}/place`, `manifestos.keep_loose`), bulk box, or not known.
  Box sheet of a place (`/manifestos/places/{id}`, `manifestos.contents`, `manifestos/place_sheet.html`): bulk sets' boxes,
  manifestos and loose samples kept there, a printed page per box. Sheet controls are a side panel (`.layout` in `sleeve.html`).
  `sample.json` `manifesto`, `place` (FORMAT 15). API `/api/v1/manifestos` (catalogue). Migration 0042 revises 0041 (bulk-missing).
- **Studies** (`routers/studies.py`, permissions and note order in `studies.py`, `models.Study*`): several samples
  (only ones the user can see; listed per viewer), references (DOI looked up at doi.org by `doi.py`, stubbed in
  tests; anyone who sees the study may add one), dated ordered notes that can point at a sample/step/analysis, with
  files (`Attachment.entity_type` `study_note`, `uploads/studies/<id>-<title>/`); the study's own files (`study`, co-owners add). Co-owners all have full rights;
  visibility personal/team/public over the co-owners' teams. The sample page has a Studies row; `sample.json` lists them.
  Printable (`/studies/{id}/print`, `studies/print.html`, data from `studies._page`); `study.json` in the study's
  folder (`utils.study_folder`, written by `sample_backup._write_studies`).
- **Procedures** (`routers/procedures.py`, `procedures.py`, `models.Procedure`): how someone does a technique
  (`text` in Markdown, rendered by `markdown.py` with the `|markdown` filter, raw HTML off; files as
  `Attachment.entity_type` `procedure`), for a step or analysis type
  or general; co-owners and visibility as studies (shared helpers `auth.is_co_owner` / `auth.can_view_shared`).
  Steps and analyses have `procedure_id` ("Procedure followed" on the entry form, filtered by type in JS);
  printable page; `procedure.json` in `uploads/procedures/<id>-<title>/`; `sample.json` entries name it.
- **Import** (`sample_import.py`, `routers/sample_import.py`, `samples/import.html`): samples from JSON / a zip with
  their files; checked as a dry run (rolled back) and previewed, then imported from `uploads/.imports/<token>/`.
  Codes per prefix/year in date order; owner (hand-over), team, or the uploader; cuts with pieces; Deposition
  `ref`/`on`. Messages are English templates put through `tr` (translated in `translations/sample_import.py`).
  The page offers a generated `AGENTS-IMPORT.md` (`/samples/import/AGENTS-IMPORT.md`; the old `AGENTS.md`/`CLAUDE.md` URLs redirect) for an AI
  assistant preparing the files (`import_guide.py` + `import_guide.md`, with this logbook's types/parameter
  keys/substrates; no people): update it with the format.
- **Updating samples already here** (`sample_update.py`, an `Updater` plugged into `Importer.run`; routes in
  `routers/sample_import.py`; `samples/_update_diff.html`): on Import, file samples matching one here (`code`, else
  label, among those the user can edit) are compared instead of created; the sample page's "Update from a file"
  (`samples/update.html`) does it for one. Differences listed with tick boxes (removals unticked); only the ticked
  are made; change ids are stable between check and apply. The "update" box starts unticked; a sample matched only by label can be
  marked "not the same sample" (re-check with `new`, file-order keys `f0`, `f1`…). Runs link across the whole file.
- **Team-owned samples** (`Sample.owner_team_id`, `auth.in_owner_team`): no owner, a team instead; its members have
  owner rights; code prefix is the team's name. Ownerless samples without a team stay open to all.
- **Missing / destroyed** (`Sample.condition` `missing`/`destroyed`, `condition_on`, `condition_note`; `POST /samples/{id}/condition`,
  anyone who can edit): a badge and notice on the page, list, printout and manifesto; the record stays. In `sample.json`,
  CSV, Import and Update; logged as `sample_condition`.
- **Calendar** (`routers/calendar.py`, rules in `bookings.py`, `models.Equipment`/`Booking`/`BookingSample`): book
  equipment from–to (lab time, naive Europe/Lisbon), or "All day" = `DAY_START`–`DAY_END` (08–20, `models.py`) of one day; no overlap on the same equipment (`bookings.clash`); booker,
  equipment's responsible or admin may change/cancel (others → e-mail + activity log); admins can book for, or
  give a booking to, someone else ("Booked for"). `Equipment.weekends` off (the Agilent): no booking touching Sat/Sun. Week grid server-rendered
  (`week_grid` lanes). Equipment kept by admins at `/admin/equipment` (`routers/equipment.py`, retire if booked).
  No `.ics` feeds (removed: nothing is reachable without a login).
  Sample page "Bookings" row; not in `sample.json`.
- **Opportunities** (`routers/opportunities.py`, `opportunities.py`, `models.Opportunity*`): schools, fellowships, calls,
  transnational access for the lab. Sources (feed / iCal / Indico / EU Funding & Tenders search / watched page, `opportunities_fetch.py`) checked twice
  a day, newsletters read over IMAP from the `Opportunities` label (`inbox.py`), or added by people; all `pending` until a
  reviewer publishes (`User.reviews_opportunities`, any user; none chosen = admins; `User.can_review_opportunities`).
  `inbox.py` also forwards any other unread inbox mail (not tests) to the admins with `forwards_mail` (none = all);
  both chosen at `/admin/opportunities/people` (the "Reviewers and mail" tab).
  Source kind `euraxess` (`parse_euraxess`): every page of a EURAXESS search (funding offers, migration `0043`).
  Duplicates: the form's side panel (`/opportunities/similar`, `opportunities.similar`), same link refused on save
  (`same_link_key`, `duplicate_ok` to override), sources skip links already here. Weekly opt-in digest
  on Mondays. Who it's for and fields (`OPPORTUNITY_AUDIENCES` / `OPPORTUNITY_FIELDS` in `models.py`, several of
  each, comma-separated keys in `audience` / `fields`) are filters next to kind; tags stay free. Each reader picks fields/audience for the digest
  (`User.digest_fields` / `digest_audience`, none = all; `opportunities.wanted`). The hourly `opportunities.loop` starts in `main.lifespan`; `OPPORTUNITIES_FETCH=false` in tests, which stub
  `opportunities_fetch._get` and `inbox.connect`.
  Each person's marks (`OpportunityMark`: read, starred) and recommendations (`OpportunityRecommendation`, to people or
  a team, e-mailed, pinned until "Got it"): list views `show=new|starred|all` (New = open + unread, the default), "Mark
  these N as read" posts the ids shown; sidebar `opportunity_unread` (`opportunities.badge_count`); the digest's
  "Featured for you" (recommended once, starred closing soon, never alone). Also in the API.
- **API** (`routers/api.py`, gate in `api_keys.py`, `models.ApiKey`): JSON at `/api/v1`. Keys are personal, for
  anyone: made at `/profile/api-keys` (`routers/api_keys.py`, `profile/api_keys.html`), only the owner sees them;
  admins' `/admin/api-keys` shows who has keys and how many (no names) and "Revoke all". A key's rights = its
  scopes ∩ its owner's rights: `ApiKey.scopes` per topic (`api_keys.TOPICS`: samples, approvals, studies,
  procedures, calendar, catalogue, opportunities, suggestions, profile, team (coordinators only), admin (admins only)) read/write, plus `can_delete`.
  `require_api_key` on every router (`Authorization: Bearer lbk_…`, only the SHA-256 stored, 401
  unknown/revoked/expired; the session never counts); each route declares exactly one `scope(topic, level,
  delete=)` (tested), then checks the person's rights as its page does (`load_sample`, `load_study`,
  `load_procedure`, `can_edit_entry`, `can_decide`, `bookings.can_change`, `files.writable_attachment`…; a new route
  must too). File routes use `scope(None)` and check the file's topic. `/profile/api-keys/AGENTS-API.md`
  (`api_guide.py`, also `GET /api/v1/guide` with a key) lists every route by topic with its fields, read off the routers (fixed choices in `VALUES`; a route
  that reads `request.form()` itself needs its fields in `FORM_FIELDS`; every API route needs a docstring). Samples (search via `search._search`, record = `sample_backup.documents`), manifesto link,
  import check/run (token `api<user id>x…`, `sample_import.finish_import`), approvals (`approvals.approve_entry` etc.,
  shared with the page), opportunities (add, review), their sources (list, `active` on/off), users/teams, a sample's
  owner (`_hand_over`, pieces, `recode.change`), ID, visibility, shares, the activity log, studies (`study_documents`,
  the page's note routes reused), dropdown lists. The rest of what the pages do, one module per topic, each
  calling the pages' own code (shared functions pulled out of the web routers): `api_entries.py` (steps/analyses via
  `entry_forms.save_entry`, done, duplicate, delete, reorder), `api_samples.py` (create/edit/cut, devices, hand-overs),
  `api_files.py` (files, study references/files, note order), `api_catalogue.py` (substrates, partners, equipment,
  bookings, procedures, suggestions), `api_people.py` (users, teams, types, opportunity sources/people, CSV exports),
  `api_mine.py` (own profile, a coordinator's team; never the owner's own e-mail or password: a key must not become a login).
  Activity log detail gets "API key “name”" (`api_keys.via_api`); deletes/renames/permission changes are logged even
  where the page doesn't log them.
- **Deleting several samples** (`samples.delete_selected`): the confirm page asks to type the number of samples
  that go (`confirm`, checked against `_deletion_plan` again on POST).
- **Samples page = list + search** (`samples.list_samples`, `samples/list.html` with `_tree.html` / `_results.html`):
  opens on "My samples" (`show=mine`, `auth.is_mine`: owned by the user only; not admin/coordinator rights), then
  "Shared with me" (`show=shared`, `auth.is_shared_with`: also team-owned, shared to view/edit, performed an entry
  (`auth.samples_worked_on`), team's with team visibility; not public-only), "All samples" (`show=all`); `auth.in_list`. Nothing searched → the tree; any filter (`search.has_filters`) → results from
  `search.search_context` (`routers/search.py`, `export.py` for CSV, which takes `show` too). No Search tab: `/search` redirects
  to `/samples/?…&show=all`. Search filters by study too; ticked samples survive a new search and switching list (`sel`,
  "Also selected" box above the results). Suggestions inbox, e-mail notifications.
- **Serving** (README "On a server, over HTTPS"): without a login only `/login`, `/forgot-password`, `/magic`, `/static`;
  FastAPI's `/docs`/`/redoc`/`/openapi.json` off; session cookie `https_only` when `BASE_URL` is `https://`; absolute
  links from `BASE_URL` (`utils.public_url`), never `request.url_for`; Postgres published on `127.0.0.1` only.
- **Sidebar** (`base.html`): grouped by topic, Samples / Lab / Manage (admins, coordinators), then Approvals and Suggestions at the bottom; "Catalogue" is one
  item for the reference lists (Substrates with their boxes, Manifestos, Partners), a tab each (`_catalogue_tabs.html` + `CATALOGUE_PATHS`); New Sample,
  Import and Add files are buttons on the Samples page, not tabs (`tests/test_sidebar.py`).
  Below `md` (768 px) it's a drawer (`body.sidebar-open`) opened from a top bar's menu button (`#sidebar-open`); `main` is `md:ml-56`.
  Phone rules for every page are in `base.html`'s media queries (flex rows wrap, 3+/fixed-width grids → 2 columns, `main table`
  wrapped in `.table-scroll` by a script, also after HTMX swaps): check new pages at 390 px rather than adding per-page fixes.
- **Tabs** (`_tabs.html` macro `tabs(items, heading, extra)`): pages that are one of several share a tab strip.
  Configurations (`admin/_tabs.html`): Users & teams `/admin/`, Step & analysis types `/admin/types` (type edits
  redirect there, `admin.TYPES`), Dropdown lists, Equipment, API keys; the full CSV export at its end.
- **Dropdown lists** (`/admin/lists`, `routers/lists.py`, `list_values.py`; API `/api/v1/lists`): rename a value
  everywhere (entry params incl. modes keys and variant fields, type defaults, Where on entries/types/equipment, film
  material), or into another value of the list = merge; remove unused. Logged `list_value_renamed`/`_removed`.
  Opportunities (`opportunities/_tabs.html`, reviewers only): Published, Review (badge), Sources, Reviewers and mail.
  Suggestions (`suggestions/_tabs.html`, admins): the sidebar item opens the Inbox `/admin/suggestions`; Your suggestions.
- **Documentation** (`/documentation`, `routers/documentation.py`, `documentation.html`; the **?** button by the language and dark mode
  ones; any account): a quick start and short topic pages with links (`QUICK_START`, `TOPICS`) and a search (`search`, `?q=`), each `needs` an area, `coordinator` or
  `admin` (hidden and 403 for the rest). Kept short on purpose; the full manual is linked on GitHub. Update a topic when its feature changes.
- **Home-screen app** (README "On a phone"): `frontend/static/manifest.webmanifest` + `static/icons/` (the sidebar's film-stack
  mark, PNGs from `rsvg-convert`), linked in `base.html`'s head; no service worker. Phones reach the lab PC over the institution's VPN.
- **Backup**: each sample's `sample.json` is rewritten next to its files in `uploads/` (`sample_backup.py`).
