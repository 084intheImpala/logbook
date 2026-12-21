from datetime import date, datetime, time
from typing import Any
from sqlalchemy import Integer, String, Text, Date, DateTime, ForeignKey, JSON, BigInteger, Boolean, Float, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column, relationship
from backend.database import Base


# The parts of the logbook an account may use (User.access; rules in backend/access.py). Lab records is
# everything about samples: samples, studies, catalogue, procedures, files.
ACCESS_AREAS = {"lab": "Lab records", "calendar": "Calendar", "opportunities": "Opportunities"}
ALL_AREAS = ",".join(ACCESS_AREAS)


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    username: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    hashed_password: Mapped[str] = mapped_column(String(255), nullable=False)
    is_admin: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    name: Mapped[str | None] = mapped_column(String(120))
    email: Mapped[str | None] = mapped_column(String(200))
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    login_token: Mapped[str | None] = mapped_column(String(128), unique=True, index=True)
    login_token_expires: Mapped[datetime | None] = mapped_column(DateTime)
    # Used in sample IDs (e.g. ASS-2026-001); 2–4 capital letters, unique.
    initials: Mapped[str | None] = mapped_column(String(4), unique=True)
    # Gets the weekly e-mail of new opportunities (backend/opportunities.py)
    opportunity_digest: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # What that e-mail brings: comma-separated keys of OPPORTUNITY_FIELDS / OPPORTUNITY_AUDIENCES; none = all
    digest_fields: Mapped[str | None] = mapped_column(String(300))
    digest_audience: Mapped[str | None] = mapped_column(String(100))
    # Chosen in Opportunities → Reviewers and mail: reviews (publishes) opportunities; an admin who
    # gets the logbook's forwarded e-mail. With nobody chosen, all admins do.
    reviews_opportunities: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    forwards_mail: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # The parts of the logbook this person may use: comma-separated keys of ACCESS_AREAS (backend/access.py).
    # Admins always have all of them.
    access: Mapped[str] = mapped_column(String(100), default=ALL_AREAS, server_default=ALL_AREAS, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    samples: Mapped[list["Sample"]] = relationship("Sample", back_populates="owner", foreign_keys="Sample.owner_id")
    # Always loaded: sample permissions depend on the teams of the viewer and of the owner.
    memberships: Mapped[list["TeamMember"]] = relationship(
        "TeamMember", back_populates="user", lazy="selectin", cascade="all, delete-orphan")

    @property
    def display_name(self) -> str:
        return self.name or self.username

    @property
    def digest_field_list(self) -> list[str]:
        given = set((self.digest_fields or "").split(","))
        return [k for k in OPPORTUNITY_FIELDS if k in given]

    @property
    def digest_audience_list(self) -> list[str]:
        given = set((self.digest_audience or "").split(","))
        return [k for k in OPPORTUNITY_AUDIENCES if k in given]

    @property
    def can_review_opportunities(self) -> bool:
        """May publish and dismiss opportunities: the chosen reviewers, and admins."""
        return self.is_admin or self.reviews_opportunities

    @property
    def areas(self) -> list[str]:
        """The keys of ACCESS_AREAS this person may use, in their order."""
        given = set((self.access or "").split(","))
        return [k for k in ACCESS_AREAS if self.is_admin or k in given]

    def has_area(self, key: str) -> bool:
        return key in self.areas

    @property
    def full_access(self) -> bool:
        return len(self.areas) == len(ACCESS_AREAS)

    @property
    def is_coordinator(self) -> bool:
        """Coordinator of at least one team."""
        return any(m.is_coordinator for m in self.memberships)


class Team(Base):
    """A group inside the lab. Its coordinators can see all of its members' samples."""
    __tablename__ = "teams"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    members: Mapped[list["TeamMember"]] = relationship(
        "TeamMember", back_populates="team", lazy="selectin", cascade="all, delete-orphan")


class TeamMember(Base):
    """A user in a team. People normally belong to one team, but nothing here stops them being in several."""
    __tablename__ = "team_members"
    __table_args__ = (UniqueConstraint("team_id", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    team_id: Mapped[int] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    is_coordinator: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)

    team: Mapped["Team"] = relationship("Team", back_populates="members")
    user: Mapped["User"] = relationship("User", back_populates="memberships", lazy="selectin")


SAMPLE_TYPES = {"thin_film": "Thin film", "bulk": "Bulk", "project": "Project"}
# Where a sample is, when it isn't on the shelf any more (None: it's there). See Sample.condition.
SAMPLE_CONDITIONS = {"missing": "Missing", "destroyed": "Destroyed"}
# Shown beside each type on the sample form (English msgids, translated with _())
SAMPLE_TYPE_HELP = {
    "thin_film": "A sample we deposited ourselves.",
    "bulk": "A bulk crystal or membrane.",
    "project": "A commercial sample, or one sent for a project or collaboration.",
}
# Who can see a sample's details (everyone logged in always sees its summary):
# personal: its owner and the people it is shared with; team: also the owner's
# team; public: everyone logged in. Coordinators of the owner's team see all of
# their members' samples whatever the setting.
VISIBILITY = {"personal": "Personal", "team": "Team", "public": "Public"}
DEFAULT_VISIBILITY = "team"   # what a new sample starts at
# Where a study stands (Study.status)
STUDY_STATUS = {"todo": "To do", "ongoing": "Ongoing", "concluded": "Concluded"}
DEFAULT_STUDY_STATUS = "ongoing"
POLISHING = {"single": "Single side", "double": "Double side", "none": "Unpolished"}


class Substrate(Base):
    """Shared library of substrates that thin-film and bulk samples are made from."""
    __tablename__ = "substrates"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    material: Mapped[str] = mapped_column(String(100), nullable=False)
    orientation: Mapped[str | None] = mapped_column(String(50))
    thickness_um: Mapped[float | None] = mapped_column(Float)
    polishing: Mapped[str | None] = mapped_column(String(20))   # key of POLISHING
    size: Mapped[str | None] = mapped_column(String(100))       # e.g. 2-inch wafer
    supplier: Mapped[str | None] = mapped_column(String(120))
    batch_no: Mapped[str | None] = mapped_column(String(100))   # the supplier's batch / lot number
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    created_by: Mapped["User | None"] = relationship("User", lazy="selectin")


class BulkSet(Base):
    """A box of substrate pieces, one kind from the library (Catalogue → Substrates, backend/bulk_sets.py; "bulk
    set" in the code): its code as on the box, the specs, how many pieces it came with, and the team whose box it
    is. The pieces still in it are a count; a piece taken out becomes a bulk sample <code>-<n>, or a thin-film
    sample with its owner's usual ID (Sample.bulk_set_id / bulk_piece_no), and can go back in (Sample.in_box)."""
    __tablename__ = "bulk_sets"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), unique=True, nullable=False)
    # The library kind the box holds (Catalogue → Substrates lists each kind with its boxes); its pieces get it
    # as their substrate. The box's own specs below say what exactly is in it (doping, orientation, size…).
    substrate_id: Mapped[int | None] = mapped_column(ForeignKey("substrates.id", ondelete="RESTRICT"), index=True)
    substrate: Mapped["Substrate | None"] = relationship("Substrate", lazy="selectin")
    material: Mapped[str] = mapped_column(String(100), nullable=False)
    orientation: Mapped[str | None] = mapped_column(String(50))
    thickness_um: Mapped[float | None] = mapped_column(Float)
    polishing: Mapped[str | None] = mapped_column(String(20))   # key of POLISHING
    size: Mapped[str | None] = mapped_column(String(100))       # of each piece, e.g. 10 × 10 mm
    supplier: Mapped[str | None] = mapped_column(String(120))
    batch_no: Mapped[str | None] = mapped_column(String(100))
    # Where the box is: a place from the list (Catalogue → Manifestos, Places), and where in it (e.g. sleeve 010)
    place_id: Mapped[int | None] = mapped_column(ForeignKey("storage_places.id", ondelete="RESTRICT"), index=True)
    place: Mapped["StoragePlace | None"] = relationship("StoragePlace", lazy="selectin")
    storage_note: Mapped[str | None] = mapped_column("storage", String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    initial_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # Delivered but not in the box and not in the logbook (lost, or taken without being recorded)
    missing_count: Mapped[int] = mapped_column(Integer, default=0, server_default="0", nullable=False)
    # False: how many it came with isn't known (no sheet); initial_count is then the pieces seen, shown "of ?"
    count_known: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true", nullable=False)
    received_on: Mapped[date | None] = mapped_column(Date)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"), index=True)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    team: Mapped["Team | None"] = relationship("Team", lazy="selectin")
    created_by: Mapped["User | None"] = relationship("User", lazy="selectin")

    @property
    def storage(self) -> str | None:
        """Where the box is, as shown: the place's label, then where in it ("Marco Peres' office › Box A, sleeve 010")."""
        parts = [p for p in ((self.place.label if self.place else None), self.storage_note) if p]
        return ", ".join(parts) or None


class Manifesto(Base):
    """A printed manifesto (Catalogue → Manifestos, backend/manifestos.py): the samples filed together in one
    sleeve, box or bag, and where it is kept. Saved when it is printed. A sample is in one manifesto at
    most (it is kept in one place): filed in another, it leaves this one, which is then `outdated`
    (its paper no longer says what is there) until printed again."""
    __tablename__ = "manifestos"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    place_id: Mapped[int] = mapped_column(ForeignKey("storage_places.id", ondelete="RESTRICT"), index=True)
    notes: Mapped[str | None] = mapped_column(Text)
    printed_at: Mapped[datetime | None] = mapped_column(DateTime)
    outdated: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # its title changed since it was printed: the paper's samples are still right, only the heading differs
    changed: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    created_by: Mapped["User | None"] = relationship("User", lazy="selectin")
    place: Mapped["StoragePlace"] = relationship("StoragePlace", lazy="selectin")

    @property
    def status(self) -> str:
        """not_printed, outdated (the samples changed: print it again), changed (only its title), or up_to_date."""
        if self.printed_at is None:
            return "not_printed"
        return "outdated" if self.outdated else "changed" if self.changed else "up_to_date"

    @property
    def storage(self) -> str:
        """Where it is kept, in words: "Marco Peres' office › Box A"."""
        return self.place.label if self.place else ""


class StoragePlace(Base):
    """A place samples are kept in (Catalogue → Manifestos, Places), chosen from a list so each place is written
    one way: a room, desk or cupboard, or a box / drawer inside one (`parent`, one level)."""
    __tablename__ = "storage_places"
    __table_args__ = (UniqueConstraint("parent_id", "name"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("storage_places.id", ondelete="RESTRICT"), index=True)

    parent: Mapped["StoragePlace | None"] = relationship("StoragePlace", remote_side="StoragePlace.id", lazy="joined", join_depth=1)

    @property
    def label(self) -> str:
        return f"{self.parent.name} › {self.name}" if self.parent else self.name


class ManifestoSample(Base):
    """A sample filed with a manifesto, in the manifesto's order. Unique per sample: one place at a time."""
    __tablename__ = "manifesto_samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    manifesto_id: Mapped[int] = mapped_column(ForeignKey("manifestos.id", ondelete="CASCADE"), index=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id", ondelete="CASCADE"), unique=True)
    position: Mapped[int] = mapped_column(Integer, default=0, nullable=False)


class Project(Base):
    """A collaboration project with a university or research centre that sends
    us samples (one institution can have several), or a commercial supplier we
    buy samples from. Its code numbers its samples the way a researcher's
    initials do (e.g. UMIN-2026-001)."""
    __tablename__ = "projects"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    institution: Mapped[str | None] = mapped_column(String(200))   # the partner, e.g. Universidade do Minho
    # 2–6 capital letters; unique, and never the same as a researcher's initials
    code: Mapped[str] = mapped_column(String(6), unique=True, nullable=False)
    country: Mapped[str | None] = mapped_column(String(100))
    contact_name: Mapped[str | None] = mapped_column(String(120))
    contact_email: Mapped[str | None] = mapped_column(String(200))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    created_by: Mapped["User | None"] = relationship("User", lazy="selectin")


class Sample(Base):
    __tablename__ = "samples"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    # Generated, kept when the owner changes (admins can recode it, see recode.py): <researcher initials>-<year>-<number>, and
    # pieces append -A, -B, -REF (pieces of pieces -1, -2, …). See sample_ids.py.
    code: Mapped[str | None] = mapped_column(String(60), unique=True)
    # IDs it had before an admin changed it, oldest first. They stay reserved:
    # no sample is ever given one of them again (see recode.py).
    previous_codes: Mapped[list[str] | None] = mapped_column(JSON)
    # Optional personal description
    label: Mapped[str | None] = mapped_column(String(100), index=True)
    sample_type: Mapped[str] = mapped_column(String(20), default="thin_film", server_default="thin_film", nullable=False)
    substrate_id: Mapped[int | None] = mapped_column(ForeignKey("substrates.id"), index=True)
    external_id: Mapped[str | None] = mapped_column(String(100))   # e.g. ID given by whoever cut a bulk piece
    project_id: Mapped[int | None] = mapped_column(ForeignKey("projects.id"), index=True)  # project samples: their project
    supplier: Mapped[str | None] = mapped_column(String(120))      # only on samples that were commercial before 0010; shown, no longer edited
    tags: Mapped[list[str] | None] = mapped_column(JSON)
    substrate_dimensions: Mapped[str | None] = mapped_column(String(100))
    film_material: Mapped[str | None] = mapped_column(String(100))
    description: Mapped[str | None] = mapped_column(Text)
    owner_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), nullable=True)
    # A sample without an owner can belong to a team instead (e.g. old samples whose
    # researcher isn't known, see sample_import.py): its members have owner rights.
    owner_team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"), index=True)
    # Set when someone created the sample on the owner's behalf and the owner
    # hasn't confirmed it yet: the person who created it.
    requested_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    # Set when this sample is a piece cut from another: the parent's "Cut" step.
    # The piece inherits the parent's timeline up to that step.
    cut_step_id: Mapped[int | None] = mapped_column(
        ForeignKey("process_steps.id", use_alter=True, name="fk_samples_cut_step_id"), index=True)
    is_reference: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # Set when the sample can't be found ("missing") or is gone for good ("destroyed",
    # SAMPLE_CONDITIONS): since when and why. Its record stays as it is; None means it's there.
    condition: Mapped[str | None] = mapped_column(String(10), index=True)
    condition_on: Mapped[date | None] = mapped_column(Date)
    condition_note: Mapped[str | None] = mapped_column(Text)
    visibility: Mapped[str] = mapped_column(String(10), default=DEFAULT_VISIBILITY, server_default=DEFAULT_VISIBILITY, nullable=False)
    # A piece taken out of a bulk set's box (backend/bulk_sets.py): the set, its number (the ID is
    # <set code>-<n>), and whether it was put back in the box after being used.
    bulk_set_id: Mapped[int | None] = mapped_column(ForeignKey("bulk_sets.id", ondelete="SET NULL"), index=True)
    bulk_piece_no: Mapped[int | None] = mapped_column(Integer)
    in_box: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    bulk_set: Mapped["BulkSet | None"] = relationship("BulkSet", lazy="selectin")
    # Where it is kept when it isn't filed with a manifesto (a manifesto's place comes first): a loose sample
    place_id: Mapped[int | None] = mapped_column(ForeignKey("storage_places.id", ondelete="RESTRICT"), index=True)
    place: Mapped["StoragePlace | None"] = relationship("StoragePlace", lazy="selectin")
    owner: Mapped["User | None"] = relationship(
        "User", back_populates="samples", foreign_keys=[owner_id], lazy="selectin")
    requested_by: Mapped["User | None"] = relationship("User", foreign_keys=[requested_by_id], lazy="selectin")
    owner_team: Mapped["Team | None"] = relationship("Team", lazy="selectin")
    substrate: Mapped["Substrate | None"] = relationship("Substrate", lazy="selectin")
    project: Mapped["Project | None"] = relationship("Project", lazy="selectin")
    process_steps: Mapped[list["ProcessStep"]] = relationship(
        "ProcessStep", back_populates="sample", foreign_keys="ProcessStep.sample_id",
        order_by="ProcessStep.position",
        cascade="all, delete-orphan",
    )
    analyses: Mapped[list["Analysis"]] = relationship(
        "Analysis", back_populates="sample",
        order_by="Analysis.position",
        cascade="all, delete-orphan",
    )
    devices: Mapped[list["Device"]] = relationship(
        "Device", back_populates="sample", lazy="selectin", order_by="Device.id",
        cascade="all, delete-orphan",
    )
    # Always loaded: permission checks need them wherever a sample is used.
    shares: Mapped[list["SampleShare"]] = relationship(
        "SampleShare", back_populates="sample", lazy="selectin",
        cascade="all, delete-orphan",
    )

    @property
    def type_label(self) -> str:
        return SAMPLE_TYPES.get(self.sample_type, self.sample_type)

    @property
    def condition_label(self) -> str | None:
        return SAMPLE_CONDITIONS.get(self.condition, self.condition) if self.condition else None

    @property
    def researcher(self) -> str | None:
        if self.owner:
            return self.owner.display_name
        return self.owner_team.name if self.owner_team else None

    @property
    def substrate_material(self) -> str | None:
        return self.substrate.material if self.substrate else None

    @property
    def title(self) -> str:
        """How the sample is referred to in links and headings."""
        return self.code or f"#{self.id}"


class Device(Base):
    """One of several devices made on a sample (D1, D2, …). They result from
    the sample's process steps so far, declared done by a "Devices made" step;
    later steps still apply to all of them, so steps stay on the sample. An
    analysis can say which device it was measured on (Analysis.device_id)."""
    __tablename__ = "devices"
    __table_args__ = (UniqueConstraint("sample_id", "label"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id", ondelete="CASCADE"), index=True)
    label: Mapped[str] = mapped_column(String(50), nullable=False)
    notes: Mapped[str | None] = mapped_column(Text)
    # The "Devices made" step that declared the devices done: the sample's history
    # up to there is shared by all of them (see lineage.DEVICES_TYPE_NAME)
    made_step_id: Mapped[int | None] = mapped_column(
        ForeignKey("process_steps.id", ondelete="SET NULL", use_alter=True, name="fk_devices_made_step_id"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    sample: Mapped["Sample"] = relationship("Sample", back_populates="devices")


class SampleShare(Base):
    """Grants a user access to another user's sample (view, or view + edit)."""
    __tablename__ = "sample_shares"
    __table_args__ = (UniqueConstraint("sample_id", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    can_edit: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    sample: Mapped["Sample"] = relationship("Sample", back_populates="shares")
    user: Mapped["User"] = relationship("User", lazy="selectin")


class ProcessStepType(Base):
    __tablename__ = "process_step_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    parameter_schema: Mapped[list[dict] | None] = mapped_column(JSON)
    # Where it's usually done: a new entry's Where starts here (none: left empty)
    default_location: Mapped[str | None] = mapped_column(String(120))

    steps: Mapped[list["ProcessStep"]] = relationship("ProcessStep", back_populates="step_type")


class ProcessStep(Base):
    __tablename__ = "process_steps"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id", ondelete="CASCADE"))
    step_type_id: Mapped[int] = mapped_column(ForeignKey("process_step_types.id"))
    # Position in the sample's timeline, shared with Analysis.position.
    position: Mapped[int | None] = mapped_column(Integer)
    parameters: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text)
    # Who did it: a user (who can then see and edit this entry, even without
    # access to the sample), or a name typed in for someone without an account.
    performer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    performed_by: Mapped[str | None] = mapped_column(String(100))
    location: Mapped[str | None] = mapped_column(String(120))   # where it was done (shared list "location")
    # Entries added to several samples at once share a run id
    run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    performed_at: Mapped[date | None] = mapped_column(Date)   # the day only; order within a day is `position`
    # "pending": proposed by someone in the owner's team, not part of the timeline until
    # the owner (or a coordinator, after a few days) approves it.
    status: Mapped[str] = mapped_column(String(10), default="approved", server_default="approved", nullable=False)
    proposed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    proposed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Planned, not done yet: shown on the sample's timeline, left out of search,
    # exports, deposition rates and what pieces inherit until marked done.
    planned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # A Deposition's layer goes on top of another deposition's layer (none: on
    # everything so far, or with `on_substrate` the bare substrate), covering all
    # of it or, `partial`, only part (contacts through a mask). See backend/layers.py.
    on_step_id: Mapped[int | None] = mapped_column(ForeignKey("process_steps.id", ondelete="SET NULL"))
    on_substrate: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    partial: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # The procedure followed (see Procedure); none if it wasn't recorded
    procedure_id: Mapped[int | None] = mapped_column(ForeignKey("procedures.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    sample: Mapped["Sample"] = relationship("Sample", back_populates="process_steps", foreign_keys=[sample_id])
    procedure: Mapped["Procedure | None"] = relationship("Procedure", lazy="selectin")
    step_type: Mapped["ProcessStepType"] = relationship("ProcessStepType", back_populates="steps")
    performer: Mapped["User | None"] = relationship("User", foreign_keys=[performer_id], lazy="selectin")
    proposer: Mapped["User | None"] = relationship("User", foreign_keys=[proposed_by_id], lazy="selectin")

    @property
    def performer_name(self) -> str | None:
        return self.performer.display_name if self.performer else self.performed_by


class MembraneSource(Base):
    """Where the membranes of an "Add membranes" step came from (backend/membranes.py): a bulk piece,
    usually ion implanted, and how many membranes from it. The step is on the sample they were put on."""
    __tablename__ = "membrane_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    step_id: Mapped[int] = mapped_column(ForeignKey("process_steps.id", ondelete="CASCADE"), index=True, nullable=False)
    source_sample_id: Mapped[int | None] = mapped_column(ForeignKey("samples.id", ondelete="SET NULL"), index=True)
    count: Mapped[int] = mapped_column(Integer, default=1, server_default="1", nullable=False)

    source: Mapped["Sample | None"] = relationship("Sample", lazy="selectin")


class AnalysisType(Base):
    __tablename__ = "analysis_types"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    parameter_schema: Mapped[list[dict] | None] = mapped_column(JSON)
    # Where it's usually done: a new entry's Where starts here (none: left empty)
    default_location: Mapped[str | None] = mapped_column(String(120))

    analyses: Mapped[list["Analysis"]] = relationship("Analysis", back_populates="analysis_type")


class Analysis(Base):
    __tablename__ = "analyses"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id", ondelete="CASCADE"))
    analysis_type_id: Mapped[int] = mapped_column(ForeignKey("analysis_types.id"))
    # The device on the sample this was measured on; empty for the sample as a whole
    device_id: Mapped[int | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"), index=True)
    # Position in the sample's timeline, shared with ProcessStep.position.
    position: Mapped[int | None] = mapped_column(Integer)
    parameters: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    notes: Mapped[str | None] = mapped_column(Text)
    # Who did it: a user (who can then see and edit this entry, even without
    # access to the sample), or a name typed in for someone without an account.
    performer_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    performed_by: Mapped[str | None] = mapped_column(String(100))
    location: Mapped[str | None] = mapped_column(String(120))   # where it was done (shared list "location")
    # Entries added to several samples at once share a run id
    run_id: Mapped[str | None] = mapped_column(String(32), index=True)
    performed_at: Mapped[date | None] = mapped_column(Date)   # the day only; order within a day is `position`
    # "pending": proposed by someone in the owner's team, not part of the timeline until
    # the owner (or a coordinator, after a few days) approves it.
    status: Mapped[str] = mapped_column(String(10), default="approved", server_default="approved", nullable=False)
    proposed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    proposed_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Planned, not done yet: shown on the sample's timeline, left out of search,
    # exports, deposition rates and what pieces inherit until marked done.
    planned: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    # The procedure followed (see Procedure); none if it wasn't recorded
    procedure_id: Mapped[int | None] = mapped_column(ForeignKey("procedures.id", ondelete="SET NULL"), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    sample: Mapped["Sample"] = relationship("Sample", back_populates="analyses")
    procedure: Mapped["Procedure | None"] = relationship("Procedure", lazy="selectin")
    analysis_type: Mapped["AnalysisType"] = relationship("AnalysisType", back_populates="analyses")
    device: Mapped["Device | None"] = relationship("Device", lazy="selectin")
    performer: Mapped["User | None"] = relationship("User", foreign_keys=[performer_id], lazy="selectin")
    proposer: Mapped["User | None"] = relationship("User", foreign_keys=[proposed_by_id], lazy="selectin")

    @property
    def performer_name(self) -> str | None:
        return self.performer.display_name if self.performer else self.performed_by


class AccessRequest(Base):
    """Someone asks a sample's owner for view or edit access. The owner decides,
    and so can a coordinator of the owner's team (see auth.can_decide)."""
    __tablename__ = "access_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    level: Mapped[str] = mapped_column(String(10), nullable=False)   # view | edit
    message: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="pending", nullable=False)   # pending | approved | denied
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)

    sample: Mapped["Sample"] = relationship("Sample", lazy="selectin")
    user: Mapped["User"] = relationship("User", foreign_keys=[user_id], lazy="selectin")
    decided_by: Mapped["User | None"] = relationship("User", foreign_keys=[decided_by_id], lazy="selectin")


class AreaRequest(Base):
    """Someone asks for parts of the logbook they can't use yet (ACCESS_AREAS). Admins decide,
    and so do coordinators of the person's team(s) (see access.can_decide)."""
    __tablename__ = "area_requests"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    areas: Mapped[str] = mapped_column(String(100), nullable=False)   # comma-separated keys asked for
    message: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), default="pending", nullable=False)   # pending | approved | denied | withdrawn
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    decided_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    note: Mapped[str | None] = mapped_column(Text)   # the decider's answer, shown to the requester

    user: Mapped["User"] = relationship("User", foreign_keys=[user_id], lazy="selectin")
    decided_by: Mapped["User | None"] = relationship("User", foreign_keys=[decided_by_id], lazy="selectin")

    @property
    def area_list(self) -> list[str]:
        given = set(self.areas.split(","))
        return [k for k in ACCESS_AREAS if k in given]


class ActivityLog(Base):
    """Management actions (see backend/activity.py). Names are copied in, so
    entries stay readable after a sample or account is deleted."""
    __tablename__ = "activity_log"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now(), index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    actor_name: Mapped[str | None] = mapped_column(String(120))
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    target: Mapped[str] = mapped_column(String(200), nullable=False)
    # The user whose sample or account it concerns: their team's coordinators can see it
    subject_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    detail: Mapped[str | None] = mapped_column(Text)


class Attachment(Base):
    """A file attached to a process step or analysis."""
    __tablename__ = "attachments"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(20), nullable=False)  # step | analysis | sample | substrate
    entity_id: Mapped[int] = mapped_column(Integer, nullable=False)
    stored_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    file_size: Mapped[int | None] = mapped_column(BigInteger)
    # Of the stored file's content: an upload identical to a stored file
    # points at that file instead of storing it again (see save_upload)
    sha256: Mapped[str | None] = mapped_column(String(64), index=True)
    mime_type: Mapped[str | None] = mapped_column(String(100))
    # Small JPEG preview for images (created on upload, or on first view)
    thumbnail_filename: Mapped[str | None] = mapped_column(String(255))
    uploaded_by: Mapped[str | None] = mapped_column(String(100))
    uploaded_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


class ChoiceOption(Base):
    """A value in one of the shared dropdowns on the step and analysis forms
    (machines, targets, atmospheres, where it was done, …). A list grows when
    someone types a new value; admins rename, merge or remove values
    (Configurations → Dropdown lists, backend/list_values.py)."""
    __tablename__ = "choice_options"
    __table_args__ = (UniqueConstraint("list", "value"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    list: Mapped[str] = mapped_column(String(50), nullable=False, index=True)
    value: Mapped[str] = mapped_column(String(200), nullable=False)
    # For equipment ("located" lists): where it is, e.g. INESC MN. The forms
    # only offer equipment at the place chosen under Where.
    location: Mapped[str | None] = mapped_column(String(120))
    # For equipment next to a Method choice (Annealing: Furnace / RTA): the method
    # it is for. The forms only offer it when that method is chosen; none = any.
    applies_to: Mapped[str | None] = mapped_column(String(50))
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())


SUGGESTION_KINDS = {"idea": "Idea", "problem": "Problem", "question": "Question"}


class Suggestion(Base):
    """Feedback from a user; admins reply and mark it solved."""
    __tablename__ = "suggestions"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"), index=True)
    kind: Mapped[str] = mapped_column(String(20), default="idea", nullable=False)  # key of SUGGESTION_KINDS
    text: Mapped[str] = mapped_column(Text, nullable=False)
    page: Mapped[str | None] = mapped_column(String(300))   # where it was submitted from
    solved: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    solved_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When the author last looked at it, to flag replies they haven't seen
    author_seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    user: Mapped["User | None"] = relationship("User", lazy="selectin")
    replies: Mapped[list["SuggestionReply"]] = relationship(
        "SuggestionReply", back_populates="suggestion", order_by="SuggestionReply.id",
        cascade="all, delete-orphan", lazy="selectin",
    )

    @property
    def kind_label(self) -> str:
        return SUGGESTION_KINDS.get(self.kind, self.kind)


class SuggestionReply(Base):
    __tablename__ = "suggestion_replies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    suggestion_id: Mapped[int] = mapped_column(ForeignKey("suggestions.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    text: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    suggestion: Mapped["Suggestion"] = relationship("Suggestion", back_populates="replies")
    user: Mapped["User | None"] = relationship("User", lazy="selectin")


class Study(Base):
    """A study spanning several samples: the samples it uses, papers that bear
    on it (StudyReference) and dated notes (StudyNote): literature, thoughts,
    plans. Anything about one step stays on that step; a note can point at it.
    Its co-owners (StudyOwner) all have full rights; who else can see it
    follows `visibility` (keys of VISIBILITY, the teams being the co-owners')."""
    __tablename__ = "studies"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    repo_url: Mapped[str | None] = mapped_column(String(500))   # its code, e.g. a GitHub repository
    visibility: Mapped[str] = mapped_column(String(10), default=DEFAULT_VISIBILITY, server_default=DEFAULT_VISIBILITY, nullable=False)
    status: Mapped[str] = mapped_column(String(10), default=DEFAULT_STUDY_STATUS, server_default=DEFAULT_STUDY_STATUS,
                                        nullable=False)   # a key of STUDY_STATUS
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    created_by: Mapped["User | None"] = relationship("User", lazy="selectin")
    # Always loaded: permission checks need them wherever a study is used.
    owners: Mapped[list["StudyOwner"]] = relationship(
        "StudyOwner", back_populates="study", lazy="selectin", cascade="all, delete-orphan", order_by="StudyOwner.id")
    sample_links: Mapped[list["StudySample"]] = relationship(
        "StudySample", back_populates="study", lazy="selectin", cascade="all, delete-orphan", order_by="StudySample.id")
    references: Mapped[list["StudyReference"]] = relationship(
        "StudyReference", back_populates="study", cascade="all, delete-orphan", order_by="StudyReference.id")
    notes: Mapped[list["StudyNote"]] = relationship(
        "StudyNote", back_populates="study", cascade="all, delete-orphan", order_by="StudyNote.position")


class StudyOwner(Base):
    """A co-owner of a study: may change everything in it, including its co-owners."""
    __tablename__ = "study_owners"
    __table_args__ = (UniqueConstraint("study_id", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)

    study: Mapped["Study"] = relationship("Study", back_populates="owners")
    user: Mapped["User"] = relationship("User", lazy="selectin")


class StudySample(Base):
    """A sample in a study (a sample can be in several)."""
    __tablename__ = "study_samples"
    __table_args__ = (UniqueConstraint("study_id", "sample_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id", ondelete="CASCADE"), index=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id", ondelete="CASCADE"), index=True)
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    study: Mapped["Study"] = relationship("Study", back_populates="sample_links")
    sample: Mapped["Sample"] = relationship("Sample", lazy="selectin")


class StudyReference(Base):
    """A paper (by DOI) or a web page that bears on a study, or (`published`)
    one of the study's own publications: a paper that uses its data."""
    __tablename__ = "study_references"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id", ondelete="CASCADE"), index=True)
    doi: Mapped[str | None] = mapped_column(String(200))      # e.g. 10.1063/5.0012345, without https://doi.org/
    url: Mapped[str | None] = mapped_column(String(500))      # a link, when there's no DOI
    # Looked up from the DOI when not typed in (see backend/doi.py)
    title: Mapped[str | None] = mapped_column(String(500))
    authors: Mapped[str | None] = mapped_column(String(500))
    journal: Mapped[str | None] = mapped_column(String(300))
    year: Mapped[int | None] = mapped_column(Integer)
    note: Mapped[str | None] = mapped_column(Text)            # why it matters to the study
    published: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    study: Mapped["Study"] = relationship("Study", back_populates="references")
    added_by: Mapped["User | None"] = relationship("User", lazy="selectin")

    @property
    def link(self) -> str | None:
        return f"https://doi.org/{self.doi}" if self.doi else self.url


class StudyNote(Base):
    """A dated note in a study: literature, thoughts, plans. Ordered like a
    sample's timeline (`position`, placed by date, then moved freely). It can
    point at a sample of the study, or at one of its steps or analyses, or at
    one of the study's references."""
    __tablename__ = "study_notes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    study_id: Mapped[int] = mapped_column(ForeignKey("studies.id", ondelete="CASCADE"), index=True)
    position: Mapped[int | None] = mapped_column(Integer)
    noted_on: Mapped[date | None] = mapped_column(Date)
    title: Mapped[str | None] = mapped_column(String(200))
    text: Mapped[str | None] = mapped_column(Text)
    sample_id: Mapped[int | None] = mapped_column(ForeignKey("samples.id", ondelete="SET NULL"))
    step_id: Mapped[int | None] = mapped_column(ForeignKey("process_steps.id", ondelete="SET NULL"))
    analysis_id: Mapped[int | None] = mapped_column(ForeignKey("analyses.id", ondelete="SET NULL"))
    # Or about one of the study's references (instead of a sample)
    reference_id: Mapped[int | None] = mapped_column(ForeignKey("study_references.id", ondelete="SET NULL"))
    author_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    study: Mapped["Study"] = relationship("Study", back_populates="notes")
    author: Mapped["User | None"] = relationship("User", lazy="selectin")


class Procedure(Base):
    """How someone does a technique: their XRD scan, their annealing, their
    cleaning (written in Markdown, with files). Tied to a step or analysis type,
    or to none for a general one. A step or analysis can say it followed one
    (`procedure_id`). Co-owners and visibility work as for a Study."""
    __tablename__ = "procedures"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    # At most one of the two: the technique it is for
    step_type_id: Mapped[int | None] = mapped_column(ForeignKey("process_step_types.id", ondelete="SET NULL"), index=True)
    analysis_type_id: Mapped[int | None] = mapped_column(ForeignKey("analysis_types.id", ondelete="SET NULL"), index=True)
    summary: Mapped[str | None] = mapped_column(Text)
    text: Mapped[str | None] = mapped_column(Text)   # the procedure itself, in Markdown (backend/markdown.py)
    visibility: Mapped[str] = mapped_column(String(10), default=DEFAULT_VISIBILITY, server_default=DEFAULT_VISIBILITY, nullable=False)
    created_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    created_by: Mapped["User | None"] = relationship("User", lazy="selectin")
    step_type: Mapped["ProcessStepType | None"] = relationship("ProcessStepType", lazy="selectin")
    analysis_type: Mapped["AnalysisType | None"] = relationship("AnalysisType", lazy="selectin")
    # Always loaded: permission checks need them wherever a procedure is used.
    owners: Mapped[list["ProcedureOwner"]] = relationship(
        "ProcedureOwner", back_populates="procedure", lazy="selectin", cascade="all, delete-orphan",
        order_by="ProcedureOwner.id")

    @property
    def technique(self) -> str | None:
        """The type's name, e.g. "XRD / HRXRD"; None for a general procedure."""
        kind = self.step_type or self.analysis_type
        return kind.name if kind else None

    @property
    def technique_key(self) -> str:
        """"step:<id>", "analysis:<id>" or "" (the technique's value on the forms)."""
        if self.step_type_id:
            return f"step:{self.step_type_id}"
        return f"analysis:{self.analysis_type_id}" if self.analysis_type_id else ""


class ProcedureOwner(Base):
    """A co-owner of a procedure: may change it, including its co-owners."""
    __tablename__ = "procedure_owners"
    __table_args__ = (UniqueConstraint("procedure_id", "user_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    procedure_id: Mapped[int] = mapped_column(ForeignKey("procedures.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)

    procedure: Mapped["Procedure"] = relationship("Procedure", back_populates="owners")
    user: Mapped["User"] = relationship("User", lazy="selectin")


# The lab's day (Calendar tab): the hours the week shows, and what "All day" books
DAY_START, DAY_END = 8, 20


class Equipment(Base):
    """A machine people book time on (Calendar tab). Admins keep the list;
    one with bookings is retired (`active` off) rather than deleted."""
    __tablename__ = "equipment"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), unique=True, nullable=False)
    location: Mapped[str | None] = mapped_column(String(120))   # where it is, e.g. INESC MN
    notes: Mapped[str | None] = mapped_column(Text)
    colour: Mapped[str | None] = mapped_column(String(7))       # #rrggbb, its bookings' colour on the calendar
    # Looks after it: may change or cancel anyone's booking on it
    responsible_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    # Off: no booking may touch a Saturday or Sunday (bookings.on_weekend)
    weekends: Mapped[bool] = mapped_column(Boolean, default=True, server_default="true", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    responsible: Mapped["User | None"] = relationship("User", lazy="selectin")


class Booking(Base):
    """Time booked on a piece of equipment, from `start` to `end` (lab time,
    Europe/Lisbon, without a zone). Bookings on the same equipment never
    overlap (see backend/bookings.py). It can name the samples it is for."""
    __tablename__ = "bookings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    equipment_id: Mapped[int] = mapped_column(ForeignKey("equipment.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    start: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    end: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    purpose: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    updated_at: Mapped[datetime | None] = mapped_column(DateTime, server_default=func.now(), onupdate=func.now())

    equipment: Mapped["Equipment"] = relationship("Equipment", lazy="selectin")
    user: Mapped["User"] = relationship("User", lazy="selectin")
    sample_links: Mapped[list["BookingSample"]] = relationship(
        "BookingSample", back_populates="booking", lazy="selectin", cascade="all, delete-orphan",
        order_by="BookingSample.id")

    @property
    def samples(self) -> list["Sample"]:
        return [link.sample for link in self.sample_links]

    @property
    def all_day(self) -> bool:
        """Booked for the lab's whole day on one day (DAY_START–DAY_END), as the form's "All day" tick does."""
        return (self.start.date() == self.end.date() and self.start.time() == time(DAY_START)
                and self.end.time() == time(DAY_END))

    @property
    def when(self) -> str:
        """E.g. "2026-12-07 10:00 – 12:30" or "2026-12-07 22:00 – 2026-12-08 06:00"."""
        end = f"{self.end:%H:%M}" if self.end.date() == self.start.date() else f"{self.end:%Y-%m-%d %H:%M}"
        return f"{self.start:%Y-%m-%d %H:%M} – {end}"


class BookingSample(Base):
    """A sample a booking is for."""
    __tablename__ = "booking_samples"
    __table_args__ = (UniqueConstraint("booking_id", "sample_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    booking_id: Mapped[int] = mapped_column(ForeignKey("bookings.id", ondelete="CASCADE"), index=True)
    sample_id: Mapped[int] = mapped_column(ForeignKey("samples.id", ondelete="CASCADE"), index=True)

    booking: Mapped["Booking"] = relationship("Booking", back_populates="sample_links")
    sample: Mapped["Sample"] = relationship("Sample", lazy="selectin")


OPPORTUNITY_KINDS = {"school": "School / course", "fellowship": "Fellowship / grant", "call": "Funding call",
                     "access": "Transnational access", "conference": "Conference / workshop", "other": "Other"}
# Who an opportunity is for, and its field: fixed lists (tick several), filtered on like the kind
OPPORTUNITY_AUDIENCES = {"students": "Students", "researchers": "Researchers", "pis": "Project leaders (PIs)"}
OPPORTUNITY_FIELDS = {"semiconductors": "Semiconductors", "materials": "Materials", "photonics": "Photonics",
                      "accelerators": "Accelerators", "fusion": "Fusion", "fission": "Fission",
                      "medical_physics": "Medical physics", "particle_physics": "Particle physics",
                      "computing": "Computing", "research_infrastructures": "Research infrastructures"}
OPPORTUNITY_STATUS = {"pending": "Waiting for review", "published": "Published", "dismissed": "Dismissed"}
SOURCE_KINDS = {"feed": "RSS / Atom feed", "ical": "Calendar (iCal)", "indico": "Indico category",
                "eu": "EU Funding & Tenders calls", "euraxess": "EURAXESS search (every offer listed)",
                "page": "Web page (watch for changes)"}


class OpportunitySource(Base):
    """Somewhere the logbook looks for opportunities on its own (backend/opportunities_fetch.py).
    What it finds waits for an admin to publish it."""
    __tablename__ = "opportunity_sources"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)   # key of SOURCE_KINDS
    url: Mapped[str] = mapped_column(String(500), nullable=False)
    # Comma-separated; when set, only entries whose title or text has one of them are kept
    keywords: Mapped[str | None] = mapped_column(String(500))
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    last_checked_at: Mapped[datetime | None] = mapped_column(DateTime)
    last_error: Mapped[str | None] = mapped_column(Text)
    page_hash: Mapped[str | None] = mapped_column(String(64))   # kind "page": the text last seen
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    @property
    def kind_label(self) -> str:
        return SOURCE_KINDS.get(self.kind, self.kind)

    @property
    def keyword_list(self) -> list[str]:
        return [k.strip().lower() for k in (self.keywords or "").split(",") if k.strip()]


class Opportunity(Base):
    """A school, fellowship, call or access programme people in the lab might apply to.
    Found by a source, read from a newsletter, or added by someone; shown on the
    Opportunities page once an admin publishes it."""
    __tablename__ = "opportunities"
    __table_args__ = (UniqueConstraint("source_id", "external_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), default="other", nullable=False)   # key of OPPORTUNITY_KINDS
    organiser: Mapped[str | None] = mapped_column(String(200))
    url: Mapped[str | None] = mapped_column(String(1000))
    deadline: Mapped[date | None] = mapped_column(Date, index=True)
    starts_on: Mapped[date | None] = mapped_column(Date)
    ends_on: Mapped[date | None] = mapped_column(Date)
    location: Mapped[str | None] = mapped_column(String(200))
    funding: Mapped[str | None] = mapped_column(String(300))   # e.g. "travel and accommodation covered"
    description: Mapped[str | None] = mapped_column(Text)      # Markdown
    tags: Mapped[str | None] = mapped_column(String(300))      # comma-separated
    audience: Mapped[str | None] = mapped_column(String(100))  # comma-separated keys of OPPORTUNITY_AUDIENCES
    fields: Mapped[str | None] = mapped_column(String(300))    # comma-separated keys of OPPORTUNITY_FIELDS
    status: Mapped[str] = mapped_column(String(20), default="pending", nullable=False, index=True)
    source_id: Mapped[int | None] = mapped_column(ForeignKey("opportunity_sources.id", ondelete="SET NULL"))
    # The source's own id for it (feed guid, event uid, e-mail Message-ID), so it is never added twice
    external_id: Mapped[str | None] = mapped_column(String(500))
    from_newsletter: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    raw_text: Mapped[str | None] = mapped_column(Text)   # a newsletter's text, for the admin to work from
    added_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    reviewed_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    in_digest_at: Mapped[datetime | None] = mapped_column(DateTime)   # when the weekly e-mail announced it
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())

    source: Mapped["OpportunitySource | None"] = relationship("OpportunitySource", lazy="selectin")
    added_by: Mapped["User | None"] = relationship("User", lazy="selectin", foreign_keys=[added_by_id])

    @property
    def kind_label(self) -> str:
        return OPPORTUNITY_KINDS.get(self.kind, self.kind)

    @property
    def tag_list(self) -> list[str]:
        return [t.strip() for t in (self.tags or "").split(",") if t.strip()]

    @property
    def audience_list(self) -> list[str]:
        """Keys of OPPORTUNITY_AUDIENCES, in the list's order."""
        given = set((self.audience or "").split(","))
        return [k for k in OPPORTUNITY_AUDIENCES if k in given]

    @property
    def field_list(self) -> list[str]:
        """Keys of OPPORTUNITY_FIELDS, in the list's order."""
        given = set((self.fields or "").split(","))
        return [k for k in OPPORTUNITY_FIELDS if k in given]


class OpportunityMark(Base):
    """One person's marks on one opportunity: read (off their New list) and starred (interesting).
    No row: unread and not starred (backend/opportunities.py)."""
    __tablename__ = "opportunity_marks"
    __table_args__ = (UniqueConstraint("user_id", "opportunity_id"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    opportunity_id: Mapped[int] = mapped_column(ForeignKey("opportunities.id", ondelete="CASCADE"), index=True, nullable=False)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)
    starred: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)


class OpportunityRecommendation(Base):
    """Someone pointing an opportunity out to someone else (one row per recipient; a team is expanded
    to its members, `team_id` only says it was sent to the team). Pinned on the recipient's list until
    they say "Got it" (`seen_at`); the next weekly e-mail features it (`in_digest_at`)."""
    __tablename__ = "opportunity_recommendations"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    opportunity_id: Mapped[int] = mapped_column(ForeignKey("opportunities.id", ondelete="CASCADE"), index=True, nullable=False)
    from_user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    to_user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    team_id: Mapped[int | None] = mapped_column(ForeignKey("teams.id", ondelete="SET NULL"))
    note: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    seen_at: Mapped[datetime | None] = mapped_column(DateTime)
    in_digest_at: Mapped[datetime | None] = mapped_column(DateTime)

    opportunity: Mapped["Opportunity"] = relationship("Opportunity", lazy="selectin")
    from_user: Mapped["User | None"] = relationship("User", lazy="selectin", foreign_keys=[from_user_id])
    team: Mapped["Team | None"] = relationship("Team", lazy="selectin")


class ApiKey(Base):
    """A personal key for the JSON API (/api/v1, backend/routers/api.py), made by its
    owner at /profile/api-keys. Only its SHA-256 is kept; the key itself is shown once.
    `scopes` says what it may touch, per topic ({"samples": "read", "studies": "write"…};
    a topic that isn't there: nothing), `can_delete` whether it may delete; on top of
    that it can never do more than its owner can (backend/api_keys.py)."""
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True, nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    prefix: Mapped[str] = mapped_column(String(12), nullable=False)        # the key's start, to tell keys apart
    key_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime)
    scopes: Mapped[dict[str, str]] = mapped_column(JSON, default=dict, nullable=False)
    can_delete: Mapped[bool] = mapped_column(Boolean, default=False, server_default="false", nullable=False)

    user: Mapped["User"] = relationship("User", lazy="selectin")
