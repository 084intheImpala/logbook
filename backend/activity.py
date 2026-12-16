"""A record of management actions, for admins and team coordinators: who
deleted a sample, changed its owner, visibility, ID or sharing, answered a
request, created an account or changed a team. Ordinary editing isn't logged.

`log` only adds a row to the session; the caller's commit saves it.
"""
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import ActivityLog, User

TARGET_LENGTH = ActivityLog.__table__.c.target.type.length

ACTIONS = {
    "sample_deleted": "Sample deleted",
    "sample_owner": "Owner changed",
    "sample_visibility": "Visibility changed",
    "sample_id": "ID changed",
    "sample_condition": "Marked missing / destroyed",
    "device_deleted": "Device deleted",
    "samples_imported": "Samples imported",
    "share_set": "Shared",
    "share_removed": "Sharing removed",
    "request_approved": "Access request approved",
    "request_denied": "Access request declined",
    "entry_approved": "Proposed entry approved",
    "entry_declined": "Proposed entry declined",
    "entry_deleted": "Step or analysis deleted",
    "user_created": "Account created",
    "password_reset": "Password reset",
    "member_added": "Added to team",
    "member_removed": "Removed from team",
    "coordinator_set": "Coordinator appointed",
    "coordinator_unset": "Coordinator removed",
    "team_created": "Team created",
    "team_renamed": "Team renamed",
    "team_deleted": "Team deleted",
    "user_deleted": "Account deleted",
    "admin_set": "Admin rights changed",
    "access_changed": "Access areas changed",
    "user_changed": "Account details changed",
    "type_renamed": "Step / analysis type renamed",
    "type_deleted": "Step / analysis type deleted",
    "booking_made": "Booking made for someone else",
    "booking_changed": "Booking changed by someone else",
    "booking_cancelled": "Booking cancelled by someone else",
    "equipment_added": "Equipment added",
    "equipment_changed": "Equipment changed",
    "equipment_deleted": "Equipment deleted",
    "substrate_deleted": "Substrate deleted",
    "bulk_set_deleted": "Bulk set deleted",
    "bulk_taken": "Pieces taken out of a bulk set's box",
    "bulk_returned": "Piece put back in a bulk set's box",
    "bulk_linked": "Sample linked to a bulk set as one of its pieces",
    "bulk_unlinked": "Sample no longer a piece of a bulk set",
    "manifesto_moved": "Samples moved to another manifesto",
    "manifesto_deleted": "Manifesto deleted",
    "project_deleted": "Partner project deleted",
    "procedure_deleted": "Procedure deleted",
    "procedure_owner_added": "Procedure co-owner added",
    "procedure_owner_removed": "Procedure co-owner removed",
    "procedure_visibility": "Procedure visibility changed",
    "mail_forwarded": "E-mail forwarded to the admins",
    "opportunity_published": "Opportunity published",
    "opportunity_dismissed": "Opportunity dismissed",
    "opportunity_source_off": "Opportunity source turned off",
    "opportunity_source_on": "Opportunity source turned back on",
    "opportunity_deleted": "Opportunity deleted",
    "opportunity_source_deleted": "Opportunity source deleted",
    "opportunity_people": "Opportunity reviewers / mail forwarding changed",
    "api_key_created": "API key made",
    "api_key_revoked": "API key revoked",
    "list_value_renamed": "Dropdown value renamed",
    "list_value_removed": "Dropdown value removed",
    "file_deleted": "File deleted",
    "file_renamed": "File renamed",
    "study_reference_deleted": "Study reference deleted",
}


def log(db: AsyncSession, actor: User | None, action: str, target: str, subject: User | int | None = None,
        detail: str | None = None) -> None:
    """`target` names what it was done to (a sample ID, a username, a team);
    `subject` is the user whose sample or account it concerns, which decides
    which team's coordinators can see the entry. A target too long for its
    column (an import of many samples lists all their IDs) is cut short and
    kept whole in the detail."""
    assert action in ACTIONS, action
    if len(target) > TARGET_LENGTH:
        detail = target + (f"\n{detail}" if detail else "")
        target = target[:TARGET_LENGTH - 1] + "…"
    db.add(ActivityLog(
        actor_id=actor.id if actor else None, actor_name=actor.display_name if actor else None,
        action=action, target=target, detail=detail,
        subject_user_id=subject.id if isinstance(subject, User) else subject))
