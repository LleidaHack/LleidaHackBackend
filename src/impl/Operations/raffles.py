"""Public registration and management of HackEPS raffles."""

import logging
from html import escape
from secrets import SystemRandom
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi_sqlalchemy import db
from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator
from sqlalchemy import text

from src.utils.access import require_management
from src.utils.JWTBearer import JWTBearer

router = APIRouter(prefix="/raffles", tags=["Raffles"])
logger = logging.getLogger(__name__)
WINNER_TEMPLATE = "raffle_winner"


class RaffleName(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=120)


class Entry(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    name: str = Field(min_length=2, max_length=150)
    email: str = Field(max_length=254, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]+$")
    phone: str = Field(pattern=r"^\+?[0-9]{9,15}$")
    postal_code: str = Field(pattern=r"^[0-9]{5}$")
    accepted_terms: StrictBool = False
    terms_version: Literal["jca-hackeps-2026-v1", "jca-hackeps-2026-v2"] = (
        "jca-hackeps-2026-v1"
    )
    city: str | None = Field(default=None, min_length=1, max_length=100)

    @field_validator("phone", mode="before")
    @classmethod
    def compact_phone(cls, value):
        return value.replace(" ", "") if isinstance(value, str) else value


class Draw(BaseModel):
    count: int = Field(gt=0, strict=True)


class Notice(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)
    message: str = Field(min_length=10, max_length=2000)


def manager(token=Depends(JWTBearer())):
    require_management(token)


def lock_open(raffle_id):
    row = db.session.execute(
        text("SELECT drawn_at, theme FROM raffle WHERE id=:id FOR UPDATE"),
        {"id": raffle_id},
    ).first()
    if row is None:
        raise HTTPException(404, "Sorteig inexistent.")
    if row.drawn_at:
        raise HTTPException(409, "Aquest sorteig ja s’ha tancat.")
    return row


@router.get("")
def catalogue():
    rows = db.session.execute(
        text("SELECT id, name, theme, drawn_at FROM raffle ORDER BY id")
    )
    return [
        dict(row, terms_version="jca-hackeps-2026-v2")
        if row["theme"] == "cinema"
        else dict(row)
        for row in rows.mappings()
    ]


@router.post("/{raffle_id}/entries", status_code=201)
def enter(raffle_id: int, entry: Entry):
    raffle = lock_open(raffle_id)
    city = "" if raffle.theme == "coffee" else entry.city
    if city is None:
        raise HTTPException(422, "Has de seleccionar una ciutat.")
    terms_version = None
    if raffle.theme == "cinema":
        if not entry.accepted_terms:
            raise HTTPException(422, "Has d’acceptar les bases del sorteig JCA.")
        terms_version = entry.terms_version
    # Identical replies also avoid disclosing whether an email has registered.
    db.session.execute(
        text("""
        INSERT INTO raffle_entry (raffle_id, name, email, phone, postal_code, city,
                                 accepted_terms_version, terms_accepted_at)
        VALUES (:id, :name, :email, :phone, :postal_code, :city, :version,
                CASE WHEN CAST(:version AS text) IS NOT NULL THEN now() END)
        ON CONFLICT (raffle_id, email) DO NOTHING
    """),
        {
            **entry.model_dump(),
            "city": city,
            "version": terms_version,
            "id": raffle_id,
            "email": entry.email.lower(),
        },
    )
    db.session.commit()
    return {"registered": True}


@router.get("/manage", dependencies=[Depends(manager)])
def manage():
    rows = db.session.execute(
        text("""
        SELECT r.id, r.name, r.theme, r.drawn_at, count(e.id) AS entries,
               coalesce(json_agg(json_build_object(
                   'name', e.name, 'email', e.email, 'phone', e.phone
               ) ORDER BY e.winner_position)
               FILTER (WHERE e.winner_position IS NOT NULL), '[]'::json) AS winners
        FROM raffle r LEFT JOIN raffle_entry e ON e.raffle_id=r.id
        GROUP BY r.id ORDER BY r.id DESC
    """)
    )
    return [dict(row) for row in rows.mappings()]


@router.get("/{raffle_id}/entries", dependencies=[Depends(manager)])
def entries(raffle_id: int):
    """Everyone registered in one raffle, in sign-up order."""
    if (
        db.session.execute(
            text("SELECT 1 FROM raffle WHERE id=:id"), {"id": raffle_id}
        ).first()
        is None
    ):
        raise HTTPException(404, "Sorteig inexistent.")
    rows = db.session.execute(
        text("""
        SELECT id, name, email, phone, postal_code, city, winner_position,
               accepted_terms_version, terms_accepted_at
        FROM raffle_entry WHERE raffle_id=:id ORDER BY id
    """),
        {"id": raffle_id},
    )
    return [dict(row) for row in rows.mappings()]


@router.post("", status_code=201, dependencies=[Depends(manager)])
def create(body: RaffleName):
    raffle_id = db.session.execute(
        text("INSERT INTO raffle (name) VALUES (:name) RETURNING id"), body.model_dump()
    ).scalar_one()
    db.session.commit()
    return {"id": raffle_id}


@router.post("/{raffle_id}/draw", dependencies=[Depends(manager)])
def draw(raffle_id: int, body: Draw):
    lock_open(raffle_id)
    entries = list(
        db.session.execute(
            text("SELECT id FROM raffle_entry WHERE raffle_id=:id"), {"id": raffle_id}
        ).scalars()
    )
    if body.count > len(entries):
        raise HTTPException(422, "Hi ha menys participants que guanyadors demanats.")
    selected = SystemRandom().sample(entries, body.count)
    db.session.execute(
        text("UPDATE raffle_entry SET winner_position=:position WHERE id=:id"),
        [{"id": entry, "position": pos} for pos, entry in enumerate(selected, 1)],
    )
    db.session.execute(
        text("UPDATE raffle SET drawn_at=now() WHERE id=:id"), {"id": raffle_id}
    )
    db.session.commit()
    return {"count": len(selected)}


def mail_field(value):
    """Escape a value for the positional, comma-separated mail fields."""
    return escape(" ".join(value.replace(",", " ").split()))


@router.post("/{raffle_id}/notify", dependencies=[Depends(manager)])
def notify(raffle_id: int, body: Notice):
    """Email every winner of a drawn raffle how to collect the prize.

    Not idempotent on purpose: organizers can resend after fixing the message
    or when delivery failed. The admin asks for confirmation before resending.
    """
    from generated_src.lleida_hack_mail_api_client.models.mail_create import (
        MailCreate,
    )

    from src.impl.Mail.client import MailClient

    raffle = db.session.execute(
        text("SELECT name, drawn_at FROM raffle WHERE id=:id"), {"id": raffle_id}
    ).first()
    if raffle is None:
        raise HTTPException(404, "Sorteig inexistent.")
    if raffle.drawn_at is None:
        raise HTTPException(409, "Encara no s’ha fet el sorteig.")
    winners = db.session.execute(
        text("""
        SELECT name, email FROM raffle_entry
        WHERE raffle_id=:id AND winner_position IS NOT NULL
        ORDER BY winner_position
    """),
        {"id": raffle_id},
    ).all()
    # Release the connection before talking to the mail service.
    db.session.commit()
    client = MailClient()
    try:
        template = client.get_template_by_name(WINNER_TEMPLATE)
    except Exception:  # noqa: BLE001 -- mail service unreachable
        template = None
    if not template or not getattr(template, "id", None):
        raise HTTPException(503, "Falta la plantilla de correu dels guanyadors.")
    # The message is the last positional field, so it may contain commas.
    message = "<br>".join(escape(line) for line in body.message.splitlines())
    sent, failed = [], []
    for winner in winners:
        try:
            mail = client.create_mail(
                MailCreate(
                    template_id=template.id,
                    subject=f"Has guanyat el {raffle.name}!",
                    fields=",".join(
                        [mail_field(winner.name), mail_field(raffle.name), message]
                    ),
                    receiver_mail=winner.email,
                )
            )
            response = client.send_mail_by_id(mail.id)
            status = getattr(response, "status_code", 200)
            if not 200 <= int(status) < 300:
                raise RuntimeError(f"mail status {status}")
            sent.append(winner.email)
        except Exception:  # noqa: BLE001 -- report per winner, keep sending
            logger.warning("Raffle winner mail failed raffle=%s", raffle_id)
            failed.append(winner.email)
    return {"sent": sent, "failed": failed}
