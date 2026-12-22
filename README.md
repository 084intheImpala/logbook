# Thin Film Logbook

A web-based sample logbook for tracking thin film deposition and processing.

## Stack

- **Backend**: FastAPI + SQLAlchemy (async) + PostgreSQL
- **Frontend**: Jinja2 templates + Tailwind CSS + HTMX
- **Files**: Stored locally in `uploads/`, metadata in the DB

---

## Quick start (Docker — recommended)

```bash
# 1. Clone / copy this folder onto the host machine
# 2. Create .env and fill in SECRET_KEY, BASE_URL and SMTP_PASSWORD
cp .env.example .env
# 3. Start everything
docker compose up -d
# 4. Create the first admin user
docker compose exec app python -m backend.create_admin

# The app is now at http://localhost:8000
# On the LAN: http://<host-ip>:8000
```

That's it. Tables and seed data are created automatically on first run.

`backend/` and `frontend/` are mounted into the container and uvicorn runs
with `--reload`, so a `git pull` takes effect by itself: pages straight away,
Python code once uvicorn notices the change. Through a bind mount from a
Windows drive (WSL) it can't be told about changes, so `WATCHFILES_FORCE_POLLING`
makes it look every so often. If new code still doesn't seem to run (e.g. a new
page answers "Input should be a valid integer"), `docker compose restart app`.
Rebuild (`docker compose up -d --build`) only when `requirements.txt` changes.

> **Note:** `docker-compose.yml` is set up for **Docker running inside WSL2 with
> mirrored networking** (see below). On any other setup, make the changes in
> [Running on other environments](#running-on-other-environments) first.

---

## Docker networking

### WSL2 (default configuration)

The `app` service uses `network_mode: host`, and its `DATABASE_URL` points at
`localhost:5432`. With WSL2 mirrored networking, Docker's normal port
publishing (`ports: "8000:8000"`) can't be reached from Windows, so uvicorn
binds directly on the WSL host network instead.

You also need these settings in `C:\Users\<you>\.wslconfig`:

```ini
[wsl2]
networkingMode=mirrored

[experimental]
hostAddressLoopback=true
```

`hostAddressLoopback` lets the Windows machine itself open the app through its
own LAN IP (e.g. `http://10.10.13.172:8000`), not just `localhost`. After
editing the file, run `wsl --shutdown` in PowerShell and start the containers
again.

### Running on other environments

On plain Linux, Docker Desktop (Windows/macOS) or WSL2 with the default NAT
networking, use regular port publishing. In `docker-compose.yml`, change the
`app` service:

```diff
     environment:
-      # Host networking: reach Postgres through its published port on localhost
-      DATABASE_URL: postgresql+asyncpg://logbook:logbook@localhost:5432/logbook
+      DATABASE_URL: postgresql+asyncpg://logbook:logbook@db:5432/logbook
     ...
-    # Docker's port publishing isn't reachable from Windows under WSL mirrored
-    # networking, so bind uvicorn directly on the WSL host network instead.
-    network_mode: host
+    ports:
+      - "8000:8000"
```

- `DATABASE_URL` must use `db` (the Postgres service name), because the app
  is no longer on the host network.
- The `ports:` line in the `db` service (`127.0.0.1:5432:5432`) is then
  optional. It's only needed if you want to reach Postgres from outside Docker
  (e.g. for `pg_dump` from the host). Keep the `127.0.0.1:`: without it Docker
  publishes Postgres to the whole network.
- Set `BASE_URL` in `.env` to the address users will open, so emailed login
  links point to the right place.

### On a server, over HTTPS

Put the logbook behind a reverse proxy (nginx, Apache, Caddy, or the
institution's) that handles HTTPS and passes requests to uvicorn on port 8000;
port 8000 itself shouldn't be reachable from outside. Then:

- Set `BASE_URL=https://…` in `.env`. With an `https://` address the login
  cookie is marked *Secure* (sent only over HTTPS); with `http://` (the lab PC)
  it isn't, or every page would lose the login. Printouts and e-mails give
  addresses from `BASE_URL`, not from the request, which reaches the app over
  plain http.
- If the proxy isn't on the same machine, tell uvicorn to trust its
  `X-Forwarded-*` headers: `FORWARDED_ALLOW_IPS=<proxy address>` in the `app`
  service's `environment`.
- Drop `--reload` from the `app` command.

What's reachable without logging in: the login page, *Forgot password* and the
e-mailed login links (`/magic`), and the static files (CSS, JavaScript, icons).
Every other page sends you to the login page, and `/api/v1` needs an API key.
FastAPI's automatic `/docs`, `/redoc` and `/openapi.json`, which would list every
route, are turned off (`backend/main.py`); the API is described under
[The API](#the-api) instead. Postgres is published on `127.0.0.1` only.

### On a phone: VPN and a home-screen icon

While the logbook runs on the lab PC it is only reachable from the lab
network. From a phone (or a laptop at home), connect first with the
institution's own VPN client and your own Técnico/CTN login, then open the
logbook's address. There is no app to install and no shared VPN account:
whoever is on the VPN with their own login can reach the page, and the
logbook's own login does the rest. Collaborators without a VPN account need
the logbook on a server reachable from the internet (above).

The logbook can be added to the home screen like an app:

- **Android (Chrome)**: menu ⋮ → *Add to home screen*.
- **iPhone/iPad (Safari)**: Share → *Add to Home Screen*.

It gets the name *Logbook* and the logbook's icon. On iOS it opens full
screen, without the browser's bars. Chrome on Android opens it full screen
only over HTTPS: on the lab PC's plain `http://` address the icon is a
shortcut that opens a browser tab. Once the logbook is served over HTTPS it
installs as an app, with no change to the logbook.

How (`frontend/static/manifest.webmanifest`, linked from `base.html`'s head
with the icons in `frontend/static/icons/`): the manifest gives the name,
`start_url` `/`, `display: standalone` and the icons (an SVG, 192 and 512 px
PNGs, a maskable 512 px one and Apple's 180 px `apple-touch-icon`, all the
sidebar's film-stack mark, the PNGs rendered from it with `rsvg-convert`).
They are static files, so they load without a login, as browsers fetch the
manifest without the session cookie. There is no service worker: nothing
works offline, since the data lives on the server.

---

## Windows 10 (WSL2 in NAT mode)

Windows 10 has no mirrored networking, so other PCs can't reach the app
directly. `scripts/start-logbook.ps1` fixes that: it starts WSL, Docker and the
containers, keeps WSL alive, and forwards port 8000 to WSL's current IP
(which changes at every restart). To run it automatically at every login, open
an **administrator** PowerShell in the project folder, once:

```powershell
powershell -ExecutionPolicy Bypass -File .\scripts\install-autostart.ps1
```

This registers the "Logbook autostart" task, adds the firewall rule for TCP
8000 and starts the logbook. Progress is logged to `scripts/start-logbook.log`.
The task runs when the user logs in, so after a reboot someone must log in
(or the PC must be set to sign in automatically).

---

## Quick start (without Docker)

```bash
# Prerequisites: Python 3.12+, PostgreSQL running locally

# 1. Install dependencies
pip install -r requirements.txt

# 2. Create the database
createdb logbook
psql logbook -c "CREATE USER logbook WITH PASSWORD 'logbook';"
psql logbook -c "GRANT ALL PRIVILEGES ON DATABASE logbook TO logbook;"

# 3. Copy env and edit if needed
cp .env.example .env

# 4. Run
uvicorn backend.main:app --host 0.0.0.0 --port 8000 --reload
```

---

## Data model

```
Substrate         (shared library of kinds: material, orientation, thickness, polishing, spec files)
 └── BulkSet      (a box of pieces of that kind: code, material, orientation, thickness, polishing, size, supplier, batch,
                   how many pieces it came with, the team whose box it is, spec files)
Project           (collaboration or commercial supplier: name, institution or company, code used in its samples' IDs, contact)
Sample            (generated ID, type, optional label and tags; belongs to a researcher, or to a team;
                   can be marked missing or destroyed; a piece out of a box names its BulkSet, number, and in_box;
                   a loose one (on no manifesto) can name the StoragePlace it is kept in)
 ├── ProcessStep  (can repeat types, e.g. two annealings; planned or done)
 │    ├── MembraneSource (Add membranes: the bulk piece the membranes came from, how many)
 │    └── Attachment (uploaded files)
 ├── Device       (D1, D2, …; made by a "Devices made" step)
 └── Analysis     (XRD, RBS, SEM, …; optionally on one Device; planned or done)
      └── Attachment (data files, images)
Study             (several samples; co-owners; personal / team / public)
 ├── StudySample     (a sample in it; a sample can be in several studies)
 ├── StudyReference  (a paper by DOI, or a link, with a note)
 └── StudyNote       (dated, ordered note; may point at a sample, step or analysis)
      └── Attachment (photos, files)
StoragePlace      (where samples are kept, from a list: a room or desk, or a box / drawer in one)
Manifesto         (a printed sheet filed with samples kept together: title, its StoragePlace, when printed,
 │                 outdated once samples left it)
 └── ManifestoSample (a sample filed with it, in order; a sample is in one manifesto at most)
Procedure         (how someone does a technique, written in Markdown, with files; co-owners;
                   for a step / analysis type or general; steps and analyses can say they followed one)
Equipment         (what people book on the Calendar: name, where, colour, who's responsible; can be retired)
 └── Booking      (from–to on one piece of equipment, by one person, what for; never overlapping)
      └── BookingSample (a sample the booking is for)
OpportunitySource (where the logbook looks for opportunities: a feed, iCal, Indico category or watched page)
 └── Opportunity  (a school, fellowship, call or access programme: deadline, dates, place, funding;
                   who it's for and its fields (fixed lists, several of each), free tags;
                   pending / published / dismissed; also from newsletters or added by people)
 ├── OpportunityMark (one person's marks on it: read (off their New list), starred)
 └── OpportunityRecommendation (someone pointing it out to one person, perhaps through a team, with a note;
                   pinned on their list until "Got it", featured once in their weekly e-mail)
ApiKey            (someone's key for the JSON API: name, start of the key, its SHA-256, scopes (topic → read/write),
                   can_delete, last used, expiry, revoked)
User              (username, name, initials, e-mail, admin; access: the areas they may use, lab / calendar /
 │                 opportunities, all by default)
 └── AreaRequest  (asking for more areas: which, a message; pending / approved / denied / withdrawn,
                   who decided, when, their note)
```

### Sample IDs

Every sample gets an ID when it's created: the researcher's initials, the
year, and that researcher's counter for the year, e.g. `ASS-2026-001`. Pieces
cut from it add `-A`, `-B`, … (pieces of pieces `-1`, `-2`, …), and a
reference piece adds `-REF`. IDs don't change when the sample changes
owner or the researcher's initials change later. Only an admin can change one,
for a sample created under the wrong type (see below). The optional
**Label** is for your own description and doesn't need to be unique.

**Changing an ID (admins).** There is no ID field on the Edit page. When an
edit changes the type or project (see below), the sample page offers an admin
the next free number under the owner's initials or the project's code. Its pieces are renamed with it (`ASS-2026-005-A`
becomes `UMIN-2026-001-A`), the folders in `uploads/` are renamed and the
stored file names updated, and the owner gets an email listing the old and new
IDs. The old ID is kept on the sample (shown as *Previously*, searchable, and
in the exports) and is never given to another sample, so an old ID can't end up
meaning two things. A piece's ID can't be changed on its own; change the
sample it was cut from. Samples are not renumbered in the emails, links or
notes people kept: the owner's email is how they find out.

Project samples use their project's code instead of initials, with
the project's own counter, e.g. `UMIN1-2026-001`, whoever receives them.

If an edit moves a sample between thin film or bulk and project (or to another
project), its ID no longer starts with what it should, so the sample page asks
what to do. An admin is offered the new ID (the next free number under the
owner's initials or the project's code) and can update it or keep the old one.
Anyone else can keep the ID, or **Ask an admin to fix it**, which sends the
admins a suggestion (Suggestions inbox) naming the sample. Nothing changes
until an admin recodes it. Pieces are skipped: change the ID of the sample
they were cut from.

Everyone sets their display name and initials (2–4 letters, unique) on first
login; they're asked again until they do. Once someone has samples, only an
admin can change their initials (Configurations → Users & teams).

### Sample types

Each type is explained beside its button on the new-sample form.

- **Thin film:** a sample we deposited ourselves. A substrate from the library,
  dimensions, and optionally the film material (a sample is just its substrate
  until it's deposited). The film is picked from a shared dropdown list, like
  the ones on the step forms ("+ Add new…" adds one), so every sample spells it
  the same way and filtering by film finds them all. A value typed in a
  different case or with extra spaces is saved with the list's spelling.
  Migration `0013` started the list from the films already on samples, merging
  spellings that only differed in case or spaces into the most used one.
- **Bulk:** a bulk crystal or membrane, e.g. a 5×5 mm piece of a library
  substrate. **External ID** holds the identifier given by whoever cut it.
- **Project:** a commercial sample, or any sample sent for a project or
  collaboration, thin film or not. Choose its project from Catalogue → Partners
  (for a commercial sample, a project for its supplier) and describe the sample
  (both required); optionally add their own ID or the product/batch number, and
  a spec sheet (PDF or photo). Its owner is the researcher who receives it.

There used to be a separate *Commercial* type. A migration (`0010`) turned
those samples, and the old *Collaboration* ones, into *Project*. Commercial
samples keep their ID, supplier and spec sheet, and have no project yet: the
next time one is edited it asks for one (the ID keeps its initials until an
admin changes it, see above).

### Missing or destroyed samples

A sample that can't be found, or is gone for good (used up in an analysis,
broken, thrown away), is marked so on its page: **Missing or destroyed?**
under its details (anyone who can edit the sample) asks whether it's
*Missing* or *Destroyed*, since when (default today) and a note (what
happened, where it was last seen). Nothing else changes: its record, pieces,
studies and files stay, and entries can still be added (e.g. an analysis
whose data came later). The sample then shows a red badge and notice on its
page, on the Samples list (with the note on hover), on its printable record
and on the manifesto; **It's here again** in the notice clears it. Marking
and clearing go to the Activity log (`sample_condition`). In the database
(`Sample.condition`, migration `0026`): `condition` is `missing`,
`destroyed` or empty, with `condition_on` and `condition_note`; the CSV
export has `condition` and `condition_on` columns, and `sample.json`, Import
and Update from a file carry all three (`POST /samples/{id}/condition`).

### Substrate library and its boxes (Catalogue → Substrates)

The **Substrates** tab of the **Catalogue** lists the **kinds** of substrate samples are on (e.g. *Sapphire wafer*,
*Gallium oxide*, *MgO (100)*), with material, thickness, orientation, polishing, size, supplier, batch number, notes and
spec files (PDF or photos). Anyone can add one; whoever added it and admins can edit it. A substrate used by any
sample, or with boxes, can't be deleted.

Under each kind are its **boxes** (on the list, closed to begin with: ▸ or "*n* boxes · *m* pieces in them" opens a
kind's, **Open all** / **Close all** do every kind; on the kind's page; **+ Add box** on each kind). The **filter** above
the list keeps the kinds and boxes whose name, material, code, orientation, size, place, team, supplier or batch
has every word typed (a one-letter word only as a word of its own: "box e" is *Box E*), opening the kinds whose
boxes it found; **Only boxes with pieces in them** hides the empty ones. The boxes say which
pieces of that substrate the lab has, how many are left in each box and who took the others. A box (a "bulk
set" in the code, `models.BulkSet`, pages at `/bulk-sets/{id}`; the old `/bulk-sets/` list redirects to the
Substrates tab) is e.g. a set of LiNbO₃ crystals cut into 40 pieces, a sealed bag of MgO substrates, or a box of
wafers. Each box has the **substrate** of the library it holds, a **code**, typed as written on the box (e.g.
`LN-24-03`), exactly what is in it (material with its doping, e.g. *β-Ga₂O₃ (Fe-doped)*: empty, the substrate's
material; orientation, thickness, polishing, size of a piece, supplier, batch number, notes, spec files), when it
arrived, **where it is stored** (a place from the list, as for manifestos, e.g.
*Marco Peres' office › Box A*, then where in it as free text, e.g. "sleeve 010": shown on the box's page,
the list and every piece's page, so pieces are easy to find; renaming the place renames it here too, and a
place can't be deleted while a box is kept there), **how many pieces it came with**, and the **team** whose box it is (WBS by default). The code can't be someone's initials, a
project's or team's prefix, or look like a generated sample ID; it is fixed once a piece is taken out. Boxes not
under a substrate yet are listed apart at the end of the tab.

The pieces still in the box are just a count: they belong to the team, ready to use. The
box's page shows **"12 in the box"**, with how many were delivered, how many are out as samples and
how many are **missing**, then the pieces out of the box (each a link to its sample) with their owner
and a short history (their implantations, where their membranes went).

**Missing pieces** (a field of the box): delivered, but neither in the box nor in the logbook (lost, or
taken without being recorded). They don't count as in the box and can't be taken out; when one turns
up, lower the number. When **how many it came with isn't known** (no delivery sheet), untick "Known" next
to the count and give the pieces seen: the pages then show "1 of ?".

- **Take out of the box** (members of the box's team, and admins): how many, for whom
  (yourself, someone else, or kept by the team), and **to be** what. Whether a piece is used as it is or gets a
  film is decided here, not when the box is added. Each piece becomes a sample on the box's substrate, with its
  own timeline:
  - **used as it is**: a **bulk sample**, its ID the box's code and a number (`LN-24-03-1`, `-2`, …, the lowest
    free numbers);
  - **grown on**: a **thin-film sample** with its owner's usual ID (`ASS-2026-012`; kept by the team, the team's
    prefix), still piece *n* of the box. Only for a box under a substrate.

  It is logged.
- **Put back in the box** (on the piece's page; its owner, if in the box's team, or an admin):
  a piece with nothing recorded on it (no entries, files, studies, or membranes taken from it) is
  **deleted**, and its number is free again. A **used** piece stays in the logbook with its history,
  owned by the team and marked "back in the box"; it counts as in the box again and can be taken out
  again by name. A piece that was cut can't go back.
- **A piece already in the logbook?** (on the box's page; the box's team and admins, who can edit the
  sample): a bulk sample recorded before the box was added is **linked** to it as one of its pieces.
  It keeps its own ID, owner and history, and gets the lowest free number (or the one typed). It was
  out of the box already, so it comes off the missing pieces (with none missing, off the unused ones). Put back in the box, a linked sample is always kept. **Unlink** undoes it (the sample is missing from the box again). Logged.

**A piece you can't place?** (button on the Substrates tab, `/bulk-sets/find`): for a bulk piece whose
box isn't known (e.g. someone making devices from membranes). Say what is known (material or
dopant, orientation, thickness, anything written on it or its box, even faded) and the page suggests
the boxes it could be from, best first, with what matches; boxes that contradict it (another orientation
or dopant) are left out, empty ones included. **It's a piece of this set** records it as one of the
box's pieces, kept by its team (it comes off the missing pieces; a box whose count isn't known grows by
one). **None of these?** adds it as a bulk sample of the team (WBS), tagged `unknown bulk set`, with what
was known in its description and no library substrate needed; it is tracked from then on. Its
implantations and membranes go on its page as dated steps: exfoliating and implanting again, cycle after
cycle, is just more steps in date order (an earlier cycle found later slots in by its date).

In the box = pieces it came with − pieces out − missing pieces. A box with pieces in the logbook can't be deleted.
Its record is written to `uploads/bulk-sets/<code>/bulk_set.json` with its files (format 5: details, its
`substrate`, in the box, and each piece's ID, number, `sample_type`, owner and `in_box`).

Migration `0047` (`bulk_sets.substrate_id`) made **one general kind per material** (`MERGES` in the migration):
the library's Ga₂O₃ entries were merged into *Gallium oxide*, the sapphire ones (e.g. *Sapphire wafer*) into a new
*Sapphire*, amorphous SiO₂ (*Fused Silica*, *Quartz Glass*) into *Fused silica*, and crystalline quartz into *Quartz*
(Si/SiO₂ wafers, an oxide on silicon, were left alone). A general kind keeps no specs of its own: they are on its
boxes. The samples on the old entries moved to the general one, with the entry they were on and its specs
written at the end of their description (e.g. "Substrate: Sapphire wafer (c-plane, 1000; 650 µm; single-side polished;
100 mm diameter; Siegert Wafer)"; an entry kept as the general one did the same for its own samples), their files followed, every set of those materials became a box of it, and the
pieces already out got their box's kind as their substrate.

### Membranes: the Add membranes step

Ion implanting a bulk piece lets membranes be lifted off it and put on other samples. They are a
layer like a deposited one, so **Add membranes** is a step type in **Add Process Step** on the
receiving sample's page; choosing it opens its own form, which records the step:
the bulk pieces they came from (bulk samples you can see, implanted ones first with their
implantation), **how many from each**, the method and membrane thickness, date, who, notes. Edit it
from the step's pencil (same form); delete it as any step. The receiving sample's [film
stack](#layers) gets a **membrane layer** of the pieces' material (the typed thickness, if any),
and each source piece's page has a **Membranes** row listing where its membranes went.

### Projects (Catalogue → Partners)

The **Partners** tab of the **Catalogue** lists the projects: collaborations with universities and
centres that send us samples, and the companies we buy commercial samples
from. For each: name, institution or company, code, country,
contact person and email, notes. One institution can have several projects,
each with its own samples. The institution field suggests the ones already
entered, so each is spelled the same way. The code (2–6 letters or digits)
works like a researcher's initials in sample IDs, so it can't be anyone's
initials (and initials can't be a project's code). It's fixed once a sample
uses it. Anyone can add a project; whoever added it and admins can edit it,
and a project with samples can't be deleted. Searching on the Samples page can group results by
project, and the CSV has `project` and `institution` columns.

### Timeline

Steps and analyses share one timeline per sample, ordered by an explicit
`position`. Dates are optional and record the day only:

- A new dated entry goes before the first entry with a later date, so after
  any already on the same day; an undated one is appended. Changing an
  entry's date moves it the same way; other edits leave it where it is.
- The ↑/↓ arrows move entries freely: to order entries from the same day,
  or to override the dates altogether.
- **Sort by date** puts the dated entries back in date order, keeping the
  order you chose within a day; undated entries keep their places.

**Planned entries.** **Plan a step** on the sample page opens the step form
with **Planned, not done yet** ticked (the box is on every step and analysis
form). A planned entry sits on the timeline like the others, with a dashed
amber border, a *Planned* badge and its date shown as "for <date>". Until it
is done it is left out of search (the entries table, the filters and the
technique dropdown), the CSV exports, deposition rates and plots, and what a
piece inherits. **Mark as done** on its card opens the edit form with the box
unticked: check the values, the date included, fill in what was only known on
the day (for a deposition, the base and working pressure) and save. The flag is
the `planned` column on `process_steps` and `analyses` (migration `0016`).

**Deposition duration calculator.** The Deposition form has **Target
thickness** (nm) and **Rate used for the time** (nm/min) before the Duration:
filling both in works the duration out (thickness ÷ rate, as min:s), on a
planned deposition or any other. **Use the last known rate** under the rate
fills it in with the rate of the latest deposition you can see whose machine,
target, gas, gas flow and power match those filled in on the form (empty ones
match anything), measured if it was measured (even when a rate was also typed
on it), and says which deposition that is. Both values are kept on the entry, so a planned deposition records the
rate its time came from. They're separate from the Deposition rate field (the
rate actually achieved), so they don't count as rates in search and plots.
Migration `0016` adds the two fields to an existing Deposition type, before its
Duration, keeping any changes an admin made to it.

### Photos and files

Each step and analysis card on a sample's page has **📷 Add photos** (opens
the camera or gallery on a phone; pick several at once) and **📎 Attach
files**. Uploads start as soon as files are chosen, and you can also drag
files onto a card (pictures count as photos). The step and analysis forms take
photos and files too.

Only pictures (JPEG, PNG, GIF, WebP, BMP, TIFF, HEIC, AVIF, SVG:
`images.PHOTO_TYPES`) are shown as photos; anything else is a file, whatever
type the browser says it is. Windows calls `.raw` a camera-raw image, so
browsers send XRD `.raw` scans as `image/x-…-raw`: they are stored as files.

**🗂 Manage files** on a step's or analysis's card and its edit form (shown once it has files;
`/samples/{id}/files?only=analysis:12`, `routers/sample_files.py`) lists that
entry's photos and files on one page; **All the sample's files** there shows
them all, grouped by the sample itself (spec sheet) and each of its steps and
analyses. Tick several (or a whole entry, or all) to **Delete ticked** (to the
trash, as below) or to **Move** them to another of its entries (e.g. uploaded
to the wrong step); or change names in their boxes and **Save names** (a name
with no extension keeps the old one). Moving or renaming also moves the file in
`uploads/` to match, unless other entries share it. Only the files you could
change on the sample page can be ticked; a piece's inherited entries are
managed on the sample they're recorded on. A file uploaded more than once to
the same place (the same content, or the same name and size) is marked
**Extra copy**, and **Tick the extra copies** ticks them all, leaving the first
of each, ready for **Delete ticked**.

To take notes while an analysis is running, use **💾 Save** next to **Notes**
on the step or analysis form (or Ctrl+S): it saves and brings you back to the
form, notes in focus, instead of going to the sample's page. A new entry is
created by the first Save and edited from then on. A screenshot pasted on the
form (Ctrl+V) goes into the Photos field, named `screenshot_<date>_<time>.png`,
with a preview under the notes (× takes it out); it is uploaded on the next save.

To add the same photos or files to several entries at once, across samples,
use **Add files** at the top of the Samples page (`/attach`, `routers/attach.py`). Filter by type
(one step or analysis type, or any step / any analysis), date range (with
**Today** and **Yesterday** shortcuts), sample or notes, and **Done by me**
(on by default: entries you performed). Only entries you can edit are listed,
newest first, up to 300. Tick them (or tick all), choose photos and/or files
in the fields above the list and press **Add to the ticked entries**: each file is stored once, in the
first ticked entry's folder, and shared by the others, as for a run. An
entry that already has the file (the same content, whatever its name) doesn't
get it again; the message after adding says how many times that happened.

- **Photos** larger than 2560 px or 2 MB are rotated upright, downscaled and
  saved as JPEG (quality 85, stepped down if needed to stay under 2 MB;
  about 0.5–1 MB for a typical phone photo). Smaller photos are kept as
  uploaded. iPhone HEIC photos are converted to JPEG. Re-encoding drops
  metadata such as GPS location.
- **Files** are always stored exactly as uploaded, so raw data images
  (e.g. 16-bit TIFFs from SEM/AFM) keep full quality.
- Every image gets a small thumbnail for the timeline; click it for the
  full-size file.

The limits are settings (`PHOTO_MAX_PX`, `PHOTO_MAX_MB`, `PHOTO_JPEG_QUALITY`,
`THUMB_PX`) and can be overridden in `.env`. This needs Pillow and
pillow-heif from `requirements.txt`; after updating, rebuild the container
with `docker compose up -d --build`. Without them, photos are stored
unchanged and shown without thumbnails.

On disk, `uploads/` has one folder per sample ID and, inside it, one per
step or analysis (its date, or the upload date if it has none, and its
technique), so the folder can be browsed without the app. Files keep the
names they were uploaded with:

```
uploads/
  ASS-2026-001/
    sample.json                           ← the sample's record (see below)
    spec sheet.pdf                        ← the sample's own files
    2026-10-20_Deposition/
      IMG_1234.jpg
      thumbs/                             ← timeline previews
    2026-10-22_XRD-HRXRD/
      scan 01 (final).raw
      scan 01 (final) (2).raw             ← same name taken: (2), (3), …
  substrates/
    Si-100-wafer/datasheet.pdf
  bulk-sets/
    LN-24-03/bulk_set.json               ← a bulk set's record, next to its files
  studies/
    3-Contacts-on-Ga2O3/                   ← a study (<id>-<title>, kept if it's renamed)
      study.json                           ← the study's record (see below)
      paper.pdf                            ← its files, and those on its notes and references
  procedures/
    5-My-XRD-2th-om-scan/                  ← a procedure (<id>-<title>, kept if it's renamed)
      procedure.json                       ← the procedure's record (see Procedures)
      checklist.pdf                        ← its files
```

Only characters Windows can't store in a name (`<>:"|?*`) are replaced by
`_`. Folders are fixed when the file is uploaded: changing an entry's type
or date later doesn't move its files. A file shared by several samples (a
run) is stored once, in the folder of the sample it was uploaded on. The
database still links every file to its entry, so keep `uploads/` and the
database together (see Backups).

**A file is stored only once.** Each attachment keeps a SHA-256 hash of its
file. Uploading a file identical to one already stored, under any name and on
any entry, doesn't store it again: the new attachment points at the stored
file, as with a run, so it can live in another sample's folder. The same file
added twice to the same entry is only attached once. Photos are compared after
downscaling, so the same phone photo matches itself.

**Deleted files wait 30 days in the trash.** Deleting a file, or the step,
analysis or sample it's on, moves the file to
`uploads/.trash/<day deleted>/`, under the same path it had
(`uploads/.trash/2026-11-06/ASS-2026-001/…/scan.raw`). A file another entry
still uses stays where it is. Day folders older than `TRASH_DAYS` (30) are
deleted when the app starts and once a day after. To get a file back, copy it
out of the trash and attach it again. (Before this, deleting an entry or
sample left its files on disk and their records in the database.)

**Duplicates and leftovers from before.** Files stored before migration `0015`
have no hash yet. On the DB host, after updating, run

```bash
docker compose exec app python -m backend.dedupe_files           # report only
docker compose exec app python -m backend.dedupe_files --apply   # do it
```

It hashes every stored file; points all attachments with the same content at
the oldest copy and moves the other copies to the trash; drops the same file
attached twice to one entry; and drops the records of files whose entry or
sample was deleted, moving those files to the trash too, unless something else
uses them. Without `--apply` it only lists what it would do. Files missing
from disk are listed and left alone.

Each sample folder also has a `sample.json`: a copy of everything the
database holds about that sample (details, owner, sharing, substrate,
project, its own timeline with parameters, notes, who did what and when, and
the files of each entry). It is rewritten after every change and for all
samples when the app starts (or on demand:
`docker compose exec app python -m backend.sample_backup`), so it's always current. It's there so that, if
the database is lost, `uploads/` still says what every file is. A piece's
file doesn't repeat the entries it inherits: `cut_from` names the parent
and the Cut step, and they are in the parent's file. Each study's folder
has a `study.json` in the same way (see [Studies](#studies)), and each
procedure's a `procedure.json` (see [Procedures](#procedures)). Users, entry
types, dropdown values and suggestions aren't in these files; the database
dump is still the real backup.

Mandatory: the substrate for thin-film and bulk samples, a project and a description for project samples, and the type of each step/analysis. `required` in
a type's schema is a hint shown on the form, not enforced.

The tables are created and kept up to date by migrations that run when the
app starts; see [Schema changes (migrations)](#schema-changes-migrations).
Never recreate the database to apply a model change.

### The `sample.json` file

`uploads/<sample ID>/sample.json` is plain JSON, written with UTF-8 and
indented, so it can be read without the app. Top level:

| Key | Meaning |
|---|---|
| `format` | Version of this layout (2 adds `visibility`, `previous_codes`, per-entry `status`/`proposed_by` and `devices`; older files lack them. 4 replaces the types `commercial` and `collaboration` with `project`; 5 adds `planned` on entries; 6 adds `on_step_id`, `on_substrate` and `partial` on steps; 7: a Deposition's `base_pressure` is in 10⁻⁶ Torr, not mTorr; 8 adds `studies`; 9 adds `procedure` on entries; 10 adds `owner_team`; 11 adds `condition`, `condition_on`, `condition_note`; 12 adds `bulk_set`, and `membranes_from` on Add membranes steps). Currently 12. |
| `written_at` | When the file was last written. |
| `id`, `code`, `previous_codes` | Database id, the sample ID, and any IDs it had before an admin changed it. |
| `label`, `sample_type`, `is_reference`, `visibility`, `tags`, `description`, `film_material`, `substrate_dimensions`, `external_id`, `supplier`, `created_at` | The sample's own details. `sample_type` is `thin_film`, `bulk` or `project`; `visibility` is `personal`, `team` or `public`. |
| `condition`, `condition_on`, `condition_note` | `missing` or `destroyed` with since when and why, or `null` while the sample is there ([Missing or destroyed samples](#missing-or-destroyed-samples)). |
| `owner`, `requested_by` | `{username, name, initials}` or `null`. |
| `owner_team` | The name of the team the sample belongs to when it has no owner (see [Samples owned by a team](#samples-owned-by-a-team)), else `null`. |
| `shared_with` | List of `{username, name, initials, can_edit}`. |
| `substrate`, `project` | The library substrate / project it refers to, copied in full (`null` if none). |
| `cut_from` | For a piece: `{sample, cut_step_id, cut_position}`: the parent's ID and where on its timeline the Cut step is. The piece inherits everything before that position; those entries are in the parent's file, not repeated here. |
| `files` | Files attached to the sample itself (e.g. a spec sheet). |
| `devices` | The devices made on the sample: list of `{label, notes}`. |
| `bulk_set` | For a piece of a bulk set: `{code, piece, in_box, storage}` (the set's code, its number, whether it was put back in the box after being used, and where the set is stored), else `null`. |
| `studies` | The studies it is in: list of `{id, title}` (their notes and references are in each study's `study.json`). |
| `manifesto` | The printed [manifesto](#manifesto-several-samples-on-one-page) it is filed with: `{id, title, storage}` (where it is kept), else `null`. |
| `place` | Where it is kept loose, without a manifesto (*Room 2.14 › Box A*), else `null`. |
| `timeline` | The sample's own steps and analyses, in order. |

Each `timeline` entry has `id`, `kind` (`step` or `analysis`), `type` (the
technique, e.g. `Annealing`), `position`, `performed_at` (a date), `location`,
`performed_by` (`{username, name, initials}` for a user, `{name}` for someone
without an account, or `null`), `notes`, `run_id` (entries added to several
samples at once share it), `status` (`approved`, or `pending` for an entry a
teammate proposed that the owner hasn't approved), `proposed_by`, `planned`
(`true` for an entry planned and not done yet), `procedure` (`{id, title}` of
the procedure followed, or `null`), `created_at`, on a step
`on_step_id` / `on_substrate` / `partial` (what a deposited layer was put on:
the `id` of another deposition, or the bare substrate, or neither for
everything so far; `partial` when it covers only part of it, see
[Layers](#layers)),
`files` (`file` is the path under `uploads/`, plus `original_name`, `size`,
`mime_type`, `uploaded_by`, `uploaded_at`) and **`parameters`**. An analysis
also has `device`: the label of the device it was measured on, or `null`. An Add membranes step
has `membranes_from`: list of `{sample, sample_id, count}`, the bulk pieces the membranes came from.

`parameters` is an object keyed by the field keys of the entry's type (see
[Steps and analyses: parameters](#steps-and-analyses-parameters)): numbers as
numbers, text as text, durations as `"min:ss"`. A *variant* (e.g. Annealing's
Furnace/RTA) stores the chosen value under its key and the chosen option's
fields next to it; a ticked *check* stores `true` and its fields next to it; a
*modes* field (e.g. XRD) stores `{mode: {sub-key: value}}`. Keys the type no
longer has stay as they were. Example, trimmed:

```json
{
  "format": 2, "code": "ASS-2026-001", "visibility": "personal",
  "owner": {"username": "ana", "name": "Ana Silva", "initials": "ASS"},
  "substrate": {"name": "Si 100", "material": "Si", "orientation": "(100)", "thickness_um": 525.0, "batch_no": null},
  "timeline": [
    {"id": 1, "kind": "step", "type": "Annealing", "position": 0, "performed_at": "2026-10-22",
     "location": "INESC MN", "performed_by": {"username": "ana", "name": "Ana Silva", "initials": "ASS"},
     "parameters": {"method": "Furnace", "temperature": 800, "duration": 60}, "status": "approved", "files": []},
    {"id": 1, "kind": "analysis", "type": "XRD / HRXRD", "position": 1, "performed_at": "2026-10-23",
     "performed_by": {"name": "Rui (visitor)"}, "parameters": {"mode": "2θ/ω"}, "status": "approved",
     "files": [{"file": "ASS-2026-001/2026-10-23_XRD-HRXRD/scan01.raw", "original_name": "scan01.raw", "size": 1000}]}
  ]
}
```

## Devices on a sample

When several devices come out of one sample, finish the process that makes
them, then click **⚡ Make devices** next to *Cut into pieces*, on the right
of the sample page's buttons (*Add Process Step*, *Plan a step* and *Add
Analysis* are on the left) (the dialog explains it too, and lists
the existing devices so you can remove one): give the labels (D1, D2, …, or just how many) and the date. This puts
a **Devices made** step on the timeline, listing the devices; everything
before it is their shared history. Steps added afterwards, such as annealing,
still go on the sample and so apply to all its devices. It isn't tied to any
particular process, and more devices can be made later with another
**Devices made** step.

An analysis has an optional **Device** field to say which one it was
measured on; left empty, it concerns the whole sample. Removing a device
keeps its analyses, now on the sample as a whole; deleting a *Devices made*
step removes its devices the same way. Pieces cut from the sample inherit
the analyses with their device label. The CSV has a `device` column, and
`sample.json` a `devices` list.

## Cutting a sample into pieces

**✂ Cut into pieces**, next to Add Process Step and Add Analysis on a
sample's page, records a "Cut" step on its timeline and creates one new
sample per piece. It's the only way to add a Cut: Add Process Step doesn't
offer it, and an existing step can't be changed to or from Cut. The form asks for a photo of
the pieces; write each piece's letter next to it so it's clear which is
which. A tick box adds an extra
reference piece (`<ID>-REF`, marked **Reference**). Each piece:

- **inherits** the parent's timeline up to the Cut step. Inherited entries
  show greyed out with "from <parent>" and can only be edited on the parent.
  Nothing is copied, so fixing a parent entry fixes it for every piece.
  Pieces of pieces inherit through the whole chain.
- gets the parent's ID plus a suffix (see Sample IDs) and an optional label.
- copies the parent's type, substrate, film, tags and shares (whoever cuts
  someone else's sample also gets edit access to the pieces).
- belongs to the researcher picked for it on the cut form, by default
  whoever cut it (**Cut by**, you unless you pick someone else; they're
  recorded as the Cut step's performer). A piece given to someone other
  than the parent's owner is assigned as described in
  [Assigning a sample to someone else](#assigning-a-sample-to-someone-else),
  and the parent's owner keeps edit access to it.
- gets its own steps and analyses after the cut, separate from its siblings.

The parent stays usable after the cut, and anything added to it afterwards
belongs to the parent only. Moving the Cut step on the parent's timeline
changes what the pieces inherit. A sample can't be deleted while it has
pieces, and neither can a Cut step that pieces were cut at.

**Deleting several samples.** Tick them on the **Samples** list (the same
boxes as the [manifesto](#manifesto-several-samples-on-one-page):
ticking a sample ticks its pieces) and click **Delete selected** (it shows once samples are ticked, at the left of
the header buttons, away from **Manifesto**). A page
lists what will be deleted, and which of the ticked samples stay and why;
nothing is deleted until you confirm there by **typing the number of samples
that will go** (the button stays greyed out until it matches; the server checks
it too, against the list worked out again as you confirm, so if it changed in
between nothing is deleted and the page asks again; `routers/samples.py`,
`delete_selected`). The rules are a single delete's: you need the owner's
rights on each sample, and a sample goes only together with all the pieces
cut from it (they're deleted first), so a sample whose pieces aren't ticked,
or can't be deleted, stays. Each deleted sample is logged in the Activity
log, and its files go to the trash unless another sample also uses them.
While it deletes, the page says so, with the time so far.

Access to a piece includes its inherited history (entries and files from
before the cut), even without access to the parent. Search matches pieces on
inherited entries, and the CSV marks those rows in `inherited_from`.

## Importing samples

**Samples → Import** adds samples written up in JSON files, such as old
samples from before the logbook. Upload one `.json` file, several, or a
`.zip` with `.json` files plus the photos and files they name. Everything is
checked first and the page shows what would be created: each sample's ID,
owner, number of entries and files, and its pieces, with any errors (nothing
can be imported until they're fixed) and warnings (worth a look, e.g. a
parameter that isn't on the type's form). Nothing is saved until **Import**:
the page says "Upload complete!" and that nothing is saved yet. Once imported
it says "Import complete!", with links to import more samples or go back to
the list.
Any user can import; the import is recorded in the Activity log, with the new samples' IDs (a long list is cut
short in the log's *On* column and given whole in *Details*).

A big zip takes a while: while it uploads the page shows how far it is, then
that the server is checking the files (with the time so far), and **Import**
says it's saving. If the server stops answering (a file too big for its
memory, for instance) the page says so: split the zip, e.g. one sample per zip.
A zip may unpack to at most 2 GB.

**With an AI assistant.** **Download AGENTS-IMPORT.md** at the top of the page
(`GET /samples/import/AGENTS-IMPORT.md`, `backend/import_guide.py`; the old
`/samples/import/AGENTS.md` and `CLAUDE.md` redirect there) gives an
instruction file for an assistant such as Claude Code or Codex (tell the assistant to read it, or say so in the folder's `AGENTS.md` / `CLAUDE.md`): put it in the folder
with the old records (typed-up notebooks, spreadsheets, photos, data files)
and ask it to prepare the zip. The fixed part (`backend/import_guide.md`)
explains the logbook, the format below (people are not listed: it
asks for usernames) and how to lay out the zip, and tells
the assistant to ask rather than guess. It ends with this logbook's names as
the import looks them up for the downloading user: step and analysis types with
their parameter keys (units, lists, variants, modes), substrates, teams, projects, the procedures they can see and the studies they co-own.
Keep `import_guide.md` in step with the format (a test checks every field the
import reads is named in it).

A file holds one sample (an object), a list of them, or `{"samples": [...]}`.
Unknown fields are errors, so typos don't get lost.

```json
{
  "label": "ZnO on Si", "sample_type": "thin_film", "team": "WBS", "year": 2019,
  "substrate": "Si (100)", "film_material": "ZnO", "substrate_dimensions": "10x10 mm",
  "tags": ["old"], "description": "From the 2019 notebook, p. 12",
  "visibility": "team", "files": ["photos/overview.jpg"], "studies": ["ZnO annealing"],
  "timeline": [
    {"kind": "step", "type": "Deposition", "performed_at": "2019-03-04", "performed_by": "asousa",
     "location": "CTN", "parameters": {"target": "ZnO", "thickness": 100, "duration": "12:30"},
     "notes": "first try", "files": ["photos/after-dep.jpg"], "ref": "zno"},
    {"kind": "analysis", "type": "XRD / HRXRD", "performed_at": "2019-03-10", "files": ["xrd/scan.xy"]},
    {"kind": "cut", "performed_at": "2019-04-01", "method": "Diamond saw", "pieces": [
      {"label": "contacts", "timeline": [
        {"kind": "step", "type": "Deposition", "on": "zno", "partial": true, "parameters": {"target": "Au"}}]},
      {"label": "spare", "owner": "bob"},
      {"is_reference": true}]}
  ]
}
```

| Sample field | Meaning |
|---|---|
| `owner` | Username of the researcher it belongs to (initials or full name also work if no one else has them). Someone else's sample is created on their behalf and waits for them to confirm it, as in [Assigning a sample to someone else](#assigning-a-sample-to-someone-else); an admin's import goes straight to them. |
| `team` | Instead of `owner`, when nobody is known: the sample [belongs to the team](#samples-owned-by-a-team) and its ID starts with the team's name (`WBS-2019-001`; the name must be 2–6 letters or digits). Only the team's members and admins can import a team's samples. Without `owner` or `team` the sample is yours. |
| `year` | The year in its ID. If left out: the year of its first dated entry, or else this year. Samples in one import are numbered in date order. |
| `sample_type` | `thin_film` (default), `bulk` or `project`. |
| `substrate` | A thin film or bulk sample's substrate, by its name under Catalogue → Substrates (add missing ones there first; the Import page links to the forms). |
| `bulk_set` | A bulk sample that is a piece out of a box ([bulk set](#substrate-library-and-its-boxes-catalogue--substrates)): `{"code": "LN-24-03", "piece": 4}`, or just the code for the lowest free number. Its ID is the set's code and number, it needs no `substrate` (it gets the box's), and only the set's team (and admins) can import it; no more than are left in the box. |
| `project` | A project sample's project, by code or name; a project sample also needs a `description`. |
| `label`, `film_material`, `substrate_dimensions`, `external_id`, `description`, `tags`, `visibility`, `is_reference` | As on the sample form. `visibility` is `personal`, `team` (default) or `public`. |
| `condition`, `condition_on`, `condition_note` | Only for a sample that is no longer there: `missing` or `destroyed`, the date (default today) and what happened. |
| `files` | Paths inside the zip, relative to the `.json` file; attached to the sample. |
| `studies` | Titles of [studies](#studies) to add the sample to, as from the study's page: only studies you co-own (any if you're an admin). A title that matches none of them, or several, is an error. |
| `timeline` | Its steps, analyses and cuts, in order. |
| `code` | Only to update a sample already here (see [Updating samples already here](#updating-samples-already-here)): its ID. Not needed when its `label` is unique among the samples you can edit. |

| Timeline entry field | Meaning |
|---|---|
| `kind` | `step`, `analysis` or `cut`. |
| `type` | The step or analysis type, as named in the logbook (e.g. `Deposition`, `XRD / HRXRD`). `Devices made` can't be imported. |
| `membranes_from` | Only, and needed, on an `Add membranes` step: `[{"sample": "LN-24-03-4", "count": 3}]`, the bulk samples the membranes came from (already in the logbook and visible to you, or pieces in the same import with their `piece` number) and how many from each. |
| `performed_at` | `YYYY-MM-DD`; leave it out if the day isn't known (say what is known in the notes). |
| `performed_by` | A username (the entry is then linked to them), or any name for someone without an account. |
| `location`, `notes` | As on the form. |
| `parameters` | The type's parameters by key, as stored (see [Steps and analyses: parameters](#steps-and-analyses-parameters) and *Configurations → Step & analysis types*): numbers can be typed with a decimal comma (rows, as an implantation's, as `"implants": [{"ion": "Au", "energy": 160, "fluence": 5e16}, {"ion": "Ag", …}]` or each column as a list, a value per row), durations as minutes or `min:ss`, tick boxes as `true`, modes as `{"mode": {"sub-key": value}}`. Keys the type doesn't have are kept as extra parameters, with a warning. New dropdown values are added to their lists. |
| `procedure` | The title of the procedure followed. |
| `files` | Files for the entry, as for the sample. |
| `ref`, `on`, `partial` | Depositions only: `ref` names a deposition so a later one (on this sample or a piece cut after it) can sit on it with `"on": "<ref>"`; `"on": "substrate"` puts it on the bare substrate; `partial` makes it cover only part (see [Layers](#layers)). |
| `run` | Entries done together on several samples or pieces (e.g. contacts deposited on eight pieces at once): give them the same `"run": "<name>"` and they become one [run](#one-step-or-analysis-on-several-samples), as if added to several samples on the form. The entries of a run must be of one type; a run spans one import (all its files), so put samples that share runs in the same zip. Each keeps its own parameters, notes and files. |
| `pieces` | Cuts only, with `method`, `performed_at`, `performed_by`, `location`, `notes` and `files` (photos of the pieces). One object per piece: `label`, `substrate_dimensions`, `description`, `tags`, `files`, `studies`, `is_reference` (at most one), `condition` / `condition_on` / `condition_note`, `owner` or `team` (default: the parent's) and its own `timeline` after the cut, which can hold further cuts. Pieces get the usual `-A`, `-B`, `-REF` IDs and inherit the parent's timeline up to the cut. |

Between the check and the import the upload waits in `uploads/.imports/`;
it's removed once imported, or after a day if it never is (an upload whose
check found errors is removed straight away).

### Updating samples already here

Samples that are already in the logbook (imported earlier, say, whose records
have since been put right) are brought up to date from the same kind of file
(`backend/sample_update.py`):

- **On the Import page**, with **Update samples already here (same label)**
  ticked (it starts unticked), each sample in the file that's already here is
  compared with it instead of being imported again; the others are imported
  as usual, all in one go. "Already here" means the top-level sample (not a
  piece) whose ID the file gives as `code`, else the one with the same
  `label`, among the samples you can edit. Several with that label is an error:
  give `code`. Different samples can share a label (two sets both numbered 1,
  2, 3…), so a sample matched only by its label has **Not the same sample:
  import it as a new one**: the file is checked again with that sample created
  as new (`POST /samples/import/{token}/check` with `new`, the file samples'
  keys `f0`, `f1`… in file order). Unticked, everything is imported as new
  (and `code` is an error).
- **On a sample's page**, **Update from a file** (`/samples/{id}/update`; not on
  pieces, which come with their parent's file) does the same for that sample
  only: the file's only sample, the one with its `code`, or the one with its
  label. Nothing else in the file is created.

Upload the file and the page lists, for each sample already here and its
pieces, every difference with a tick box. What the file adds or changes starts
ticked; what it would take away (a value it leaves empty, a parameter, a file,
an entry it doesn't have) starts unticked. Only the ticked changes are made,
when you confirm; nothing is saved before.

- **Sample fields:** those the file gives (`label`, `description`,
  `film_material` / `external_id`, `substrate_dimensions`, `substrate` /
  `project`, `tags`, `visibility` (owner only), `is_reference`, `condition`
  (and `condition_on` / `condition_note` when given)), and studies
  to add it to. The ID, owner, year and type are never changed (a warning says
  so if the file differs): Edit does that.
- **Entries** are matched in order by kind, type and date, then what's left by
  kind and type (so a new date shows as a change of date). A matched entry
  shows its changed date, performer, place, notes, procedure, each parameter,
  files and layer (`on` / `partial`); one that's only in the file can be added
  (where the file has it); one that's only in the logbook can be deleted (cuts
  are never deleted). Planned entries, "Devices made" and entries awaiting
  approval aren't compared. If the file has the matched entries in another
  order, **Order of the timeline** puts them in the file's.
- **Files** are compared by content: the same file under another name is the same file.
- **Pieces** of a matched cut are matched by label (unlabelled ones in order).
  New pieces can be added (with the next `-A`, `-B`… code, the parent's owner
  and shares, as from the Cut form); pieces not in the file are left alone.
- **Runs:** entries the file gives the same `run` become one run, across all
  the file's samples, new and already here; an entry already in a run keeps it
  (and the others join it). So put samples that share runs in one file.

As at import, the upload waits in `uploads/.imports/` between the check and
the changes; the import's Activity log entry lists only the new samples.

## Studies

The **Studies** tab (`/studies`, `routers/studies.py`, permissions in
`backend/studies.py`) is for work that spans several samples: an annealing
series, a contact-metal comparison, a collaboration's batch. A study has a
title, a description, an optional **code repository** (a link, e.g. the
GitHub repository with the analysis code; `github.com/…` gets `https://`, and
the study's page links to it), a **status** (*To do*, *Ongoing*, the default, or
*Concluded*: set on its form, or by co-owners from the list next to its title;
the Studies list shows it and filters by it) and four parts:

- **Samples.** **+ Add samples** on the study's page lists every sample you
  can see that isn't in the study yet; type in its box to narrow the list
  (by ID, name, owner, type, tag, film or substrate material; every word
  typed must match), tick as many as you like (**Tick all shown** ticks the
  ones left after narrowing) and **Add ticked samples**. Or use
  **Add to a study…** in the *Studies* row on a sample's page, which also lists the studies the sample is in. Only samples
  you can see can be added, and a study's page lists only the samples the
  viewer can see ("and 2 samples you can't see" for the rest). A sample can be
  in several studies; deleting a sample takes it out of them.
- **Files.** Photos and files of the study as a whole, not of one note or
  reference: a draft of the paper, a summary figure, a data table. Co-owners
  add them under **+ Add files** and can remove them; anyone who sees the
  study can open them. They are attachments with `entity_type` `study`
  (`entity_id` the study's id), stored with the notes' files.
- **References.** Paste a DOI (bare, `doi:…` or a `doi.org` link) or any
  link, with an optional note on why it matters. For a DOI the title, authors,
  journal and year are looked up at doi.org (`backend/doi.py`); if that fails
  (no internet on the host, unknown DOI) the reference is kept with the DOI
  and whatever title was typed. **Anyone who can see the study can add a
  reference**; co-owners and whoever added it can **Edit** it (DOI or link,
  title, authors, journal, year, and the note, e.g. to add to it after
  reading the paper; a new DOI is looked up, filling only what was left
  empty) or remove it. A reference can have **files**, e.g. the PDF with your
  highlights (added with it or under *Edit*; anyone who sees the study can
  open them, and the people who can edit the reference can remove them; stored
  with the notes' files). A reference lists the notes that are about it.

  **Publications**, above the references, are the papers that use the
  study's data. They are added the same way (**+ Add a publication**, a DOI or
  link, looked up likewise) and work like references (files, notes about them,
  the same rights); ticking or unticking *One of the study's publications*
  under *Edit* moves a paper between the two lists. They are rows of
  `study_references` with `published` true.
- **Notes.** Dated notes for literature, thoughts and plans, with an
  optional title, photos and files. They are ordered like a timeline: a new
  or re-dated note goes after the others of its day, and ↑/↓ move it. A note
  can be **about** one of the study's references, one of its samples, or
  one of their steps or analyses, and links to it. Each sample in the list (and in
  *Insert reference*) has a short summary after its code (label, type, film / substrate,
  researcher) to tell them apart. The list also offers, under each sample, the
  pieces cut from it (and pieces of those) that you can see, with their own
  steps and analyses; a piece that is itself in the study also offers the
  steps it inherited from the sample it was cut from. The text is Markdown,
  as in procedures (`backend/markdown.py`); **🔗 Insert reference** above it
  puts a link at the cursor to one of the study's references (to its entry in
  the study, with your note and files, not to the paper's website), or to any of the
  samples, pieces, steps and analyses the *About* list offers (searchable,
  e.g. `[TST-2026-001-A · Annealing](/samples/12#step-34)`). What concerns a single step (its parameters,
  results, files) still belongs on the step. The study's, its notes' and its references' files are
  stored under `uploads/studies/<id>-<title>/`.
  As on the step and analysis form, **💾 Save** next to the text (or Ctrl+S) saves the note and
  comes back to its form, to go on writing; a screenshot pasted (Ctrl+V) goes into the photos
  and into the text at the cursor (below).

**Co-owners.** Whoever creates a study is its first co-owner and can add
others (any user with an account). Every co-owner, and admins, can change
everything: details, samples, notes, co-owners. A study always keeps at least
one. **Who can see it** works as for samples: *Personal*, only its
co-owners; *Team*, also everyone in a co-owner's team (the default);
*Public*, everyone logged in. A **coordinator** sees every study a member of
their team co-owns, even a personal one, but can't change it unless they are
a co-owner. The tables are `studies`, `study_owners`,
`study_samples`, `study_references` and `study_notes` (migration `0020`;
`study_notes.reference_id`, migration `0022`; `studies.status`, migration `0023`;
`studies.repo_url` and `study_references.published`, migration `0025`).

**Printing.** **🖨 Print / PDF** on a study's page opens it laid out for A4
(`/studies/{id}/print`, `studies/print.html`), like a sample's printable
record: details, co-owners, the code repository, the samples (only those the
reader can see), the study's files (photo previews and names), the publications and the references as numbered lists, and the notes in order with photo previews and
file names. Print it, or choose *Save as PDF* as the printer. A sample's own
printout lists the studies it is in.
**Manifesto** next to it opens the [manifesto](#manifesto-several-samples-on-one-page)
of the study's samples (those the reader can see), titled with the study's name:
`/samples/sleeve?title=…&ids=…`, as if they had been ticked on the Samples list.

**`study.json`.** Next to its files, `uploads/studies/<id>-<title>/`
(named when the study is created, and kept if it's renamed) has a
`study.json`, written like `sample.json`: after every change and for every
study at start-up. Keys: `format` (currently 5; 5 adds `files`), `written_at`, `id`, `title`,
`description`, `repo_url`, `visibility`, `status` (`todo`, `ongoing` or `concluded`), `created_at`, `created_by`, `owners`
(`{username, name, initials}`), `samples` (`{id, code, label, added_at}`),
`files` (the study's own, as in `sample.json`),
`references` (`id`, `doi`, `url`, `title`, `authors`, `journal`, `year`, `note`,
`published` (true for the study's publications), `added_by`, `created_at`, `files` as in `sample.json`) and `notes`, in order (`id`, `position`, `noted_on`,
`title`, `text`, `author`, `created_at`, `files` as in `sample.json`, and
`about`: `null`, `{kind: "reference", id}` (a reference's `id` in
`references`), or `{sample, sample_id, kind, id}` where `kind` is `sample`,
`step` or `analysis` and `id` is the entry's `id` in that sample's
`sample.json` timeline; `sample` is where the entry is recorded, so it can be a
piece cut from one of the study's samples, or the sample a piece inherited the
step from). Deleting a study removes its `study.json`; its
files go to the trash.

## Procedures

The **Procedures** tab (`/procedures`, `routers/procedures.py`, permissions
and the entry form's choices in `backend/procedures.py`) is where people write
down how they do a technique: their XRD scan, their annealing, their
cleaning. A procedure has a title, the **technique** it is for (a process
step or analysis type, or *General* for one that fits any), a summary, photos
and files, and the procedure itself, written in one field in **Markdown**
(`backend/markdown.py`, markdown-it-py): `1.` `2.` `3.` for numbered steps,
`-` for a list, `##` for a heading (e.g. *Notes*), `**bold**`, tables; the
**?** next to the field opens a short cheat sheet of what to type and what it
gives. **Insert figure** next to it lists the procedure's saved photos;
clicking one puts `![name](/files/<id>)` in the text at the cursor, so the
photo shows there (up to the page width) on the procedure's page and its
printable sheet (photos added in the same save can be inserted after saving).
**💾 Save** next to the text (or Ctrl+S) saves and comes back to the form. A
screenshot pasted on the form (Ctrl+V) goes into the photos and into the text
at the cursor as `![screenshot_<date>_<time>](pasted:<file name>)`; on saving,
the server points it at the saved photo, `/files/<id>` (`utils.link_pasted`;
one whose photo was taken out with × is dropped). Study notes do the same
(the shared `_save_stay.html`).
**LaTeX maths**: `$2d\sin\theta = n\lambda$` within a line, `$$ … $$` on
lines of its own (`mdit-py-plugins`' dollarmath marks it, KaTeX from a CDN
draws it in the browser, `_katex.html`); a `$` followed by a space or a
digit after the closing one isn't maths, so prices stay text, and `\$` is a
plain dollar sign. Raw HTML
is shown as text and `javascript:` links aren't made, so what someone writes
can't run in a colleague's browser. The list shows every procedure you can
see, by technique, or only yours (**Mine**), with how often each was followed.

**Co-owners and visibility** work as for studies: whoever writes it is its
first co-owner and can add others; co-owners and admins can change it;
*Personal*, *Team* (the default: the co-owners' teams) or *Public*. Unlike
studies, a personal procedure stays hidden from the team's coordinators too:
it is the writer's own notes.

**Procedure followed.** The step and analysis forms have a **Procedure
followed** field offering the procedures you can see for the chosen type,
and general ones (**+ New procedure** next to it opens the form with the type
filled in). The sample page shows it on the entry's card, with a link, and
the printable record names it. On a run, it goes on every copy like the other
fields. A procedure you can't see can't be picked, but an entry keeps the one
it has when someone who can't see it edits the entry. The procedure's page
lists where it was **followed in** (entries on samples you can see).
Deleting a procedure keeps those entries, without it. The tables are
`procedures` and `procedure_owners`, and `procedure_id` on `process_steps`
and `analyses` (migration `0021`).

**Printing.** **🖨 Print / PDF** on a procedure's page lays it out for A4
(`/procedures/{id}/print`), e.g. to keep next to the machine.

**`procedure.json`.** Each procedure's folder,
`uploads/procedures/<id>-<title>/` (named when it's created and kept if it's
renamed), has its files and a `procedure.json`, written like `sample.json`:
`format` (currently 1), `written_at`, `id`, `title`, `technique`
(`{kind: "step" | "analysis", type}`, or `null` for a general one),
`summary`, `text` (the Markdown as written), `visibility`, `created_at`,
`updated_at`, `created_by`, `owners` and `files`. Which entries followed it
is in their samples' `sample.json` (`procedure` on each entry).

## Calendar: booking equipment

The **Calendar** tab (`/calendar`, `routers/calendar.py`, rules in
`backend/bookings.py`) is where people book time on the lab's equipment. It
shows a week (Monday to Sunday, 08:00–20:00), each booking a block in its
equipment's colour with who booked it and what for; bookings at the same time
on different equipment sit side by side, and your own are outlined. The
pieces of equipment above it are all ticked at first; untick one to hide its
bookings (what is ticked is what is shown, and unticking them all shows
nothing; **Show all** ticks them all again). **‹ Today ›** and the date box
move between weeks and keep the choice.

**Booking.** **+ New booking**, or a click on a free hour (with the
equipment filled in if only one is ticked), opens the form: equipment, from,
to (they can be on different days, e.g. an overnight anneal), what for, and
optionally the IDs of the samples it is for (only samples you can see).
**All day** instead books 08:00–20:00 on one day (`DAY_START`/`DAY_END` in
`models.py`, also the hours the week shows), with just the day to pick. Two
bookings on the same equipment can't overlap: the form says who already has
it and when. One may start when the other ends. Times are lab time
(Europe/Lisbon).

**Who can change it.** Anyone logged in can book and see every booking.
Only whoever booked it, the equipment's **responsible** person, or an admin
can change or cancel a booking; when one of the last two does, the booker is
told by e-mail and the activity log records it. Admins also get a **Booked
for** list on the form: they can book for someone else, or give an existing
booking to someone else. The booking is then that person's as if they had made
it (they can change it, it's among their upcoming bookings). They get an
e-mail, and the old booker is told theirs was cancelled. The sample page has a
**Bookings** row listing the bookings that name the sample, with **Book
equipment for it**.

**Equipment.** Admins keep the list under **Configurations → Equipment**
(`/admin/equipment`, `routers/equipment.py`): name, where it is,
who is responsible, colour, notes, and **Can be booked at weekends**. Without
that tick, no booking on it may take in any of a Saturday or Sunday (ending at
Saturday 00:00 is fine): the form says so. The Agilent B1500A starts without
it (migration `0028`). Equipment that has bookings can't be
deleted, only **retired**: it can't be booked any more, but its bookings stay.
The list starts (migration `0027`) with the Agilent B1500A only. It is
separate from the equipment dropdowns on the step and analysis forms:
adding equipment here doesn't change them, and the other way round.

The tables are `equipment`, `bookings` and `booking_samples` (migrations
`0027`, `0028`). Bookings aren't in `sample.json`: they are scheduling, not the
sample's history.

## Opportunities: schools, fellowships, calls

The **Opportunities** tab (`/opportunities`, `routers/opportunities.py`,
`backend/opportunities.py`) lists funded schools and courses, fellowships,
funding calls, transnational access (RIANA, ReMade@ARI, EURO-LABS…) and
conferences that people in the lab might apply to. It does not have to be
nuclear physics: anything useful to the lab goes. Soonest deadline first, then
those without one; a deadline in the next 14 days is shown in red with how many
days are left; closed ones (past the deadline, or over) are folded away at the
bottom. Filters for kind, **who it's for** and **field**, tag, and a search box:
a medical physics student picks *Students* and *Medical physics* and sees
what is for students in medical physics.

**Who it's for and its fields** are fixed lists, like the kind, and an
opportunity can have several of each (a school for students and researchers,
a call in fusion and materials); the field filter finds it under any of
them. *For*: Students, Researchers, Project leaders (PIs)
(`models.OPPORTUNITY_AUDIENCES`). *Fields*: Semiconductors, Materials,
Photonics, Accelerators, Fusion, Fission, Medical physics, Particle physics,
Computing, Research infrastructures (`models.OPPORTUNITY_FIELDS`; a new one is
a line there plus its Portuguese). Stored as comma-separated keys in
`opportunities.audience` / `opportunities.fields` (migration `0034`), shown on
each card (click one to filter by it) and in the review list. Free **tags** are
for whatever the lists miss.

**Read, starred, recommended.** Each person works through the list their own way
(`opportunity_marks`, `opportunity_recommendations`, migration `0048`; rules in `backend/opportunities.py`):

- **Views** (`?show=`): **New** (the default: open ones they haven't marked read), **Starred**, **All** (the
  closed ones are folded away at the bottom of All and Starred). The filters work in each.
- **Mark these N as read** at the bottom of New marks exactly the cards that were shown (`POST
  /opportunities/read` with their ids), so one published while reading stays new. Each card also has
  **Mark as read** / **Mark as unread** and **Star**; read ones stay under All, starred ones under Starred.
- **Recommend…** on a card: people (anyone else who uses Opportunities) and/or teams (expanded to their
  members, not the sender, nor someone it already waits for) and a note. The recipients see it pinned at the
  top of every view (**Recommended to you**, who sent it, through which team, the note) until **Got it**
  (which also marks it read), and get an e-mail (`email_utils.send_opportunity_recommendation_email`).
- The sidebar counts, next to Opportunities, the open ones the person hasn't read plus those recommended to
  them (`opportunities.badge_count`); a reviewer's amber count of what waits for review comes first.
- The weekly e-mail ignores what was read (read in the e-mail can't be marked), but starts with **Featured
  for you**: what was recommended to them since the last one (with who and the note; each once) and their
  starred ones whose deadline is in the next 14 days. Neither is filtered by their chosen fields. Starred
  ones only come along with something else: on their own they don't make an e-mail.
- The API does the same: `GET /api/v1/opportunities?status=published&show=new|starred|recommended|all`
  (each published one says `read`, `starred`, `recommended_by`), `POST /api/v1/opportunities/read` (`ids`),
  `/{id}/read`, `/{id}/star`, `/{id}/seen`, `/{id}/recommend` (`users`, `teams`, `note`).

**Where they come from.** Three ways, and all of them wait for a reviewer
(status *pending*) before they are shown:

- **Sources** the logbook reads by itself, twice a day
  (`opportunities_fetch.py`): an RSS/Atom feed, an iCal calendar, an Indico
  category (its JSON export, e.g.
  `https://indico.cern.ch/export/categ/1279.json?from=today`, which also gives
  the registration deadline where Indico has one), the **EU Funding & Tenders
  portal** (kind `eu`: its search service,
  `https://api.tech.ec.europa.eu/search-api/prod/rest/search?apiKey=SEDIA`, the
  portal's own public key, no account; each keyword is one search, quotes for
  a phrase; open and forthcoming calls, with their next deadline; a call a
  funded project runs itself (cascade funding, e.g. FuseNet's) is listed under
  its own name and page, not the project's), a **EURAXESS
  search** (kind `euraxess`: make the search on
  `euraxess.ec.europa.eu/jobs/search`, e.g. *Offer type: Funding*, and use its
  address; every page of the listing is read, one offer each: title, funder,
  country, summary, research field, and the deadline when it is a date; a
  rolling or vague one is kept in the description, and offers whose dates are
  all past are left out; the whole listing, not only the newest 50) or a web page watched for
  changes (only "the page changed", with the link: open it to see what is new;
  an error or refusal page served in its place, e.g. "403 - Disallowed by
  robots.txt" or a firewall's "Just a moment...", is not a change: it is shown
  as the source's error and the page's last fingerprint is kept).
  A source can have keywords: then only entries mentioning one of them are
  kept. Events that are over, entries older than 120 days and those past their
  deadline are left out; nothing is added twice. Admins keep the list under
  the **Sources** tab of Opportunities (`/admin/opportunities/sources`): add,
  change, pause, delete (what a source found stays), **Check now**, and the
  last error. The list starts (migration `0029`) with IAEA and ICTP (joint
  ICTP–IAEA schools) on Indico, CERN schools, the ENEN, EURO-LABS, RIANA, COST
  and LEAPS feeds, and the ReMade@ARI, EURAXESS and FCT calls pages; migration
  `0031` adds two EU Funding & Tenders searches (Euratom and research
  infrastructures; semiconductors, 2D materials, chips, advanced materials,
  microelectronics, nanotechnology), the EuroNanoLab, E-MRS and Europractice
  feeds, and the NFFA-Europe Apply, ESRF news-for-users, ILL beamtime and
  HERCULES school pages; `0032` adds CERIC-ERIC (its feed, kept to calls,
  schools and access, and its call-for-proposals page); `0043` adds **EURAXESS
  funding offers** (`/jobs/search?f[0]=offer_type:funding`, about 120 offers)
  and turns off the EURAXESS funding page watch of `0029`. All were checked by
  hand in December 2026.
  www.iaea.org can't be read by a program (it blocks them): follow it by
  newsletter.
- **Newsletters** in the logbook's mailbox (`inbox.py`, see below): each one
  becomes a pending item with its text and links. An admin reads it and
  **Makes opportunities from it**: the form opens with the newsletter beside
  it, saved once per opportunity in it; then the newsletter is dismissed.
- **People**: **+ Add an opportunity** (title, kind, organiser, link,
  application deadline, dates, where, funding, who it's for and its fields
  (tick boxes), tags, a description in
  Markdown). A reviewer's own is published straight away; anyone else's waits,
  and they see it on the page as "waiting for review" and can still change it.

**No duplicates.** Next to the form (adding, editing, or making
opportunities from a newsletter) a panel, **Already in the logbook**, follows
what is typed (`/opportunities/similar`): anything with the **same link**,
**similar titles** (most of their telling words in common), and the **latest
from the same organiser** (its words found in an opportunity's organiser,
source name or title; e.g. type "IAEA" to see the latest IAEA items, with
their status and deadline). Reviewers see the ones waiting and dismissed too;
everyone else the published ones and their own. Saving an opportunity whose
link is already here (compared without `www.`, `http`/`https`, a trailing
slash, `#…` or `utm_` parameters) is refused unless **It isn't the same one:
save it anyway** is ticked, and a source leaves out entries whose link is
already here (added by hand, or by another source).

**Tabs.** Opportunities has tabs (`opportunities/_tabs.html`) for those who review: *Published*, *Review*
(with what waits), and for admins *Sources* and *Reviewers and mail*. Everyone else sees just the list.

**Who reviews.** Admins choose under **Opportunities → Reviewers and mail**
(`/admin/opportunities/people`) who is responsible for reviewing
(`users.reviews_opportunities`). They can be anyone, admins or not; with nobody
chosen, all admins are. The responsible people see a count next to
Opportunities in the sidebar; any admin can review as well. Reviewers who
aren't admins get the review list but not the sources or that settings page.

**Reviewing.** The **Review** tab (`/admin/opportunities`) lists what is waiting: **Publish**, **Edit and publish**
(fill in the kind, deadline and funding a feed doesn't give), or **Dismiss**
(dismissed ones are kept so a source doesn't bring them back, and can be put
**Back to review**). Publishing and dismissing are in the activity log.
Fetched text is someone else's: it is kept as plain text, descriptions are
shown as Markdown with raw HTML off, newsletters as plain text, and only
http(s) links are kept.

**The weekly e-mail.** **Send me the weekly e-mail** on the page (and **Stop
it**) sets `users.opportunity_digest`. On Monday morning, everyone who asked
gets one e-mail (Portuguese and English) with what was published since the last
one, and the deadlines coming up in the next 14 days, after what is featured for
them (recommended to them, their starred ones closing soon: see above). With
nothing new nor recommended, nothing is sent.

Each person can choose what it brings: under the button, **Everything: choose
fields** opens tick boxes for the **fields** and **who it's for** (several of
each; nothing ticked = everything), kept in `users.digest_fields` /
`users.digest_audience` (migration `0035`, `POST /opportunities/digest/choice`).
An opportunity goes in someone's e-mail when one of its fields is among theirs
and it is for one of their audiences (`opportunities.wanted`); one without a
field or audience always goes. Someone with nothing new in their fields gets no
e-mail that week; the e-mail says it is filtered and where to change it.

### The logbook's mailbox

The app reads the logbook's own Gmail (`SMTP_USER`, the same app password as
`SMTP_PASSWORD`; IMAP at `IMAP_HOST`) every hour, unread mail only:

1. The **`Opportunities`** label (`IMAP_FOLDER`): newsletters, each one a
   pending item, as above.
2. The **inbox**, i.e. whatever no filter labelled. **Test e-mails** (sent by
   the logbook itself, or a subject that is or starts with the word "test",
   e.g. "Test", "[TEST] smtp"; "Testing beam time" is not one) are just marked
   read. **Everything else is forwarded to the admins**: replies to the
   logbook's e-mails, bounces, subscription confirmations, a newsletter with
   no filter yet. It goes to the admins ticked under **Opportunities → Reviewers
   and mail** (`users.forwards_mail`), or to every admin with an e-mail
   address if none is, as "Fwd: <subject>" with the original attached;
   replying answers the sender. A message is
   marked read only once it is dealt with: if the forward fails it is tried
   again next hour. Forwards are in the activity log.

The mailbox status (last read, counts, error) is at the top of the Sources
page, with **Check everything now**.

**Setting it up (once, by hand, in sample.logbook@gmail.com):**

1. Settings → *Forwarding and POP/IMAP* → **Enable IMAP**.
2. Make a label called **Opportunities**.
3. Subscribe the address to the newsletters you want (IAEA, ENEN, EURO-LABS,
   RIANA, ReMade@ARI, ICTP, CERN, EURAXESS…). Signing up needs a person: a
   confirmation link, sometimes a CAPTCHA. The confirmation e-mails arrive in
   the inbox and are forwarded to the admins, so they can click them.
4. For each newsletter, a filter (*Create a filter*, by sender) that applies
   the label **Opportunities** (and, if you like, *Skip the Inbox*).

A newsletter that arrives before its filter exists is forwarded to the admins:
that is the reminder to add the filter. These steps are also on **Opportunities →
Reviewers and mail**, under *How to add more sources*.

| Setting (`.env`) | Default | |
|---|---|---|
| `OPPORTUNITIES_FETCH` | `true` | `false` turns off reading sources and the mailbox, and the weekly e-mail (the tests do) |
| `IMAP_HOST` | `imap.gmail.com` | |
| `IMAP_FOLDER` | `Opportunities` | the label newsletters are read from |

The tables are `opportunity_sources` and `opportunities`, plus
`users.opportunity_digest` (migration `0029`) and `users.reviews_opportunities`
/ `users.forwards_mail` (migration `0030`); `0031` and `0032` add sources; `0034` adds
`opportunities.audience` and `opportunities.fields`, `0035` `users.digest_fields` / `users.digest_audience`,
`0048` the tables `opportunity_marks` and `opportunity_recommendations`. Opportunities aren't in
`sample.json`. The mailbox status is kept in memory only (it starts empty
when the app restarts).

## Access and sharing

Every logged-in user sees every sample's summary: ID, label, type,
materials, substrate, tags, which techniques were used, and the researcher. Details (description,
parameters, notes, dates and files) are visible to:

- the sample's owner (the researcher who created it),
- admins,
- users the owner has shared the sample with,
- the **coordinators** of the owner's team, who have the owner's rights (see [Teams](#teams)),
- anyone the sample's **visibility** lets in.

**Visibility** is set per sample, when it is created and at any time later,
either on the sample's *Edit* page or under *Sharing* (owner or admin): **Personal** (only the people above),
**Team** (the default: also everyone in the owner's team) or **Public** (everyone logged
in). A piece cut from a sample starts with its parent's visibility. Visibility
only decides who can *see* details; changing a sample still needs an explicit
**Edit** share (or being the owner or an admin).

### Access areas: accounts for the Calendar or Opportunities only

Each account has **areas**, the parts of the logbook it may use (`User.access`, rules in `backend/access.py`):

| Area | Covers |
|---|---|
| **Lab records** | Samples (list, search, import, add files, manage files), studies, the catalogue (substrates, bulk sets, manifestos, partners), procedures, the activity log |
| **Calendar** | Booking equipment |
| **Opportunities** | Schools, fellowships and calls (and reviewing them, for reviewers) |

Every account has all three unless someone unticks them; **admins always have all three**. Your profile,
password, API keys, Suggestions and Approvals are open to everyone. Someone with only the Calendar and/or
Opportunities (an external user, a technician who only books equipment) sees only those in the sidebar, lands
on their first area after logging in, doesn't pick **initials** (they only make sample IDs: the profile asks
for them once Lab records is given), and the booking form has no *Samples* field. Any other page shows
"Your account can't open this page" with **Ask for access**. The check is an allowlist in `require_login`:
a path that isn't one of the open pages, `/calendar…` or `/opportunities…` counts as Lab records, so a new
page is closed to limited accounts until `access.py` lists it.

**Setting them.** Admins tick an account's areas in the *Can use* column of *Configurations → Users & teams*;
a coordinator does it for their team's members on *My team* (not for an admin, nor their own). *Create new
user* (both pages) has the same boxes, all ticked; without Lab records no initials are needed. Each change is
logged (`access_changed`).

**Asking for more.** On their profile, someone missing an area ticks it (with an optional message) and sends
the request (one pending at a time: sending again updates it; *Withdraw* takes it back). Admins and the
coordinators of their team(s) are e-mailed and see it on *Approvals* (in the badge), with *Has now*, the message
and a note field; **Approve** adds the areas, **Decline** doesn't; the person is e-mailed the answer and the
note, and sees it on their profile.

**API keys** follow the areas: a key can only be given the topics of its owner's areas (samples, approvals,
studies, procedures and catalogue need Lab records; calendar the Calendar; opportunities Opportunities;
suggestions always), and this is checked on every call, so taking an area away also stops existing keys (403).

### Your profile

*Your profile* (the name at the bottom of the sidebar, `/profile`) has four cards: **Your details** (name;
initials, which can't change once you have samples; **e-mail**, which you change yourself: it has to be free
and an admin's can't be empty, logged as `user_changed`), **What you can use** (your areas and roles: admin,
coordinator, opportunity reviewer, forwarded mail; asking for more and your recent requests), **Your team**
(each team you're in, its coordinators and members, a link to *My team* for coordinators) and **Account and
settings** (change password, how many API keys you have and a link to them, the weekly opportunities e-mail
and what it brings). On the very first login of someone with Lab records it is only the name-and-initials form.

### Samples owned by a team

A sample with no known researcher, such as an old sample
[imported](#importing-samples) with `team`, can belong to a team instead of a
person. Every member of that team has the owner's rights over it (edit,
share, visibility, delete), and can give it to a researcher with the
**Researcher** field on its Edit page (that person confirms it, as usual);
it then stops belonging to the team. Its ID starts with the team's name.
Samples with neither an owner nor a team (created before logins existed)
stay open to everyone.

### Teams

A team is a group inside the lab (separate from [Projects](#projects), which
are outside collaborators). Teams are meant to run themselves with little
admin input, in three tiers:

| | Can do |
|---|---|
| **Admin** | Everything. Only admins create, rename and delete teams, appoint and remove **coordinators**, move people between teams, change sample IDs, edit entry types and dropdown lists, and make other admins. |
| **Coordinator** (of one team) | Has the **owner's rights on every sample owned by a member of their team**: view, edit, share, change visibility, delete, and hand to another member of the team (straight away, no confirmation). Sees their members' studies, even personal ones (not their personal procedures). Answers proposals and access requests (below). On the **My team** page: adds people who have no team, removes members (not coordinators), creates accounts for new members (they join the team and get the usual welcome email; or, without an email, an account for someone who has left, see below) and resets members' passwords. |
| **Member** | Their own samples, anything shared with them, what a sample's visibility shows them, and *proposing* entries on teammates' samples. |

Admins manage teams under *Configurations → Users & teams*. When an admin creates an account
(*Create new user*), they pick its **Team** and the new person is in it straight away (preselected when
there is only one team; *— no team —* leaves them without one). **Send a message** (Configurations → Users & teams) emails everyone, one team's
members or one person, each with their own copy; it needs email configured. People normally belong to
one team; the data model allows several, and a coordinator's rights apply to
each team they coordinate. Management actions (deleting or handing over
samples, sharing, approvals, accounts, team changes) are recorded in the
**Activity log**, which admins see in full and a team's coordinators see for
their own members. Ordinary editing isn't logged.

**People who have left.** Leave *Email* empty when creating an account (admins or coordinators, `accounts.py`) to
make one for someone who has left but still has samples: it needs their full name and **initials** (the form has an
*Initials* field; with an email it's optional and the person picks them on first login). No password is shown or sent,
the stored one is random, so nobody logs in to it. An admin, or a coordinator for their own team, then gives them
samples on each sample's *Edit* page (straight away, no confirmation), and Import can name them as `owner` by username.
Proposals and access requests on their samples go to the team's coordinators, as for an owner who is away. If they
come back, resetting their password shows a temporary one on screen. An admin account needs an email.

### What a share gives

Sharing a sample with **View** gives everything on it: parameters, notes,
dates and files of all its steps and analyses, not only the list of steps.
**Edit** adds the ability to add and change steps, analyses and files. Neither
lets the person delete the sample or manage its sharing.

Owners share from the **Sharing** panel on a sample's page, or select
several samples in the search results on the **Samples** page and share them at once (the same tick
boxes as the Manifesto; ticked samples you don't own are skipped). Each share
is **View** (read details and download files) or **Edit** (also add and
change steps, analyses and files). Only the owner, an admin or a coordinator
of the owner's team can delete a sample or change who it's shared with. Samples without an owner are open to
everyone; admins can assign an owner from the sample's Edit form.

### Proposing entries on a teammate's sample

Anyone in the owner's team can **propose** a process step or analysis on the
owner's sample (the *Propose* buttons on its page), even without view or edit
access. The proposal stays out of the timeline, exports, search and the
inherited history of pieces until it is approved, and the owner is emailed.
The author sees and can change or withdraw their own proposal meanwhile.

- The **owner** approves or declines it from the *Approvals* page, or on the
  sample; so can a **coordinator** of the owner's team (and admins), at any
  time, so a sample whose owner is away isn't stuck. Declining deletes the
  proposal and its files and tells the author.
- Approving puts the entry on the timeline (by its date, or last) and emails
  the author.

### Requesting access

On a sample you can't see or edit, **Request access** asks the owner for
*See the details* or *Edit*, with an optional message. The owner is emailed
and answers on the *Approvals* page; approving creates the share (View or
Edit) and the requester is told. A coordinator of the owner's team (or an
admin) can answer too. Requesters can withdraw a pending request. The sidebar shows
how many things are waiting for you.

### Who performed a step or analysis

**Performed by** on a step or analysis is a list of users (you by default),
plus **Someone else** to type a name for someone without an account; pick
them from the list later, once they have one. A user chosen here can see and
edit that entry (parameters, notes, date, photos and files) even without
access to the rest of the sample, and gets an email saying so. Adding,
deleting and reordering entries still needs edit access to the sample.

### Assigning a sample to someone else

A sample can be given to another researcher in three places:

- the **Researcher** field on the New Sample form. The sample then gets
  their initials (e.g. `BOB-2026-004`);
- the **Researcher** field on the Edit form, for the sample's owner (e.g.
  give the original to whoever does the deposition and keep the pieces);
- the **Researcher** column on the cut form, per piece.

When an admin assigns it, it goes straight to them. Otherwise the new owner
has to confirm it:

- They get an email with links to the samples (if SMTP is set up and they
  have an email address). It waits for them on the **Approvals** page
  (counted in its sidebar badge) and in a list at the top of the Samples
  page; whoever assigned it sees it on Approvals under *Waiting for someone
  else*.
- Until they answer, the sample shows "awaiting confirmation" and whoever
  assigned it has edit access, which they keep afterwards.
- On Approvals or the sample's page they can **Accept** it, or **Decline** it, which
  gives it back to whoever assigned it, by email too. The ID never changes.

## The API

A JSON API at `/api/v1` (`routers/api.py`) lets a program (an AI assistant
preparing an import, a script) work with the logbook in someone's name.
Anyone with an account can have keys; what a key may do is **the smaller of
two things**, as with GitHub's fine-grained tokens: the **scopes** ticked when
it was made, and what its owner can do on the pages right now.

**Keys are personal.** Each person makes their own under **Your profile → API keys**
(`/profile/api-keys`, `routers/api_keys.py`, `profile/api_keys.html`): a name
(what it is for), an expiry date if wanted, **what it may touch** (per topic:
None / Read / Write, with "Read everything" and "Everything I can do" to fill
the table in) and **This key can delete** (off by default). The key (`lbk_…`)
is shown **once**; only its SHA-256 is stored (`api_keys` table, migration
`0033`; scopes and `can_delete` since `0038`, which gave every key made before
all topics and deleting, as admins' keys could do everything). Nobody else sees
a person's keys, their names or starts. Making and revoking a key are in the
activity log. The page also offers **Download AGENTS-API.md** (below).

**Admins** see under **Configurations → API keys** (`/admin/api-keys`) who
has working keys: how many, whether any can write, reach Administration or
delete, and when one was last used, but not the keys' names or starts. **Revoke
all** takes all of one person's keys away (someone leaving, a key that may have
leaked); logged.

**Scopes** (`backend/api_keys.TOPICS`). Write includes read; deleting also
needs the delete tick.

| Topic | |
|---|---|
| `samples` | samples, their steps, analyses, devices and files, import and update, manifestos, shares and hand-overs, as the pages allow |
| `approvals` | the entries and access requests waiting for you |
| `studies` | studies, their samples, notes, references and files |
| `procedures` | procedures and their files |
| `calendar` | equipment bookings (the equipment list to read) |
| `catalogue` | substrates, bulk sets, partners, step and analysis types and dropdown lists to read |
| `opportunities` | read, add; publish, dismiss and restore for reviewers |
| `suggestions` | your suggestions (an admin: the inbox) |
| `profile` | your name and initials, asking for more of the logbook (not your e-mail or password: a key must never become a login) |
| `team` | **coordinators only**: your team's members, accounts, access and passwords; a key made before this topic existed doesn't have it |
| `admin` | **admins only**: people and teams, types, dropdown lists, equipment, opportunity sources and people, the activity log, CSV exports, new IDs, any sample's owner, a suggestion's status |

**How a request is let in** (`backend/api_keys.py`): `require_api_key` is set
on every API router, so no route can be left open: the key is sent with each
request as `Authorization: Bearer lbk_…`; without a key, or with one that is
unknown, revoked or expired, the answer is `401`. Then each route names the
scope it needs, `scope(topic, level, delete)` (exactly one per route;
`tests/test_api.py` checks): `403` if the key lacks it, and the `admin` topic
also answers `403` as soon as the owner is no longer an admin (their key's
other topics go on, with their own rights). Last, each route checks the
owner's rights as its page does (`auth.load_sample` with view / edit / owner,
`can_edit_entry`, `can_decide`, `studies.load_study`, `procedures.load_procedure`,
`bookings.can_change`, reviewers for opportunities…): `403` again if the page
would refuse. Admins pass every one of those, so an admin's key with every
topic does everything an admin does. A file's routes (`/files/{id}…`) need the
topic of what the file hangs off. `GET /api/v1/me` says whose key it is, its
`scopes` and `can_delete`. The browser session counts for nothing on the API,
and a key never logs anyone into the pages. Serve the site over HTTPS if the
API is used from outside the lab network: the key travels in a header.

**AGENTS-API.md** (`GET /profile/api-keys/AGENTS-API.md`, the old `AGENTS.md` there
redirects; `backend/api_guide.py`; not the import's `AGENTS-IMPORT.md`):
instructions for an AI assistant using the API with the person's key: keep it
in `LOGBOOK_API_KEY` and never in a file, how requests and errors work, ask
before deleting, use the import for many samples, ask `/samples?include=…` rather
than reading every record, then **every route** the
person could give a key, by topic, with its level, its docstring and its fields:
which are needed, their defaults, and the values those with fixed choices take
(`VALUES`). It is read off the routers themselves, so it never falls behind; only
routes that read their form by hand have their fields written in `FORM_FIELDS`
(a test checks none is missing). It also says to send forms, never a JSON body
(422, or nothing changed). `GET /api/v1/guide` gives the same file to any working
key, and the file says so, so that an assistant can bring its copy up to date.

**What it does.** What the pages do, split by topic
(`routers/api.py` and `api_entries`, `api_samples`, `api_files`,
`api_catalogue`, `api_people`, `api_mine`, each sharing the pages' own code), within the
key's scopes and its owner's rights. Actions the
pages log go in the activity log, with "API key “name”" in the details; so do
deletions, renames and changes to people or permissions that the pages don't
log (files, entries, devices, substrates, partners, procedures and their
co-owners, types, opportunity sources); e-mails are sent as from the pages.
Inputs are form fields, people are given by id or username, and errors are
`400` (bad input), `401` (no working key), `403` (not this key, or not this
person), `404`, `409` (a clash, a duplicate, something in use) or `422` (a needed field
missing, or a JSON body sent instead of a form). The table
lists the routes; which scope and fields each takes is in AGENTS-API.md.

| Request | |
|---|---|
| `GET /api/v1/guide` | AGENTS-API.md as it is now, for the key's owner (any key) |
| `GET /api/v1/me` | whose key it is, its `scopes` and `can_delete`, and its owner's `areas` |
| `GET /api/v1/samples?q=&material=&investigator=&sample_type=&technique=&tag=&study=&include=` | samples found as when searching on the Samples page, among all samples (as there, what is inside a sample you can't see isn't searched; `q`: words anywhere; the rest exact, any case; `study`: its id). `include=analyses,studies` adds to each sample its analyses (`id`, `type`, `performed_at`, `device`, `inherited_from`: the sample a piece inherited it from; planned and unapproved ones left out) and the studies it is in that you can see: what every sample went through in one request |
| `GET /api/v1/samples/options` | the values those filters can take (researchers, materials, techniques, tags, studies) |
| `GET /api/v1/samples/{id}` | the sample's whole record: the same document as its `sample.json`, except that `studies` lists only the studies you can see. A piece's `timeline` has only its own entries (what it inherits is in the record of the sample in `cut_from`) |
| `GET /api/v1/manifesto?ids=1&ids=2&title=` | the link to the manifesto of those samples, to open and print (the browser lays it out) |
| `GET /api/v1/import/guide` | the `AGENTS-IMPORT.md` (the format, with this logbook's names) |
| `POST /api/v1/import/check` | files as `files` (multipart; `.json` or `.zip`), `update` (default true), `new`: a dry run, nothing saved; the report (samples and IDs, changes with their ids, errors, warnings) and a `token` |
| `POST /api/v1/import/{token}` | imports a checked upload; `change` = ids of the changes to make to samples already here; the token works only for the person who checked it, once, for a day |
| `GET /api/v1/approvals` | proposed entries, access requests and (`area_requests`) requests for access areas waiting |
| `POST /api/v1/approvals/entries/{step\|analysis}/{id}/approve` · `/reject` | |
| `POST /api/v1/approvals/requests/{id}/approve` · `/deny` | |
| `POST /api/v1/approvals/access/{id}/approve` · `/deny` | a request for access areas; `note` shown to the person; logged |
| `GET /api/v1/opportunities?status=pending` | the review queue (or `published`, `dismissed`) |
| `POST /api/v1/opportunities` | add one, as on the page: `title` (needed), `url`, `kind`, `organiser`, `deadline` / `starts_on` / `ends_on` (YYYY-MM-DD), `location`, `funding`, `description` (Markdown), `audience` and `fields` (comma-separated keys), `tags`; a reviewer's is published at once unless `publish=false`, anyone else's waits for review; a link already here is refused (409) unless `duplicate_ok=true` |
| `POST /api/v1/opportunities/{id}/publish` · `/dismiss` | a newsletter isn't published as it is |
| `POST /api/v1/opportunities/{id}` | change what is sent, as on the form: `title`, `url`, `kind`, `organiser`, `deadline` / `starts_on` / `ends_on`, `location`, `funding`, `description`, `audience` / `fields` (comma-separated keys, e.g. `students` / `medical_physics,fission`; an unknown key is refused), `tags`; each one sent replaces what was there (empty clears), what isn't sent stays; a link another one has is refused (409) unless `duplicate_ok=true` |
| `GET /api/v1/opportunity-sources` | where the logbook looks for opportunities: each source's kind, address, keywords, `active`, last check and error, and how many it found were published |
| `POST /api/v1/opportunity-sources/{id}` | `active=false` turns a source off (no longer checked; what it found stays), `active=true` back on; logged |
| `GET /api/v1/lists` | every dropdown list: the fields that use it, its values with `used` (how many entries, or samples for film material), place and method |
| `POST /api/v1/lists/{list}/rename` | `value`, `new`: renamed everywhere, or merged into `new` if the list has it (any case); returns `merged` and how many `entries` changed; logged |
| `POST /api/v1/lists/{list}/remove` | `value`: taken off the list, only if nothing uses it (400 otherwise); logged |
| `GET /api/v1/users` · `/teams` | everyone with their initials and teams; the teams with members, coordinators and the ID prefix of samples they own. Elsewhere a person is given by id or username, a team by id or name |
| `GET /api/v1/samples/{id}/access` | owner (person or team), visibility, shares |
| `POST /api/v1/samples/{id}/owner` | `user` or `team`: hands the sample over as the page does: an admin's at once, an owner's waits for the new owner to confirm (`waiting_for_confirmation`), a coordinator's (to someone in their team) at once; admins only: to a team, `pieces=true` the pieces cut from it too, `recode=true` also a new ID under the new owner's initials or the team's prefix, same year (pieces follow; the old ID stays reserved); logged |
| `POST /api/v1/samples/{id}/recode` | `code` (ABC-2026-012) or `prefix` (the next free number under it, in the sample's year); not a piece on its own; the owner is e-mailed as from the page |
| `POST /api/v1/samples/{id}/visibility` | `personal`, `team` or `public` |
| `POST /api/v1/samples/{id}/shares` · `/shares/{user}/delete` | share with `user`, `access` view or edit; stop sharing |
| `GET /api/v1/activity?action=&target=&actor=&since=&until=&limit=` | the activity log, newest first (`target`: text in it, e.g. a sample ID; dates YYYY-MM-DD; at most 1000) |
| `GET /api/v1/studies` · `/studies/{id}` | every study in short; one study's whole record (its `study.json`) |
| `POST /api/v1/studies` · `/studies/{id}` · `/studies/{id}/delete` | create (`title`, `description`, `repo_url`, `visibility`, `status`, `owners`: none = the key's owner, who is always one unless an admin); change what is sent; delete with `confirm=<its id>` |
| `POST /api/v1/studies/{id}/samples` · `/samples/{sample id}/delete` | add samples (`samples`: ids or IDs, comma-separated; reports those already in or not found); take one out |
| `POST /api/v1/studies/{id}/owners` · `/owners/{user}/delete` | add a co-owner; remove one (never the last) |
| `POST /api/v1/studies/{id}/notes` · `/notes/{note id}` · `/notes/{note id}/delete` | a note (`noted_on`, `title`, `text` in Markdown, `about`: `sample:<id>` / `step:<id>` / `analysis:<id>` / `reference:<id>`, files as `photos` / `files`, a photo shown where the text has `![alt](pasted:<file name>)`); change what is sent and add files; delete |

**Your profile and your team.** `routers/api_mine.py`.

| Request | |
|---|---|
| `GET /api/v1/profile` | the key owner's account, areas and latest access requests |
| `POST /api/v1/profile` | `name`, `initials` (409 once they have samples); e-mail and password only on the pages |
| `POST /api/v1/profile/access-request` · `/{id}/withdraw` | ask for `areas` with a `message`; withdraw it |
| `GET /api/v1/my-teams` | the teams the key's owner coordinates, and the people without a team |
| `POST /api/v1/my-teams/{team}/members` · `/members/{user}/delete` | add `user` (409 if already in a team); take out a member (not a coordinator) |
| `POST /api/v1/my-teams/{team}/users` | a new account in the team: `username`, `name`, `email`, `initials`, `areas` |
| `POST /api/v1/my-teams/{team}/members/{user}/access` · `/reset-password` | set their `areas`; a new temporary password (not a coordinator's, an admin's or your own) |

**What the pages' helpers do.**

| Request | |
|---|---|
| `POST /api/v1/samples/{id}/request-access` | ask its owner for `level` view / edit, with a `message`; e-mailed; 409 if you have it |
| `POST /api/v1/samples/{id}/update/check` · `/update/{token}` | compare one chosen sample with a file of it, whatever ID or label the file has; then make the ticked `change` ids |
| `GET /api/v1/deposition-rate?machine=&target=&atmosphere=&gas_flow=&power=` | the last known rate with those conditions |
| `GET /api/v1/bulk-sets/find?dopant=&orientation=&thickness_um=&written=` | the sets a piece you can't place could be from, and why |
| `POST /api/v1/bulk-sets/{id}/found` · `/bulk-sets/find/new` | record it as a piece of that set; or, if none fits, as a tagged bulk sample of the team |
| `GET /api/v1/storage-places/{id}` | what is kept in a place and its boxes, as its box sheet |
| `GET /api/v1/opportunities/similar?title=&organiser=&url=&exclude=` | what is already here that a new one may repeat |
| `GET /api/v1/digest` · `POST` | your weekly e-mail: `on`, `fields`, `audience` |

**Timeline entries.** `routers/api_entries.py`: saved through the entry form's own code (`entry_forms.save_entry`), so runs, inheritance, positions, layers and dropdown spellings behave as on the pages.

| Request | |
|---|---|
| `GET /api/v1/steps/{id}`, `GET /api/v1/analyses/{id}` | one entry, as in `sample.json`: type, date, position, parameters, notes, performer, place, procedure, device / layer, planned, status, `run` (its copies on other samples), `files` |
| `POST /api/v1/samples/{id}/steps`, `…/analyses` | add one, through the entry form's own code: `type` (id or name), `date`, `parameters` (a JSON object, checked as on Import; unknown keys kept, with `warnings`), `notes`, `location`, `performer` (id or username) or `performed_by` (a name), `procedure_id`, `planned`, `device` (analysis), `layer_on` / `layer_partial` (Deposition), `also_on` (sample ids: a run), `photos` / `files` (on every copy). Cut and Devices made: see `/cut`, `/devices` |
| `POST /api/v1/steps/{id}`, `POST /api/v1/analyses/{id}` | edit what's sent (`parameters` replaces them all); `apply_to_run` writes it on the run's other copies too; `also_on` adds it to more samples; files go on this copy |
| `POST /api/v1/steps/{id}/done`, `…/analyses/{id}/done` | Mark as done a planned entry (`date`, `apply_to_run`); 409 if not planned |
| `POST /api/v1/analyses/{id}/duplicate` | a new analysis like it on `samples` (ids), a run of its own, without its date, notes, device or files |
| `POST /api/v1/steps/{id}/delete`, `…/analyses/{id}/delete` | from its sample only (the run's other copies stay); files to the trash unless shared; a Devices made step takes its devices; a Cut with pieces: 409; logged |
| `POST /api/v1/samples/{id}/timeline` | `order` = `step:12,analysis:5,…`, each of its own entries once; returns the order |
| `POST /api/v1/samples/{id}/timeline/sort-by-date` | dated entries by date, undated ones keep their places |

**Samples, cuts and devices.** `routers/api_samples.py`, sharing the New Sample, Edit, Cut and devices code (`samples.add_sample`, `set_fields`, `cut_into_pieces`, `devices.add_devices`).

| Request | |
|---|---|
| `POST /api/v1/samples` | a new sample, as the New Sample form, with the next ID (the owner's initials; a project's code; a team's prefix): `sample_type` (thin_film / bulk / project), `label`, `description`, `film_material` (spelled as in its list), `substrate` (library id or name), `substrate_dimensions`, `project` (id or code; project samples need a `description`), `external_id`, `tags` (comma-separated), `is_reference`, `owner` (id or username; default the key's owner; someone else's waits for them to confirm unless an admin makes it) or `team` (admins, and the team's members), `visibility` |
| `POST /api/v1/samples/{id}` | edit, only the fields sent (empty clears; not owner/team, see `/owner`): `tags` replaces the list, `add_tags` / `remove_tags` (any case); checked as the Edit page, except when only `visibility` / `is_reference` are sent; a visibility change is logged; a `note` if a type change leaves the ID's prefix out of step (see `/recode`) |
| `POST /api/v1/samples/{id}/cut` | a Cut step and its pieces: `piece_labels`, `piece_dimensions`, `piece_owners` (repeated, in step), or `count` unlabelled pieces (≤ 50); `keep_reference` with `reference_label` / `_dimensions` / `_owner`; `method`, `location`, `notes`, `performed_at`, `cut_by`. Codes go on from the parent's (-A, -B…, -1, -2… under a piece, -REF) |
| `POST /api/v1/samples/{id}/devices` | "Process done: make devices": a Devices made step and `labels` (comma-separated; ones it has are skipped) or `count` (D-numbers on from the highest); `performed_at`, `notes` |
| `POST /api/v1/samples/{id}/devices/{device_id}/delete` | delete a device (its analyses stay, untied); logged |
| `GET /api/v1/handovers` | samples given to the key's owner and waiting for them to confirm, with who gave them |
| `POST /api/v1/samples/{id}/confirm` | `accept=true` keeps it; `false` sends it back to the giver (e-mailed; logged); 409 unless it's waiting for the key's owner |

**Files and studies.** `routers/api_files.py`. Uploading to a sample or entry is `POST /api/v1/samples/{id}/files`, above.

| Request | |
|---|---|
| `GET /api/v1/samples/{id}/files` | the sample's own files by entry (sample, then steps/analyses in timeline order): id, name, size, photo or file, mime type, sha256, who/when uploaded, url, `extra_copy` (as Manage files flags it); `only=step:<id>` for one entry's |
| `POST /api/v1/samples/{id}/files/delete` | `ids` (repeated): delete several of its files (to the trash unless shared); 400 if one isn't the sample's; logged |
| `POST /api/v1/samples/{id}/files/move` | `ids`, `to` (`sample`, `step:<id>`, `analysis:<id>`): move them to another of its entries, on disk too; a shared copy already there is dropped |
| `GET /api/v1/files/{id}` | the file, with its type and original name |
| `GET /api/v1/files/{id}/thumb` | its JPEG thumbnail (made if missing), or the file if none can be made |
| `POST /api/v1/files/{id}/delete` | delete any file, as the pages do; logged |
| `POST /api/v1/files/{id}/rename` | `name` (the extension is kept if left out); renamed on disk unless shared; logged |
| `POST /api/v1/attach` | as Add files: `entries` (`step:<id>` / `analysis:<id>`, repeated or comma-separated), `files` / `photos`; stored once and shared; entries that already have it are skipped (`already_there`) |
| `GET /api/v1/studies/{id}/files` | the study's own files (not its notes' or references') |
| `POST /api/v1/studies/{id}/files` | `files` / `photos`: added to the study |
| `POST /api/v1/studies/{id}/files/{file_id}/delete` | delete one of the study's files; logged |
| `POST /api/v1/studies/{id}/references` | `link` (a DOI, looked up at doi.org, or a URL), `title`, `note`, `published`, `files`; a `warning` if the lookup failed |
| `POST /api/v1/studies/{id}/references/{ref_id}` | change only what's sent (`link`, `title`, `authors`, `journal`, `year`, `note`, `published`; empty clears), add `files`; a new DOI fills what's empty |
| `POST /api/v1/studies/{id}/references/{ref_id}/delete` | delete it and its files (notes about it stay); logged |
| `POST /api/v1/studies/{id}/notes/{note_id}/move` | `direction` `up` / `down`; returns the notes' new order |

**Bulk sets and membranes.** `routers/api_bulk_sets.py`, with `backend/bulk_sets.py` and `backend/membranes.py` as the pages.

| Request | |
|---|---|
| `GET /api/v1/bulk-sets` | the sets (boxes): code, `substrate` (the library kind), material, team, pieces it came with, in the box (catalogue) |
| `GET /api/v1/bulk-sets/{id}` | one set as its `bulk_set.json`: details, files, its pieces and their owners (catalogue) |
| `POST /api/v1/bulk-sets` | `code`, `initial_count` (needed), `substrate` (the library kind it holds: name or id), `material` (exactly what is in it; default the substrate's), `team` (name or id), `orientation`, `thickness_um`, `polishing`, `size`, `supplier`, `batch_no`, `place` (where the box is: id or label from the list; empty: none), `storage_note` (where in it; `storage` also accepted), `missing_count`, `count_known` (false: shown "of ?"), `received_on`, `notes`, `files` (catalogue write) |
| `POST /api/v1/bulk-sets/{id}` | change what's sent; its team, whoever added it, or an admin (catalogue write) |
| `POST /api/v1/bulk-sets/{id}/delete` | with its files; 409 while a piece is in the logbook (catalogue write + delete) |
| `POST /api/v1/bulk-sets/{id}/take` | `count` unused pieces and/or `returned` (IDs of used pieces back in the box), for `owner` (id, username, or `team`; default you), `as` `bulk` (default: bulk samples `<code>-<n>`) or `film` (thin-film samples with the owner's usual ID, on the box's substrate); the set's team and admins (samples write) |
| `POST /api/v1/bulk-sets/{id}/link` | link a bulk sample already in the logbook as one of the set's pieces, keeping its ID: `sample` (ID or id), `piece` (default the lowest free); the set's team and admins, who can edit the sample (samples write) |
| `POST /api/v1/samples/{id}/unlink` | undo a link (only linked samples, not pieces taken out of the box) (samples write) |
| `GET /api/v1/storage-places` | the places samples are kept in, each followed by its boxes: id, name, parent_id, `label` (*Room 2.14 › Box A*) (catalogue) |
| `POST /api/v1/storage-places` | `name`, `parent` (id or name, for a box or drawer in it) (catalogue write) |
| `POST /api/v1/samples/{id}/place` | where a loose sample is kept: `place` (id or label; empty: not known); a sample on a manifesto leaves it (`left_manifesto`) (samples write) |
| `POST /api/v1/storage-places/{id}` | rename it: `name` (catalogue write) |
| `POST /api/v1/storage-places/{id}/delete` | one nothing is kept in; 409 otherwise (catalogue write + delete) |
| `GET /api/v1/manifestos` | the manifestos: title, `storage` (where kept, as a label), `place_id`, how many samples, `printed_at`, `status` (`not_printed`, `up_to_date`, `changed`: only the title, `outdated`: print it again); `place` (id or label): only those kept there or in its boxes (catalogue) |
| `GET /api/v1/manifestos/{id}` | one, with its samples in order (`sample_list`; those you can't see only counted) (catalogue) |
| `POST /api/v1/manifestos` | `samples` (ids, repeated, in order), `place` (needed: id or label, `>` for `›` is fine), `title`, `notes`, `printed` (its paper is printed already); samples in another manifesto: 409 listing them, unless `move` (catalogue write) |
| `POST /api/v1/manifestos/{id}` | change what's sent; `samples` replaces the list; `printed` when printed again; a new title marks it `changed` (catalogue write) |
| `POST /api/v1/manifestos/{id}/delete` | whoever made it, or an admin (catalogue write + delete) |
| `POST /api/v1/samples/{id}/put-back` | put a piece back in its box: `result` `deleted` (nothing recorded on it; the key needs delete) or `kept` (samples write) |
| `POST /api/v1/samples/{id}/membranes` | an Add membranes step: `sources` `"ID:count, …"`, `parameters` JSON (`method`, `thickness` nm), `performed_at`, `notes`, `location`, `performer` (samples write) |
| `POST /api/v1/samples/{id}/membranes/{step_id}` | change one (all fields replaced); delete it as any step (samples write) |

**Catalogue, calendar, procedures, suggestions.** `routers/api_catalogue.py`.

| Request | |
|---|---|
| `GET /api/v1/substrates` | the substrate library, with how many samples use each |
| `GET /api/v1/substrates/{id}` | one substrate, with its samples' IDs and its files |
| `POST /api/v1/substrates` | `name`, `material` (both needed), `orientation`, `thickness_um`, `polishing` (single / double / none), `size`, `supplier`, `batch_no`, `notes`, `files` |
| `POST /api/v1/substrates/{id}` | change what's sent (empty clears), add `files` |
| `POST /api/v1/substrates/{id}/delete` | with its files; 409 while a sample uses it; logged |
| `GET /api/v1/projects` | partners (collaboration projects), with how many samples come from each |
| `GET /api/v1/projects/{id}` | one, with its samples and whether its code is fixed |
| `POST /api/v1/projects` | `name`, `code` (2–6 letters or digits; 409 if someone's initials or taken), `institution`, `country`, `contact_name`, `contact_email`, `notes` |
| `POST /api/v1/projects/{id}` | change what's sent; the code is fixed once a sample uses it (409) |
| `POST /api/v1/projects/{id}/delete` | 409 while a sample comes from it; logged |
| `GET /api/v1/equipment` | the bookable equipment, retired too, with booking counts |
| `POST /api/v1/equipment` | `name`, `location`, `notes`, `colour` (#rrggbb; default the next), `responsible`, `active`, `weekends` (default true); 409 if the name is taken; logged |
| `POST /api/v1/equipment/{id}` | change what's sent (`active=false` retires it); logged |
| `POST /api/v1/equipment/{id}/delete` | only if never booked (else 409: retire it); logged |
| `GET /api/v1/bookings` | bookings overlapping `start`–`end` (YYYY-MM-DD[THH:MM]; default a week from today), by `equipment` (repeat; id or name) and `user` |
| `GET /api/v1/bookings/{id}` | one booking |
| `POST /api/v1/bookings` | `equipment`, `start` + `end` or `day` (all day, 08–20), `purpose`, `samples`, `user` (admins only; default the key's owner); clash 409, weekends 400; for someone else: logged and e-mailed |
| `POST /api/v1/bookings/{id}` | change what's sent (`user` gives it to someone else); logged and e-mailed as on the page |
| `POST /api/v1/bookings/{id}/delete` | cancel; logged and e-mailed if someone else's |
| `GET /api/v1/procedures` | all procedures: technique, visibility, co-owners |
| `GET /api/v1/procedures/{id}` | its text (Markdown), files and the entries that followed it |
| `POST /api/v1/procedures` | `title`, `summary`, `text` (`pasted:<photo name>` links), `technique` (`step:` / `analysis:<type id>`), `visibility`, `owners` (default the key's owner, always one unless an admin), `photos`, `files` |
| `POST /api/v1/procedures/{id}` | change what's sent, add files; a visibility change is logged |
| `POST /api/v1/procedures/{id}/delete` | needs `confirm=<id>`; entries keep everything but the link; logged |
| `POST /api/v1/procedures/{id}/owners` | add a co-owner `user`; logged |
| `POST /api/v1/procedures/{id}/owners/{user}/delete` | remove one (one must stay); logged |
| `GET /api/v1/procedures/{id}/files` | its files |
| `POST /api/v1/procedures/{id}/files` | add `files` / `photos` |
| `POST /api/v1/procedures/{id}/files/{file_id}/delete` | delete one |
| `GET /api/v1/suggestions` | the inbox: `status` open (default) / solved / all, with counts |
| `GET /api/v1/suggestions/{id}` | one with its replies |
| `POST /api/v1/suggestions` | `text`, `kind` (idea / problem / question), `page` |
| `POST /api/v1/suggestions/{id}/reply` | `text`, as the key's owner (an admin, or the suggestion's author) |
| `POST /api/v1/suggestions/{id}/status` | `solved` true / false |

**People, teams, entry types, opportunities and exports.** `routers/api_people.py`.

| Request | |
|---|---|
| `GET /api/v1/users/{user}` | one account (id or username): initials, e-mail, admin, teams, reviewer and mail flags, `areas` |
| `POST /api/v1/users/{user}/access` | `areas`: comma-separated `lab`, `calendar`, `opportunities` (empty: none); logged |
| `POST /api/v1/users` | `username`, `name`, `email`, `initials`, `is_admin`, `team`, `areas` (default all): a temporary password e-mailed, or returned as `temporary_password` when mail isn't set up; without `email`, an account for someone who has left (name and initials needed); 409 if taken; logged |
| `POST /api/v1/users/{user}/profile` | `name`, `initials`, `email`, only what's sent; logged |
| `POST /api/v1/users/{user}/admin` | `admin` true / false (not your own); logged |
| `POST /api/v1/users/{user}/reset-password` | a new temporary password, e-mailed or returned; logged |
| `POST /api/v1/users/{user}/delete` | `confirm=<username>`; their samples stay, without an owner; logged |
| `POST /api/v1/messages` | `to` (`all`, `team:<id or name>`, or a user), `subject`, `body`; 400 without mail |
| `POST /api/v1/teams` | `name`; 409 if taken; logged |
| `POST /api/v1/teams/{team}/rename` | `name`; logged |
| `POST /api/v1/teams/{team}/delete` | its members stay; logged |
| `POST /api/v1/teams/{team}/members` | `user`, `coordinator`; logged |
| `POST /api/v1/teams/{team}/members/{user}/coordinator` | `coordinator` true / false; logged |
| `POST /api/v1/teams/{team}/members/{user}/delete` | out of the team; logged |
| `GET /api/v1/types` | step and analysis types with their `parameter_schema` and how many entries use each |
| `POST /api/v1/types/{step or analysis}` | `name`, `description`, `parameter_schema` (JSON, checked), `default_location`; an Equipment field added as on the page |
| `POST /api/v1/types/{kind}/{id}` | edit what's sent; a rename is logged |
| `POST /api/v1/types/{kind}/{id}/delete` | 409 while entries use it; logged |
| `POST /api/v1/opportunities/{id}/delete` | added by hand: deleted; found by a source or the mailbox: kept dismissed; logged |
| `POST /api/v1/opportunities/{id}/restore` | back to the review queue |
| `POST /api/v1/opportunity-sources` | `name`, `url`, `kind`, `keywords`, `active` |
| `POST /api/v1/opportunity-sources/{id}/edit` | the same fields, only what's sent |
| `POST /api/v1/opportunity-sources/{id}/delete` | what it found stays; logged |
| `POST /api/v1/opportunity-sources/{id}/check` | check it now: `added`, `error` |
| `POST /api/v1/opportunity-sources/all/check` | the mailbox and every active source |
| `GET /api/v1/opportunity-people`, `POST` | reviewers and who gets forwarded mail (`reviewers`, `forward_mail`, comma-separated; what isn't sent stays); logged |
| `GET /api/v1/export/full.csv` | the whole database, as Configurations' export |
| `GET /api/v1/export/search.csv` | the filters of `GET /api/v1/samples`, as the Samples page's CSV |

For example, with the key in an environment variable:

```bash
export LOGBOOK_API_KEY=lbk_…
curl -H "Authorization: Bearer $LOGBOOK_API_KEY" "$BASE_URL/api/v1/samples?q=terbium"
curl -H "Authorization: Bearer $LOGBOOK_API_KEY" -F files=@samples.zip "$BASE_URL/api/v1/import/check"
```

## Suggestions

Everyone has a **💡 Suggestions** tab to send an idea, problem or question;
it records which page they came from. For admins the same item opens the
**Inbox** (`/admin/suggestions`; badge = open suggestions), with a second tab, *Your suggestions*, to send
their own (`suggestions/_tabs.html`). In the Inbox they filter by open/solved, reply, and
mark suggestions solved or reopen them. Each suggestion is a thread: the
author sees replies on their Suggestions page (with a badge for unread
replies) and can answer back.

## Language and dark mode

The **PT / EN** switch at the bottom of the sidebar picks the language; on a
first visit it follows the browser, and Portuguese if the browser asks for
neither. The ☾ / ☀ button switches dark mode (it starts from the system
setting and is remembered per browser). In light mode the page says
`color-scheme: only light`, and the printable pages always do, so a browser's
own automatic dark mode (Chrome/Edge can force one) doesn't half-darken them.
Emails are sent in both languages, Portuguese first.

Templates and messages are written in English and wrapped in `_()` (Jinja)
or `t(request, …)` (Python); the Portuguese is in `backend/translations/`,
one module per area, merged into one dictionary (see `backend/i18n.py`). Text
without an entry shows in English. Technical terms and metadata stay in
English in both languages: sample types, step/analysis types and techniques,
dropdown values (machines, Furnace/RTA, XRD modes, …), units and polishing.
Parameter labels (Method, Duration, …) are translated. Dark
mode remaps the Tailwind colour classes in `base.html`, so a page using a new
colour may need a line there.

The look is set once in `base.html`: IBM Plex Sans / Mono (Google Fonts),
and a `tailwind.config` that maps every Tailwind colour name onto the palette,
so templates keep writing `bg-blue-600` or `text-gray-500`. The palette is the
thin-film spectrum plus three colours with a meaning:

| Hue | Tailwind names | Used for |
|---|---|---|
| Indigo | `blue` | the main accent: links, buttons, process steps |
| Cyan | `emerald`, `teal`, `cyan`, `sky` | analyses |
| Violet | `violet` | devices, membranes |
| Magenta | `purple`, `fuchsia`, `pink` | cutting into pieces, admin, newsletters |
| Green | `green`, `lime` | done, saved |
| Amber | `amber`, `yellow`, `orange` | waiting, warnings, counts |
| Rose | `red` | errors, deleting |
| Slate | `gray` | text, borders, backgrounds |

Use only these names; a new hue goes in `tailwind.config` (and in the dark-mode
lines below it). Every shade from 500 down carries white text at 4.5:1 or more
(WCAG AA), so cyan, green and amber are darker than Tailwind's own;
`tests/test_palette.py` checks that, the dark-mode text colours, and the
default equipment colours (`bookings.COLOURS`, the palette's 600 shades). The
film stack and the rate plot keep their own colours. The "thin-film" gradient (cyan → indigo → magenta) marks the
logo tile, the current sidebar item and the short line under each page's
heading. The printable pages keep their own plain style.

## The Samples page: mine, all, search and export

The sidebar is grouped by topic: **Samples** (Samples, Studies, and Catalogue:
the shared reference lists, Substrates and Partners, a tab each), **Lab**
(Calendar, Procedures, Opportunities) and, for admins and coordinators,
**Manage** (My team for coordinators, Activity log, Configurations for
admins). At the bottom, what is personal: **Approvals** (everything waiting
for you, with a badge) and **Suggestions** (for admins, the Inbox). Under them, next
to the language and dark mode buttons, **?** opens the documentation (`/documentation`, `routers/documentation.py`): a
quick start and a short page per topic, with a search box over all of them (accents
don't matter), links to the pages and the
`AGENTS-API.md` / `AGENTS-IMPORT.md` downloads. Each account sees only what it
can use; the coordinators' and admins' pages answer 403 to the rest. The full
manual and slides stay on GitHub, linked at the end. New
Sample, Import and Add files are buttons at the top of the Samples page. On a
phone (narrower than 768 px) the sidebar is hidden behind the **☰** button
in a bar at the top; it slides in over the page, and a link, a tap beside it
or Escape closes it. Every page works on a phone too: rows of buttons wrap
under their heading, wide form grids drop to two columns, and tables and the
calendar's week scroll sideways inside their card.

The **Samples** page has three lists, each within the next. It opens on
**My samples**: the ones you own yourself (`auth.is_mine`). **Shared with
me** adds those owned by a team you're in, those shared with you (to view or
to edit), those with a step or analysis you performed, and your teammates'
(team visibility): every sample you can open but those open to you only because
they're public (`auth.is_shared_with`). An admin's or coordinator's rights
over other people's samples don't count in either, nor ownerless samples open
to everyone. **All samples** lists every one. The counts are on the three
buttons; they count samples, not the pieces cut from them, which the line
under the title gives apart (*233 samples · 378 pieces*). Switching keeps what you searched for and what you ticked
(`/samples/?show=mine|shared|all`, `auth.in_list`). With nothing searched for
the samples are a tree, pieces under the sample they were cut from.

Search is on the same page (there is no separate Search tab any more; old
`/search?…` links land on the Samples page with *All samples*). The box at
the top searches free text; **More filters** opens the rest. Once anything is
searched for, the page lists the results instead of the tree, among your
samples or all of them as chosen above. It filters samples by free text, researcher, sample type,
material, technique, tag and study (the studies you can see; the samples in
the study itself, not pieces cut from them; a **Study** column lists them), and groups results by researcher, year, type,
material, technique or tag. **Export results
(CSV)** downloads the matching samples (yours or all, as shown), with details left blank for
samples you can't view. Free-text search only matches details you can see.
Filtering by a technique also lists that technique's entries on the matching
samples above them, newest first (undated ones last): date, sample, one
column per parameter (with units), where, performed by and notes. Entries
on samples you can't view are left out, unless you performed them; an entry a
piece inherits is listed once, under the sample it is recorded on. Each entry
row has a tick box for its sample, the same as the sample's box in the list
below (for the Manifesto, sharing and keeping the selection).

The search form then also shows **<technique> parameters**, one filter per
field of that technique that some listed entry has (long texts aside, and
fields no entry fills in left out, so the form stays short enough to see the
plot and table; a filter in use stays): dropdowns and methods (e.g.
Target, Machine, Annealing's Furnace/RTA) pick one of the values in use,
numbers take a min–max range (ends included; entries without a number there
drop out), and text fields match what they contain. Only entries matching all
of them are listed, and only samples with such an entry are left, in the list
and in the CSV export (query parameters `pf.<key>`, `min.<key>`, `max.<key>`).
E.g. Thin film + Deposition + Target Ga2O3 lists every Ga2O3 deposition,
newest first, with its power, gas flow and rate. A number field's min box
also takes a value that isn't a number, e.g. a gas flow of `20/5`, and then
matches it exactly. For Deposition, the rate column (and its filter) is the
typed Deposition rate, marked *typed* (with the measured rate noted next to
it when that differs: *typed; measured 10 nm/min*), else the measured rate,
marked *measured*/*average of n*; a plot above the table shows the rates of
the entries listed over time (the measured rate where there is one), one line per set of machine, target, gas, gas flow and power (the eight
with most depositions; narrow the filters for the rest). Each set keeps its
colour when filters change. Hovering a point shows the sample and rate;
clicking opens it. Searching with a technique chosen jumps down to its
entries table.

**Columns** above the table picks which parameter columns are shown (and
where, performed by, notes). The choice is remembered per technique in each
person's browser (`localStorage`), so everyone keeps their own.
Admins can download the whole database with *Export full database (CSV)*, at the end of the Configurations tabs. The CSV has one row per step/analysis, with a
`param:<key>` column per parameter.

### Steps and analyses: parameters

Each step or analysis type has its own fields, filled in on the form:

- **Numbers** have their own box and unit (pressures are in mTorr and can be typed as `1e-4`,
  except a Deposition's base pressure, in 10⁻⁶ Torr: `2` is 2×10⁻⁶ Torr;
  a decimal comma works too). Base pressures stored before migration `0019`
  (asked in mTorr, though some were typed in Torr) were each read as Torr,
  mTorr or 10⁻⁶ Torr, whichever puts it nearest 10⁻⁶ Torr (`1e-6` and
  `1e-3` both become 1), and converted; the migration logs each conversion,
  and warns about values that aren't numbers or end up outside 10⁻⁸–10⁻⁴ Torr. Durations like the deposition time take
  min:s (`12:30`), or plain minutes (`12`).
- **Rows** (a `table` field): an **Ion Implantation** session is one step,
  with a row per implantation in the order done, each with its ion, energy,
  fluence, flux and beam current (*+ Add a row*, × to remove one); tilt and
  temperature are one value for the step. E.g. N at 10, 20 and 35 keV with
  their own fluences, Tb at 100 + 150 keV, or Au then Ag. The columns keep
  their keys and are stored side by side, as plain fields when there's one
  row; with several, a column that differs from row to row is a list in row
  order (`{"ion": "N", "energy": [10, 20, 35], "fluence": [1e14, 2e14, 5e14]}`)
  and one that's the same in every row stays a single value. Several rows
  show as a box each (*Implantations: 1*, *2*…); search filters and dropdown
  renames reach every row. Migration `0037` made these columns rows (`0036`
  had made Energy take several values: `"multiple": true` on a number field,
  `100 + 150`, still works for other types).
- **Dropdowns** (machine, technique, target, atmosphere, …) offer values
  saved earlier. **+ Add new…** types a new one, which is then offered to
  everyone. A value typed in another case is saved as the one already
  there, so a misspelt value is fixed by an admin under **Configurations →
  Dropdown lists** (`/admin/lists`, `routers/lists.py`, rules in
  `list_values.py`): each list with the fields that use it and how often each
  value is used. **Rename** changes the value everywhere: entries' parameters
  (also XRD modes and inside variants), types' defaults, and, for Where, the
  entries' place, the types' usual place and the equipment filed there; for
  Film material, the samples'. Renaming it to another value of the same list
  (any case) **merges** the two, keeping the spelling already there. A value
  nobody uses can be taken off the list. Both are in the activity log.
- Some types ask first which **variant** it is, and then show that variant's
  fields: Annealing → Furnace (temperature, duration) or RTA (atmosphere,
  temperature, duration, ramp); XRD / HRXRD; RBS or RBS/Channeling; etc.
- **XRD / HRXRD** has **modes** (2θ/ω, rocking curve, grazing incidence, …):
  tick the ones measured, or add another, and fill in each one's range, step,
  acquisition time and configuration.
- **Where** (CTN, INESC MN, FCUL, or another institute) is on every step and
  analysis; it's a dropdown too. On a new entry it starts at the chosen
  type's usual place, and follows the type until Where is changed by hand:
  INESC MN for Deposition, Etching, Lithography, CMP, Ellipsometry,
  Hall / 4-probe, Profilometry and SEM; FCUL for AFM; empty for TEM and XPS
  (done elsewhere); CTN for the rest. Admins change a type's usual place
  under Configurations ("Usually done at"); migration `0014` set these. Every technique has an **Equipment**
  dropdown (Machine on Deposition) with its own list, and equipment belongs
  to a place: the dropdown only offers what's at the place chosen under
  Where (INESC MN has the Alcatel SCM 450, UHV1, UHV2 and SentiFet). A new
  piece of equipment typed on the form is filed under that place. New types
  added under Configurations get the Equipment field automatically.
  Equipment with no place set is offered everywhere. Equipment can also be
  tied to a method: on Annealing, **AnnealSYS is RTA only**, so with *Furnace*
  chosen the Equipment dropdown leaves it out, and with *RTA* chosen it is
  offered (any other equipment suits both). On the form the Equipment
  dropdown sits right after the method, before that method's own fields.
  Equipment typed on the form is
  filed under the method chosen at the time (migration `0011` tagged the
  existing AnnealSYS as RTA). The `applies_to` column of `choice_options` holds
  it; there is no screen for editing it yet.
- **Other parameters** takes anything else as `key: value` lines.

The step types are Deposition (machine: Alcatel SCM 450, UHV1, UHV2, SentiFet;
technique, target, atmosphere, base and working pressure, power, gas flow,
target thickness and the rate used for the time (see the duration calculator
under [Timeline](#timeline)), duration, station, the deposition rate (nm/min) and thickness when known, and a
calibration sample tick box with details), Annealing, Ion
Implantation, Lithography (optical or e-beam), Etching (dry or wet), CMP (slurry
type, dilution, slurry flow (the machine's setting, no unit), pad type, force application, force, rotation, head and base
speed, time, and the thickness removed and removal rate when known; new steps
start with the typical recipe: SF1 Polishing Solutions, Chemomet, central force
of 20 N, same direction, 30 rpm head and base),
Cleaning (where, under the Where every entry has, and details), Cut and Other
Process. The analysis types are XRD / HRXRD, XPS, SEM (the equipment,
e.g. Hitachi S-2500), TEM, RBS, AFM, Raman, Optical Microscopy (mode, e.g.
bright/dark field or DIC, magnifications and observations), Hall / 4-probe,
Ellipsometry
(angles of incidence, and a large box for the optical model), Profilometry
(step height, scan length, stylus force, scan speed, roughness) and Other
Analysis. On the sample page parameters are shown with their labels and
units, and the CSV has one `param:` column per parameter (modes as
`param:modes/Rocking curve/range`).

**Deposition rate, measured.** An Ellipsometry or Profilometry analysis with a
thickness measures the Deposition before it on the timeline, if that is the
only deposition so far (otherwise the thickness is the whole stack's) and
only a Cut or Cleaning came in between (an etch, CMP, anneal, … changes the
thickness, so the measurement doesn't count). Measurements on pieces count for
the parent's deposition. The copies of a deposition in a run are films on
different samples, so each keeps its own measurements (rates and thicknesses
aren't averaged across the run).
Each gives thickness ÷ the deposition's duration in nm/min; the deposition
card lists them (technique, date, sample, thickness → rate) under **Measured
deposition rate**, their average. Nothing is stored: it's worked out from the
analyses, so editing or deleting one updates it. Saving such an analysis says
what the average now is. Only measurements on samples you can view count, for
you. Where a rate can't be worked out (a stack, or no duration), saving the
measurement asks for the rate by hand, filling the Deposition rate field of
that sample's deposition only; **Not now** closes the prompt.
A rate typed in the Deposition rate field (e.g. when configuring the
deposition) is never overridden by a measurement: it stays the deposition's
rate in search, and the card notes it under the measured one. Later
depositions go by the measured rate (Use the last known rate, the rate plot)
when there is one, else the typed one.

**Rate history.** The plot of the rate over time, one line per machine,
target, gas (atmosphere), gas flow and power (case aside), is on the Samples
page when searching by technique (More filters → Technique: Deposition); the sample page only lists the
measurements and their average. Undated depositions aren't drawn.
`backend/deposition_rate.py` (the conditions are `CONDITION_KEYS`, the steps
that keep the thickness `THICKNESS_KEEPING_STEPS`), `backend/rate_plot.py`,
`_rate_plot.html`.

### Layers

A thin-film sample's page draws its film stack above the timeline: the
substrate (hatched, not to scale) and one film per Deposition, bottom
first, inherited ones included (a piece shows its parent's films). Planned
depositions are drawn dashed and pale. Films are to scale with each other;
very thin ones are drawn at a minimum height, and the caption says so.

- **Material**: the deposition's Target, else the sample's film material.
  The colour goes by material, so two films of the same material match.
- **Thickness**, the first known of: the average of its thickness
  measurements (as for the measured rate; only a single film can be
  measured), the Thickness typed on the step, the typed Deposition rate ×
  Duration, the Target thickness. The label says which.
- **CMP** with a Thickness removed takes that much off the top films (a film
  polished away goes); planned CMPs are left out.
- An **Add membranes** step adds a membrane layer too: the material of the bulk
  pieces the membranes came from, its Membrane thickness if typed. Any sample
  with membranes gets the drawing, not only thin films.
- Beside each film: the **process steps it went through** after it was
  deposited (annealing, implantation, CMP, …; not Cut or Devices made), with
  their first few parameter values and date. So with *deposit 100 nm, anneal
  1000 °C, deposit 200 nm, anneal 400 °C*, the bottom film lists both
  anneals and the top one only the 400 °C one.
- **What it goes on, and partial layers** (metal contacts through a mask):
  the Deposition form has **Deposited on**: *Everything so far* (the
  default), *The substrate*, or one of the layers already on the sample (its
  timeline before this step, including layers a piece inherits from the
  sample it was cut from), and **Covers only part of it**. A full layer
  spans what it's on; a partial one gets a slice of that, side by side with
  the other partial layers on the same thing, so some of the surface stays
  clear. Each film follows the surface it lands on, so *Ni on part of the
  film, Au on the Ni, Ti on part of the substrate, Au on the Ti* draws two
  pads with clear film around them, and a later full layer drapes over them.
  The label says what it's on ("on part of the Ni", "on the Ti"); the width
  of partial layers is not to scale, and the Total is the thickest column.
  Added to several samples at once, a copy goes on that sample's copy of the
  chosen layer (same run), or on the layer itself if that sample inherits it
  too (sibling pieces), else on everything. Stored on the step as
  `on_step_id`, `on_substrate` and `partial` (migration `0018`); a layer
  whose base is deleted or polished away goes on everything.

Click a film or a step to jump to it on the timeline. Bulk and project
samples have no stack. `backend/layers.py` (stack and geometry),
`_layers.html` (the SVG).

### Printing a sample's record

**🖨 Print / PDF** at the top of a sample's page opens its record laid out
for an A4 sheet, to print or save as a PDF (choose *Save as PDF* as the
printer) and keep with the sample: the summary (ID, type, label, researcher,
substrate, film, project, tags, devices, description), the layers drawing
and the whole timeline, inherited entries included, each with its date,
performer, place, parameters, measured rate, notes and pieces. Photos are
small previews and files are listed by name only; the header has the
sample's link and when it was printed. It shows what the page shows to you:
without access to the details, only the summary. Made by the browser, so
nothing extra is needed on the server: `GET /samples/{id}/print`
(`routers/samples.py`, which shares the page's data with the sample page),
`samples/print.html`.

### Manifesto: several samples on one page

To file samples that are kept together (in a sleeve, a box) with a page
listing them, tick them on
the **Samples** list or in the search results (the box in the header ticks
all shown; ticking a sample also ticks the pieces cut from it, and theirs, that
are on the page, even collapsed ones, and unticking it unticks them) and click **Manifesto** at the top, next to **Import** /
**Export results (CSV)**. The ticks survive a new search
(and **Clear**, and switching between My samples, Shared with me and All samples): samples ticked earlier that the new search doesn't find are
listed above the results under *Also selected (from earlier searches)*, still
ticked, so you can gather samples from several searches (query parameter `sel`).
It opens one A4 page with a compact block per sample, in ID order, pieces
grouped under their mother sample (their first ancestor). A mother on the sheet
comes first, marked **Mother sample** and across both columns (her timeline in
two). If only pieces were ticked, their mother comes along anyway (dashed, not
counted among the samples), even when she has been cut up and is no longer there herself: her
block holds the history the pieces share. Each family is set
apart with the same space around it; samples on their own share rows. Nothing is
listed twice: what a piece inherits from a sample that is also on the sheet is
left to that sample's block, so the piece's timeline starts after its cut.
Each block has: ID, type,
label, researcher (or "cut from" for a piece), substrate and dimensions (a
project sample's project), the film stack from top to substrate (as in the
layers drawing, thicknesses where known), tags, and the
timeline (planned entries left out), a line per entry: date, type and up to five parameter values in full, e.g. an
implantation's ion, energy and fluence or an anneal's temperature and time,
wrapping across the block's full width, and a Deposition's gas flow too. To save
paper, a timeline of more than three entries (`MAX_ENTRIES`) keeps its process
steps line by line (they're what tells samples apart, e.g. pieces annealed or
implanted differently) and sums up its analyses in one line: how many, the
dates they span, and each analysis type once with how many times it was done
(*Analyses (9), 2025-01-10 → 2025-06-02: XRD ×4, RBS ×3, SEM ×2*). Type a name for the manifesto in the **Title** field
at the top before printing (it's kept in the address as `title=`, so a reload
keeps it); every printed page ends with that title and the page number,
*2 / 4* (CSS page-margin boxes, which Chrome and Edge print; where the browser has none, as Firefox,
the page's script lays the sheet out in A4 pages when printing, blocks never split, each with that footer); the
**Timelines** tick box hides the timelines for a shorter sheet. About eight
samples fit on a page; more flow onto the next, up to 300 a sheet
(`MAX_SAMPLES`; if more are ticked, a notice says how many were left out). Like the printable record,
each block shows what you can see: without access, the summary only.
`GET /samples/sleeve?ids=…` (`routers/sleeve.py`, built from the sample
page's data), `samples/sleeve.html`; `ALSO_SHOWN` there names values always shown for a
step type.

**Saved when printed, with where the samples are kept.** The sheet's top bar asks
*Where will these samples be kept?*: a place chosen from a list, then, if the place has any, a box or drawer
in it (*Room 2.14 › Box A*), so each place is written one way. The list is the **Places** section of the
Manifestos tab: anyone can add a place, or a box or drawer in one (one level), rename one (its manifestos
follow; short names such as initials keep the label short: *ASS + DME office › ASS desk*), and delete one
nothing is kept in. Then
**Save and print** saves it on the **Catalogue → Manifestos** list and opens the print
dialog. The place isn't printed on the sheet: it is on the list and on each sample's page. With manifestos in more than one
place, **Kept in** above the list shows only those kept in one place (choosing a place takes in its boxes and drawers). A sample is kept in one place, so
it is in one manifesto at most: if some of the ticked samples are already in another, the page
warns, listing each with that manifesto and its place, and they move only when *Move them here* is
ticked. The manifesto they leave is then marked **needs printing again** (on the list and its page),
as its paper no longer says what is there; deleting a sample does the same. A saved manifesto's page
(`/manifestos/{id}`) shows its sheet as the samples are now, with **Print / save as PDF** (printed
again: no longer outdated), **Change the samples** (the sheet page again, saving into the same
manifesto), its title, place and notes to edit (in a panel to the right of the sheet, sticking as it scrolls; a bar on top in a narrow window) (a line each, the notes in a box of several lines) and **Save**. Each manifesto's paper is *up to date*,
*changed since printed* (only its title changed: the samples on the paper are still right, no reprint
needed), *needs printing again* (samples were added, taken out or moved) or *not printed yet*
(`Manifesto.status`; a column on the list; the place and notes aren't printed), and **Delete manifesto** (whoever made it, or an admin; its
samples are then filed nowhere). Printing without saving (the browser's own Print) adds *Not saved on
the Manifestos list* to the paper.

**Box sheet of a place.** **Box sheet**, next to each place in the Places section, opens a printable
page (`/manifestos/places/{id}`, `manifestos.contents`, `manifestos/place_sheet.html`) of what is kept there: the
boxes of substrates (code, substrate and material, orientation, thickness, polishing, size, where in it, pieces in the box *of*
delivered, the pieces taken out), the manifestos filed there (with how many samples) and loose samples (those you
can't see only counted). A place with boxes or drawers lists each in a section of its own, printed on a page of
its own (to put one in each box: e.g. *Marco Peres' office* prints Box A–D); the side panel links to each box, and a
box back to its place. It isn't saved: print it again when what is in the box changes.

**Where a sample is kept.** Every sample page has a **Kept in** row (also on the printable record):
*Missing* / *Destroyed* if so marked; else its manifesto's place, with a link to it; else the place it is
kept in loose (*loose, no manifesto*); else, for a piece put back in its bulk set's box, that box and where it
is; else *Not known*. **Change where it is kept** there (anyone who can edit the sample) picks a place from
the list for a loose sample (`Sample.place_id`, `POST /samples/{id}/place`); a sample on a manifesto then
leaves it (which needs printing again), and filing a loose sample with a manifesto clears its own place (the
sheet's warning lists loose samples too). `sample.json` has `manifesto: {id, title, storage}` and `place`.
`backend/manifestos.py` (rules), `routers/manifestos.py`, `manifestos/list.html`, `manifestos/_place.html` (the two
dropdowns); tables `storage_places` (name, parent), `manifestos` (title, place, notes, printed_at, outdated,
created_by) and `manifesto_samples` (manifesto, sample unique, position).

### One step or analysis on several samples

Things done in parallel (one deposition run, one XRD session) can be
recorded once: **Also add to other samples** on the form lists the samples
you can edit, both when adding an entry and when editing one later. Each
ticked sample gets its own copy, linked as a run ("Also on: …" on the
sample page), and a file field appears next to it for that sample's own
files (e.g. its data). On a new entry, the main photo and file fields go to
every sample (stored once). Editing one copy lists the others, each with its
own file field, and offers to apply the changes to them (not the files).
That copies the whole form onto them, so if it would change or clear a value
another sample already has, you're shown which and asked first;
each copy keeps its own place in its sample's timeline.
The list starts with sibling samples (cut from the same step), then the
same researcher's newest samples, then the rest. Pieces show their whole
label, sample › piece › sub-piece (`lineage.full_labels`), and the filter
searches it. For a series where one
parameter changes, tick **What differs between samples?** in that section:
every ticked sample (and the current one) gets a box for it, and Enter moves
to the next sample's box. Empty boxes keep the common value. Only the chosen
method's parameters are offered (Annealing: Furnace or RTA), each once. Deleting a copy only
removes it from that sample.

### Duplicating an analysis

To do the same analysis again later on other samples (the XRD you ran on
samples 1–3, now on sample 4), use the copy icon on the analysis's card
(`/samples/{id}/analyses/{aid}/duplicate`). It opens the add-analysis form
filled in from it: type, parameters, place, procedure and performer; not its
date, notes, files or device. Tick the samples that get it (any you can
edit, the original's included; whoever can see the analysis can copy it).
Each gets a new entry, and if several are ticked they form a new run of their
own, not the original's. To put the *same* session on another sample, extend
its run from the edit form instead.

---

## Adding or changing a step / analysis type

**Configurations** (admins) has a tab per page: *Users & teams* (`/admin/`), *Step & analysis
types* (`/admin/types`), *Equipment* (`/admin/equipment`) and *API keys* (`/admin/api-keys`), with *Export full
database (CSV)* at the end (`admin/_tabs.html`, using the shared `_tabs.html` macro).

Admins manage types under **Configurations → Step & analysis types**: add, edit (name, description,
where it's usually done, schema) or delete (only when unused). Editing a schema never changes stored
data: values whose field was removed stay on existing entries and are still
shown. Each type has a `parameter_schema`, a JSON list of fields. Every
field has a `key` and a `label`; its `type` is one of:

| type | entered as | extra keys |
|---|---|---|
| `number` | a number box | `unit`, `placeholder` |
| `duration` | min:s (`12:30`), h:min:s, or plain minutes; stored as `12:30` | `unit`, `placeholder` |
| `text` | a one-line box | `placeholder` |
| `longtext` | a large box | `placeholder` |
| `choice` | a dropdown from a shared list | `list` (the list's name; default: the key); `located: true` for equipment that belongs to a place |
| `variant` | pick one option; each has its own fields | `options`: `[{"value": "RTA", "fields": [...]}]` |
| `check` | a tick box; its fields show when ticked | `fields` |
| `modes` | tick several from a shared list; each gets the same fields | `list`, `fields` |

A `number`, `duration`, `text`, `longtext` or `choice` field can also have a
`default`: the typical value, filled in on the form for a new entry.

For example, Annealing:

```json
[
  {"key": "method", "label": "Method", "type": "variant", "options": [
    {"value": "Furnace", "fields": [
      {"key": "temperature", "label": "Temperature", "type": "number", "unit": "°C"},
      {"key": "duration", "label": "Duration", "type": "number", "unit": "min"}]},
    {"value": "RTA", "fields": [
      {"key": "atmosphere", "label": "Atmosphere", "type": "choice", "list": "atmosphere"},
      {"key": "temperature", "label": "Temperature", "type": "number", "unit": "°C"},
      {"key": "duration", "label": "Duration", "type": "number", "unit": "s"},
      {"key": "ramp", "label": "Ramp", "type": "number", "unit": "°C/s"}]}
  ]}
]
```

The default types and dropdown values are in `backend/seed.py`. They're only
added when missing, so changes made under Configurations are kept.

---

## LAN access

The app binds to `0.0.0.0:8000`.  
Everyone on the same network reaches it at `http://<server-ip>:8000`.

To find the server IP on Windows: `ipconfig` → IPv4 Address.
On Linux: `ip a` or `hostname -I`.

---

## Tests

The tests run the real app on a throwaway SQLite database and a temporary
uploads folder; they never touch Postgres or `uploads/`.

```bash
pip install -r requirements-dev.txt
pytest
```

`tests/test_permissions.py` pins down who can see and do what with a sample
(owner, admin, shared view/edit, performer, stranger). Run it before and after
any change to sharing or access rules.

---

## Schema changes (migrations)

The database structure is versioned with [Alembic](https://alembic.sqlalchemy.org/).
The app applies pending migrations by itself every time it starts
(`backend/migrate.py`), so updating means: pull the code, rebuild, start.
Migrations live in `backend/migrations/versions/`.

### First update to a version with migrations (one time only)

Your existing database was built before migrations existed. The app detects
this (tables, but no `alembic_version` table) and marks it as the baseline
revision `0001`, which is exactly the schema it already has. Nothing in your
data is changed. On the machine that hosts the database:

1. **Back up first**: `docker compose exec backup python3 /backup.py --now` (see [Automatic backups](#automatic-backups)), or by hand (see [Backing up by hand](#backing-up-by-hand)).
2. Pull the new code and rebuild: `git pull`, then `docker compose build app`
   (this installs the new `alembic` dependency).
3. Start it: `docker compose up -d`.
4. Check the log for errors: `docker compose logs app | tail -30`.
5. Check the version was recorded; this should print `0001` (or the newest revision):

   ```bash
   docker compose exec -T db psql -U logbook logbook -c "select * from alembic_version;"
   ```
6. Open the logbook and look at a few samples.

If something fails, `docker compose down`, restore the backup (see
[Restoring](#restoring)) and go back to the previous commit.

### Later updates

Same steps 1–6. The app upgrades the database to the newest revision when it
starts, and `alembic_version` shows the new number.

### Troubleshooting an update

**The page doesn't load after `docker compose up -d`, and `docker compose ps`
still says the app is "Up".** "Up" only means the container started. Read the
log: `docker compose logs --tail 30 app`.

If it ends in `ModuleNotFoundError: No module named '...'` (e.g. `alembic`),
the image is older than the code. `backend/` and `frontend/` are mounted into
the container, so `git pull` updates the code immediately, but Python packages
are baked into the image. Rebuild it:

```bash
docker compose up -d --build app
```

Rebuild after any `git pull` that changes `requirements.txt`. The database
container and its data are not touched. The app only reaches the migrations
once it starts, so the crash above means the database has not been changed.

### For developers: writing a migration

Change `backend/models.py`, then generate and **read** the migration before
committing it (autogenerate misses renames and data changes):

```bash
DATABASE_URL=sqlite+aiosqlite:///scratch.db alembic upgrade head   # empty scratch db at the current revision
DATABASE_URL=sqlite+aiosqlite:///scratch.db alembic revision --autogenerate -m "what changed"
```

Migrations that fill existing rows (e.g. giving old samples a default
visibility) need that written by hand in the same file.

---

## Backups and moving to another machine

Everything the logbook holds is in three places:

| What | Where |
|---|---|
| Database (samples, timelines, users, …) | the `pgdata` Docker volume |
| Uploaded files (photos, data, spec sheets) | the `uploads/` folder |
| Settings (`SECRET_KEY`, `BASE_URL`, SMTP) | `.env` |

> **Careful:** `docker compose down` stops the logbook and keeps the data.
> `docker compose down -v` also **deletes the database**. Only use `-v` when
> you mean to start from scratch.

### Automatic backups

The `backup` service in `docker-compose.yml` (`backup/backup.py`) makes a
snapshot of the database and `uploads/` once a day. It checks every hour, so
if the PC was off at night the day's snapshot is made soon after it's
switched on. It starts with the rest: `docker compose up -d --build`.

```
backups/
  2026-11-06/
    logbook.dump        ← the whole database (pg_dump -Fc)
    uploads/            ← uploads/ as it was that day, without .trash
  2026-11-05/
  …
```

**Kept:** the newest snapshot of each of the last 7 days, 4 weeks and 12
months that have one, so at most about 23 snapshots. Days the PC was off
don't count, so a long gap never deletes everything old. Change the numbers
with `KEEP_DAILY`, `KEEP_WEEKLY` and `KEEP_MONTHLY` in the service's
`environment`.

**Space:** a file that didn't change since the previous snapshot is a hard
link to it, not a copy. Each snapshot looks complete, but together they take
about the size of `uploads/` once, plus each day's new files, plus a few MB of
database dump each. Hard links need a disk formatted ext4 or NTFS (not FAT32
or exFAT). If they don't work where the backups are, every snapshot is a full
copy and the log says so.

**Where:** `./backups` next to `docker-compose.yml`. That's on the same disk
as the logbook, so it protects against mistakes (a deleted sample, a bad
update) but not against the disk failing. To use another disk, e.g. an
external drive, put its path in `.env` and restart:

```bash
BACKUP_DIR=/mnt/backupdrive/logbook
```

The folder must exist and stay mounted. A drive that's sometimes unplugged
gets the snapshots written to the empty mount point instead.

**Checking it works:**

```bash
docker compose logs backup               # "Snapshot 2026-11-06 done …", or the error
ls backups/                              # one folder per day
docker compose exec backup python3 /backup.py --now   # make one now
```

**Restoring from a snapshot:** as in [Restoring](#restoring), but load the
dump with `pg_restore`, and copy the snapshot's `uploads/` back:

```bash
docker compose down -v
docker compose up -d db
docker compose exec -T db pg_restore -U logbook -d logbook --no-owner < backups/2026-11-06/logbook.dump
cp -a backups/2026-11-06/uploads/. uploads/
docker compose up -d
```

To get back a single file, copy it out of a snapshot's `uploads/`. Files
deleted in the last 30 days are also in `uploads/.trash/` (see
[Photos and files](#photos-and-files)).

### Backing up by hand

From the project folder, with the logbook running:

```bash
docker compose exec -T db pg_dump -U logbook logbook > backup_$(date +%Y%m%d).sql
```

Keep that file together with a copy of `uploads/` (and `.env`, somewhere
safe: it holds passwords). The automatic backups above do this daily; by hand is for an extra copy, e.g. before
updating the code.

**Check the backup before relying on it.** The output goes straight into the
file, so a failure shows nothing on screen and leaves an empty or tiny file:

```bash
ls -lh backup_*.sql       # should be well above 0 bytes
head -n 3 backup_*.sql    # starts with "-- PostgreSQL database dump"
tail -n 2 backup_*.sql    # ends with "-- PostgreSQL database dump complete"
```

If Docker needs `sudo`, run `sudo -v` first and give the password before the
dump command; otherwise the password prompt can sit unnoticed while the
command seems to hang. To see errors, run the dump without the redirect, piped
to `head -n 20`.

### Restoring

The dump has to go into an empty database, before the app starts and creates
its own empty tables (the app would otherwise create them and the dump
would clash):

```bash
docker compose down -v                                        # wipes the current database
docker compose up -d db                                       # database only
docker compose exec -T db psql -U logbook logbook < backup_20261021.sql
docker compose up -d                                          # start the app
```

Put the matching `uploads/` folder back in place too.

### Moving to another machine

1. On the old machine, make a backup (above) and copy the `.sql` file,
   `uploads/` and `.env` to the new machine.
2. On the new machine, get the code **at the same commit** as the old one:
   a dump fits the code that wrote it; a newer version brings migrations that
   upgrade it on first start (see [Schema changes](#schema-changes-migrations)).
3. Put `uploads/` and `.env` in the project folder. Keep the same
   `SECRET_KEY`; change `BASE_URL` to the new address so emailed links work.
4. If the new machine isn't WSL2 with mirrored networking, apply the changes in
   [Running on other environments](#running-on-other-environments).
5. Restore the dump: `docker compose up -d db`, then the `psql` line above,
   then `docker compose up -d`.
6. Open the logbook and check a few samples and their files.

If the app was started before the restore (so the dump collides with existing
tables), run `docker compose down -v` on the new machine and repeat step 5.

Without Docker, use `pg_dump -U logbook logbook > backup.sql` and
`psql -U logbook logbook < backup.sql` against the local PostgreSQL, again
into an empty database.
