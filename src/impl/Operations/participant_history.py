from fastapi import HTTPException

from sqlalchemy import and_, or_

from src.impl.Event.model import (
    EventTicketDelivery,
    HackerParticipation,
    HackerRegistration,
)
from src.impl.Meal.model import HackerMeal, Meal
from src.impl.Operations.model import (
    CoinMovement,
    EventOperations,
    OperationAudit,
    ScanRecord,
)
from src.impl.User.model import User
from src.impl.Voucher.model import Voucher
from src.utils.event_tickets import STAFF_ROLES


def event_staff_query(session, event_id):
    # A staff account alone does not associate a person with this edition.
    scanned = (
        session.query(ScanRecord.id)
        .filter(
            ScanRecord.event_id == event_id,
            ScanRecord.user_id == User.id,
            ScanRecord.voided.is_(False),
        )
        .exists()
    )
    return (
        session.query(
            User.id,
            User.name,
            User.access_role.label("role"),
            EventTicketDelivery.ticket_sent_at,
            Voucher.id.is_not(None).label("checked_in"),
        )
        .outerjoin(
            EventTicketDelivery,
            and_(
                EventTicketDelivery.event_id == event_id,
                EventTicketDelivery.user_id == User.id,
            ),
        )
        .outerjoin(
            Voucher,
            and_(
                Voucher.event_id == event_id,
                Voucher.hacker_id == User.id,
                Voucher.revoked.is_(False),
            ),
        )
        .filter(
            User.access_role.in_(STAFF_ROLES),
            User.is_deleted.is_(False),
            or_(
                EventTicketDelivery.ticket_sent_at.is_not(None),
                Voucher.id.is_not(None),
                scanned,
            ),
        )
    )


def event_staff(session, event_id):
    return [
        dict(row._mapping)
        for row in event_staff_query(session, event_id).order_by(User.name, User.id)
    ]


def participant_history(session, event_id, user_id):
    scope = {"event_id": event_id, "user_id": user_id}
    if (
        not session.query(HackerRegistration.user_id).filter_by(**scope).first()
        and not event_staff_query(session, event_id).filter(User.id == user_id).first()
    ):
        raise HTTPException(404, "Participant not found for this event")

    checked_in = session.query(HackerParticipation.user_id).filter_by(**scope).first()
    badge = (
        session.query(Voucher.assigned_at)
        .filter_by(event_id=event_id, hacker_id=user_id, revoked=False)
        .first()
    )
    operations = session.get(EventOperations, event_id)
    activities = {
        item["id"]: item["title"]
        for item in (operations.config.get("activities", []) if operations else [])
    }
    meals = dict(session.query(Meal.id, Meal.name).filter_by(event_id=event_id).all())
    scans = (
        session.query(ScanRecord, OperationAudit.created_at)
        .outerjoin(OperationAudit, OperationAudit.id == ScanRecord.audit_id)
        .filter(
            ScanRecord.event_id == event_id,
            ScanRecord.user_id == user_id,
            ScanRecord.voided.is_(False),
        )
        .order_by(ScanRecord.id.desc())
    )
    collected = set()
    entries = []
    entry_time = None
    for scan, at in scans:
        if scan.kind == "checkin":
            entry_time = at
        elif scan.kind == "activity":
            entries.append(
                dict(
                    kind="activity",
                    label=activities.get(scan.target, scan.target),
                    at=at,
                )
            )
        elif scan.kind == "meal":
            collected.add(scan.target)
            name = meals.get(int(scan.target)) if scan.target.isdecimal() else None
            entries.append(
                dict(
                    kind="meal",
                    label=name or f"#{scan.target}",
                    round=scan.round,
                    at=at,
                )
            )

    legacy_meals = (
        session.query(Meal.id, Meal.name)
        .join(HackerMeal, HackerMeal.meal_id == Meal.id)
        .filter(Meal.event_id == event_id, HackerMeal.user_id == user_id)
        .order_by(Meal.id)
    )
    for meal_id, name in legacy_meals:
        if str(meal_id) not in collected:
            entries.append(dict(kind="meal", label=name, at=None))
    movements = (
        session.query(CoinMovement).filter_by(**scope).order_by(CoinMovement.id.desc())
    )
    for move in movements:
        entries.append(
            dict(
                kind="coins", label=move.reason, amount=move.amount, at=move.created_at
            )
        )
    return {
        "checked_in": bool(checked_in or badge),
        "checked_in_at": entry_time or (badge.assigned_at if badge else None),
        "entries": entries,
    }
