# ruff: noqa: F811
"""Judging day: re-queueing late teams, absences, live estimates, Ribó nominations."""

from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session

from src.impl.Company.model import Company
from src.impl.CompanyPortal.model import PortalAccount, PortalGrant
from src.impl.Operations.model import ChallengeVote, EventOperations, Presentation
from src.utils.security import get_password_hash
from tests.test_tickets_vouchers import accept, user_code  # noqa: F401


@pytest.fixture
def day(client, create_user, create_event, create_group, accept, engine):
    admin, staff = create_user(role="organizer"), create_user(role="lleidahacker")
    members = [create_user() for _ in range(3)]
    event = create_event(members)
    groups = [create_group(event, [m]) for m in members]
    badges = []
    for member in members:
        accept(admin, event, member)
        badge = client.post(
            f"/v1/event/{event}/vouchers/generate",
            headers=admin.headers,
            json={"count": 1},
        ).json()["vouchers"][0]["code"]
        client.put(
            f"/v1/event/{event}/vouchers/{badge}/assign/{user_code(engine, member)}",
            headers=staff.headers,
        )
        badges.append(badge)
    base = f"/v1/operations/{event}"
    config = client.get(base + "/manage", headers=admin.headers).json()
    config.update(
        phase="judging",
        challenges_released=True,
        slot_minutes=5,
        rooms=[{"id": "one", "title": "Room One"}, {"id": "mlh", "title": "MLH"}],
    )
    assert (
        client.put(
            base + "/config",
            headers=admin.headers,
            json={"version": config["version"], "config": config, "reason": "Day"},
        ).status_code
        == 200
    )
    soon = datetime.now(UTC) - timedelta(minutes=1)
    with Session(engine) as session:
        for i, group in enumerate(groups):
            session.add(
                ChallengeVote(
                    event_id=event, group_id=group.id, challenge="one", ribo_prize=i < 2
                )
            )
            for room in ("one", "mlh"):
                session.add(
                    Presentation(
                        event_id=event,
                        group_id=group.id,
                        room=room,
                        track=room,
                        position=i,
                        scheduled_at=soon + timedelta(minutes=5 * i),
                    )
                )
        ids = {}
        for name, rooms in (("Company", ["one"]), ("Ribo jury", ["josep-maria-ribo"])):
            company = Company(name=name)
            session.add(company)
            session.flush()
            account = PortalAccount(
                company_id=company.id,
                email=f"{name.replace(' ', '')}@example.test".lower(),
                password_hash=get_password_hash("CompanyTest2026!"),
            )
            session.add(account)
            session.flush()
            session.add(PortalGrant(account_id=account.id, event_id=event, rooms=rooms))
            ids[name] = account.email
        session.commit()

    def login(email):
        token = client.post(
            "/v1/company-portal/login",
            json={"email": email, "password": "CompanyTest2026!"},
        ).json()["access_token"]
        return {"Authorization": "Bearer " + token}

    def scan(i, room="one"):
        return client.post(
            base + "/scan",
            headers=staff.headers,
            json={
                "operation_id": str(uuid4()),
                "kind": "judging_start",
                "code": badges[i],
                "target": room,
            },
        )

    def turns():
        with Session(engine) as session:
            return {
                (p.group_id, p.room): p.state
                for p in session.query(Presentation).filter_by(event_id=event)
            }

    return {
        "admin": admin,
        "event": event,
        "base": base,
        "groups": [g.id for g in groups],
        "scan": scan,
        "turns": turns,
        "company": login(ids["Company"]),
        "jury": login(ids["Ribo jury"]),
        "engine": engine,
    }


def test_late_team_returns_to_queue_and_can_present_elsewhere(client, day):
    a, b, _c = day["groups"]
    # Team A is next in room one but does not show up; team B walks in instead.
    with Session(day["engine"]) as session:
        turn = session.query(Presentation).filter_by(group_id=a, room="one").one()
        turn.state = "called"
        session.commit()
    entered = day["scan"](1)
    assert entered.status_code == 200, entered.text
    state = day["turns"]()
    assert state[(b, "one")] == "presenting"
    # A is back at the head of the queue (called again, it is still first).
    assert state[(a, "one")] in {"waiting", "called"}
    # A called for room one can still be scanned into MLH: its call is released.
    with Session(day["engine"]) as session:
        turn = session.query(Presentation).filter_by(group_id=a, room="one").one()
        turn.state = "called"
        session.commit()
    mlh = day["scan"](0, "mlh")
    assert mlh.status_code == 200, mlh.text
    state = day["turns"]()
    assert state[(a, "mlh")] == "presenting"
    assert state[(a, "one")] == "waiting"
    # No team is ever called or presenting in two rooms at once.
    active = [g for (g, _room), s in state.items() if s in {"called", "presenting"}]
    assert len(active) == len(set(active))


def test_company_marks_absent_and_estimates_slip(client, day):
    a, _b, c = day["groups"]
    portal = client.get(
        f"/v1/company-portal/events/{day['event']}", headers=day["company"]
    ).json()
    turn = next(
        p for p in portal["presentations"] if p["group_id"] == c and p["room"] == "one"
    )
    # Nobody has entered yet: the room's queue starts now, not in the past.
    first = next(
        p for p in portal["presentations"] if p["group_id"] == a and p["room"] == "one"
    )
    assert datetime.fromisoformat(first["scheduled_at"]) >= datetime.now(
        UTC
    ) - timedelta(seconds=5)
    absent = client.post(
        f"/v1/company-portal/events/{day['event']}/presentations/{turn['id']}/action",
        headers=day["company"],
        json={
            "action": "absent",
            "version": turn["version"],
            "operation_id": str(uuid4()),
        },
    )
    assert absent.status_code == 200, absent.text
    assert day["turns"]()[(c, "one")] == "absent"
    public = client.get(day["base"] + "/public").json()
    times = [
        datetime.fromisoformat(p["scheduled_at"])
        for p in public["presentations"]
        if p["room"] == "one" and p["state"] in {"waiting", "called"}
    ]
    assert times == sorted(times) and times[0] >= datetime.now(UTC) - timedelta(
        seconds=5
    )


def test_company_nominates_one_ribo_candidate_at_any_time(client, day):
    a, b, c = day["groups"]
    url = f"/v1/company-portal/events/{day['event']}/ribo-candidate"
    assert (
        client.put(url, headers=day["company"], json={"group_id": c}).status_code == 422
    )
    assert client.put(url, headers=day["jury"], json={"group_id": a}).status_code == 409
    # Nobody presented yet: nominating does not wait for every entrant.
    chosen = client.put(url, headers=day["company"], json={"group_id": a})
    assert chosen.status_code == 200, chosen.text
    assert day["turns"]()[(a, "josep-maria-ribo")] == "called"
    jury = client.get(
        f"/v1/company-portal/events/{day['event']}", headers=day["jury"]
    ).json()
    assert [p["id"] for p in jury["projects"]] == [a]
    # Changing the candidate swaps the pending demo turn.
    assert (
        client.put(url, headers=day["company"], json={"group_id": b}).status_code == 200
    )
    state = day["turns"]()
    assert (a, "josep-maria-ribo") not in state
    # B is queued for the demo (called once it is free from its company room).
    assert state[(b, "josep-maria-ribo")] in {"waiting", "called"}
    portal = client.get(
        f"/v1/company-portal/events/{day['event']}", headers=day["company"]
    ).json()
    assert portal["ribo_candidate_id"] == b and portal["can_nominate_ribo"]
    # Saving the event configuration from Gestió keeps the nominations.
    config = client.get(day["base"] + "/manage", headers=day["admin"].headers).json()
    saved = client.put(
        day["base"] + "/config",
        headers=day["admin"].headers,
        json={"version": config["version"], "config": config, "reason": "Edit"},
    )
    assert saved.status_code == 200, saved.text
    with Session(day["engine"]) as session:
        stored = session.get(EventOperations, day["event"]).config
        assert list(stored["ribo_candidates"].values()) == [b]
    # Once the demo started the candidate is locked.
    with Session(day["engine"]) as session:
        turn = (
            session.query(Presentation)
            .filter_by(group_id=b, room="josep-maria-ribo")
            .one()
        )
        turn.state = "presenting"
        session.commit()
    assert (
        client.put(url, headers=day["company"], json={"group_id": a}).status_code == 409
    )
