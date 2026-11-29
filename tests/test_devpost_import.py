import csv
import io
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from src.impl.Operations.model import EventOperations, Presentation


@pytest.fixture
def setup_import(client, create_user, create_event, create_group):
    organizer = create_user(role="organizer")
    hacker = create_user()
    event = create_event([hacker])
    group = create_group(event, [hacker])
    base = f"/v1/operations/{event}"
    config = client.get(base + "/manage", headers=organizer.headers).json()
    start = datetime.now(UTC) + timedelta(hours=1)
    config.update(
        challenges=[{"id": "c1", "title": "Challenge", "published": True}],
        rooms=[{"id": "c1", "title": "Room 1"}, {"id": "mlh", "title": "MLH"}],
        judging_start=start.isoformat(),
        judging_end=(start + timedelta(hours=2)).isoformat(),
        phase="hacking",
    )
    response = client.put(
        base + "/config",
        headers=organizer.headers,
        json={
            "version": config["version"],
            "config": config,
            "reason": "Prepare import",
        },
    )
    assert response.status_code == 200, response.text
    return organizer, hacker, event, group, base


def payload(code, **overrides):
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(
        [
            "Project URL",
            "Project Title",
            "HackEPS Team Code",
            "Challenge",
            "MLH",
            "Status",
        ]
    )
    writer.writerow(
        [
            "https://devpost.com/software/tractor",
            "Tractor, smart farming",
            code,
            "Challenge",
            "Yes",
            "Submitted",
        ]
    )
    writer.writerow(
        [
            "https://devpost.com/software/draft",
            "Draft",
            "unknown",
            "other",
            "No",
            "Draft",
        ]
    )
    return {"csv_text": "\ufeff" + stream.getvalue(), **overrides}


def commit(client, organizer, base, body):
    preview = client.post(
        base + "/devpost/preview", headers=organizer.headers, json=body
    )
    assert preview.status_code == 200, preview.text
    plan = preview.json()
    data = {
        **body,
        "preview_digest": plan["digest"],
        "operation_id": str(uuid4()),
        "reason": "Final submitted projects",
    }
    return (
        client.post(base + "/devpost/import", headers=organizer.headers, json=data),
        data,
        plan,
    )


def test_import_preview_replay_reimport_and_audit(client, setup_import, engine):
    o, h, event, group, base = setup_import
    body = payload(group.code)
    response, data, plan = commit(client, o, base, body)
    assert plan["ready"] and plan["count"] == 1
    assert plan["rows"][1]["action"] == "skip"
    assert response.status_code == 200, response.text
    assert response.json()["created_turns"] == 2
    assert (
        client.post(base + "/devpost/import", headers=o.headers, json=data).json()
        == response.json()
    )
    with engine.begin() as conn:
        conn.execute(
            text(
                "UPDATE event_presentation SET pinned=1, state='called', version=3 WHERE event_id=:event"
            ),
            {"event": event},
        )
    response, _, plan = commit(client, o, base, body)
    assert response.status_code == 200, response.text
    assert response.json()["created_turns"] == 0
    assert plan["rows"][0]["queue_action"] == "preserve"
    turns = client.get(base + "/manage", headers=o.headers).json()["presentations"]
    assert len(turns) == 2 and all(
        t["state"] == "called" and t["pinned"] == 1 and t["version"] == 3 for t in turns
    )
    logs = client.get(base + "/audit?action=devpost.import", headers=o.headers).json()
    assert len(logs) == 2
    assert logs[0]["details"]["reason"] == "Final submitted projects"
    assert client.get(base + "/devpost/projects", headers=h.headers).status_code == 403
    assert (
        client.post(base + "/devpost/preview", headers=h.headers, json=body).status_code
        == 403
    )
    assert (
        client.post(base + "/devpost/import", headers=h.headers, json=data).status_code
        == 403
    )
    projects = client.get(base + "/devpost/projects", headers=o.headers).json()
    assert len(projects) == 1 and projects[0]["group_id"] == group.id


@pytest.mark.parametrize(
    "change",
    ["duplicate", "challenge", "url", "mlh", "status", "missing_status"],
)
def test_invalid_rows_block_atomic_import(client, setup_import, change):
    o, _, _, group, base = setup_import
    body = payload(group.code)
    if change == "duplicate":
        body["csv_text"] += body["csv_text"].splitlines()[1] + "\n"
    elif change == "challenge":
        body["challenges"] = {"Challenge": "unconfigured"}
    elif change == "url":
        body["csv_text"] = body["csv_text"].replace(
            "https://devpost.com/software/tractor", "javascript:alert(1)"
        )
    elif change == "mlh":
        body["csv_text"] = body["csv_text"].replace(",Yes,", ",maybe,")
    elif change == "status":
        body["completed_statuses"] = ["not-a-real-status"]
    else:
        body["columns"] = {"status": ""}
    response, _, plan = commit(client, o, base, body)
    assert not plan["ready"]
    assert response.status_code == 422, response.text
    assert client.get(base + "/devpost/projects", headers=o.headers).json() == []
    assert client.get(base + "/manage", headers=o.headers).json()["presentations"] == []


def test_unrelated_state_version_bump_keeps_preview_valid(client, setup_import, engine):
    o, _, event, group, base = setup_import
    body = payload(group.code)
    first = client.post(base + "/devpost/preview", headers=o.headers, json=body).json()
    with engine.begin() as conn:
        conn.execute(
            text("UPDATE event_operations SET version=version+1 WHERE event_id=:id"),
            {"id": event},
        )
    second = client.post(base + "/devpost/preview", headers=o.headers, json=body)
    assert second.json()["digest"] == first["digest"]
    assert second.json()["version"] == first["version"] + 1
    response = client.post(
        base + "/devpost/import",
        headers=o.headers,
        json={
            **body,
            "preview_digest": first["digest"],
            "operation_id": str(uuid4()),
            "reason": "Final export",
        },
    )
    assert response.status_code == 200, response.text
    assert response.json()["imported"] == 1


@pytest.mark.parametrize("change", ["config", "team"])
def test_preview_detects_stale_config_and_team_state(
    client, setup_import, engine, change
):
    o, _, event, group, base = setup_import
    body = payload(group.code)
    plan = client.post(base + "/devpost/preview", headers=o.headers, json=body).json()
    with Session(engine) as session:
        if change == "config":
            row = session.get(EventOperations, event)
            challenges = [{**c, "published": False} for c in row.config["challenges"]]
            row.config = {**row.config, "challenges": challenges}
        else:
            session.add(
                Presentation(event_id=event, group_id=group.id, room="c1", track="c1")
            )
        session.commit()
    response = client.post(
        base + "/devpost/import",
        headers=o.headers,
        json={
            **body,
            "preview_digest": plan["digest"],
            "operation_id": str(uuid4()),
            "reason": "Final export",
        },
    )
    assert response.status_code == 409
    assert client.get(base + "/devpost/projects", headers=o.headers).json() == []


def test_semicolon_custom_columns_and_explicit_complete_export(client, setup_import):
    o, _, _, group, base = setup_import
    body = {
        "csv_text": f'Link;Name;Code;Track\nhttps://devpost.com/software/new;"A multiline\nproject";{group.code};Agriculture\n',
        "columns": {
            "url": "Link",
            "title": "Name",
            "team": "Code",
            "challenge": "Track",
        },
        "challenges": {"Agriculture": "c1"},
        "completed_only": True,
    }
    response, _, _ = commit(client, o, base, body)
    assert response.status_code == 200, response.text
    assert response.json()["created_turns"] == 1
    assert client.post(base + "/schedule", headers=o.headers).status_code == 200
    turns = client.get(base + "/manage", headers=o.headers).json()["presentations"]
    assert len(turns) == 1 and turns[0]["scheduled_at"]


def test_relink_is_rejected_and_mlh_changes_preserve_queue(
    client, setup_import, create_user, create_group
):
    o, _, event, group, base = setup_import
    assert commit(client, o, base, payload(group.code))[0].status_code == 200
    other = create_group(event, [create_user()])
    response, _, plan = commit(client, o, base, payload(other.code))
    assert response.status_code == 422 and not plan["ready"]
    body = payload(group.code)
    body["csv_text"] = body["csv_text"].replace(",Yes,", ",No,")
    response, _, plan = commit(client, o, base, body)
    assert response.status_code == 200
    assert any("differs" in w for w in plan["rows"][0]["warnings"])
    assert (
        len(client.get(base + "/manage", headers=o.headers).json()["presentations"])
        == 2
    )


def test_csv_structure_and_limits(client, setup_import):
    o, _, _, _, base = setup_import
    for csv_text in [
        "",
        "a,a\n1,2",
        "a,b\n1,2,3",
        "a,b\n\x00,2",
        "a\n" + "row\n" * 2001,
    ]:
        response = client.post(
            base + "/devpost/preview", headers=o.headers, json={"csv_text": csv_text}
        )
        assert response.status_code == 422, response.text


def test_optional_project_details_preserved_and_unsafe_links_rejected(
    client, setup_import, engine
):
    organizer, _, event, group, base = setup_import
    rows = list(
        csv.reader(io.StringIO(payload(group.code)["csv_text"].lstrip("\ufeff")))
    )
    rows[0] += ["Description", "Repository", "Demo"]
    rows[1] += [
        "Accessible farm dashboard",
        "https://github.com/example/demo",
        "https://example.com/demo",
    ]
    rows[2] += ["", "", ""]
    stream = io.StringIO()
    csv.writer(stream).writerows(rows)
    body = {"csv_text": stream.getvalue()}
    response, _, _ = commit(client, organizer, base, body)
    assert response.status_code == 200, response.text
    response, _, _ = commit(client, organizer, base, payload(group.code))
    assert response.status_code == 200, response.text
    with engine.connect() as conn:
        stored = conn.execute(
            text(
                "SELECT description, repository_url, demo_url FROM event_devpost_project WHERE event_id=:id"
            ),
            {"id": event},
        ).one()
        assert tuple(stored) == tuple(rows[1][-3:])
    for invalid in (
        "javascript:alert(1)",
        "https://[broken",
        "https://user:password@example.com",
    ):
        rows[1][-1] = invalid
        stream = io.StringIO()
        csv.writer(stream).writerows(rows)
        preview = client.post(
            base + "/devpost/preview",
            headers=organizer.headers,
            json={"csv_text": stream.getvalue()},
        )
        assert preview.status_code == 200
        assert not preview.json()["ready"]


def test_devpost_export_and_team_prize_in_company_portal(client, setup_import, engine):
    from sqlalchemy.orm import Session

    from src.impl.Company.model import Company
    from src.impl.CompanyPortal.model import PortalInvitation
    from src.impl.Operations.model import EventOperations

    admin, hacker, event, group, base = setup_import
    config = client.get(base + "/manage", headers=admin.headers).json()
    controls = client.put(
        base + "/challenge-controls",
        headers=admin.headers,
        json={
            "version": config["version"],
            "challenges_released": True,
            "challenge_votes_open": True,
            "reason": "Enable team choices",
        },
    )
    assert controls.status_code == 200
    choice = base + f"/teams/{group.id}/challenge-vote"
    for version, prize in enumerate([False, True, False, True]):
        saved = client.put(
            choice,
            headers=hacker.headers,
            json={"challenge": "c1", "ribo_prize": prize, "version": version},
        )
        assert saved.status_code == 200 and saved.json()["ribo_prize"] == prize
    repo = "https://github.com/example/project"
    site = "https://example.org/demo"
    gallery = "https://example.org/photo.jpg"
    video = "https://example.org/video"
    description = "Project overview\n" * 800
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(
        [
            "Project Title",
            "Submission Url",
            "Project Status",
            "About The Project",
            '"Try it out" Links',
            "Video Demo Link",
            "Image Gallery URLs",
            "Built With",
            "Additional Team Member Count",
            "Team Member 1 First Name",
            "Team Member 1 Last Name",
            "Team Member 1 Email",
            "...",
            "TeamID",
        ]
    )
    writer.writerow(
        [
            "Project",
            "https://hackeps-test.devpost.com/submissions/123-project",
            "Submitted (Gallery/Visible)",
            description,
            f"{repo}, {site}",
            video,
            gallery,
            "Python",
            2,
            *(["First", "Last", "private@example.test"] * 2),
            group.code,
        ]
    )
    writer.writerow(["Draft", "", "Draft", "", "", "", "", "", 0, ""])
    response, _, plan = commit(client, admin, base, {"csv_text": stream.getvalue()})
    assert response.status_code == 200 and plan["count"] == 1
    # Prize entrants present first in their company room; the Ribó demo turn
    # only appears once a company nominates them.
    assert response.json()["created_turns"] == 1
    assert (
        commit(client, admin, base, {"csv_text": stream.getvalue()})[0].json()[
            "created_turns"
        ]
        == 0
    )
    schedule = client.post(base + "/schedule", headers=admin.headers).json()
    assert {p["room"] for p in schedule["presentations"]} == {"c1"}
    with Session(engine) as session:
        company = Company(name="Test company")
        session.add(company)
        session.flush()
        company_id = company.id
        state = session.get(EventOperations, event)
        state.config = {**state.config, "phase": "judging"}
        session.commit()
    invite = client.post(
        f"/v1/company-portal/manage/{event}/invite",
        headers=admin.headers,
        json={
            "company_id": company_id,
            "email": "judges@example.test",
            "rooms": ["c1"],
            "operation_id": str(uuid4()),
        },
    )
    assert invite.status_code == 200
    with Session(engine) as session:
        token = session.get(PortalInvitation, invite.json()["id"]).delivery_url.split(
            "#invite="
        )[1]
    login = client.post(
        "/v1/company-portal/setup",
        json={"token": token, "password": "CompanyTest2026!"},
    )
    snapshot = client.get(
        f"/v1/company-portal/events/{event}",
        headers={"Authorization": "Bearer " + login.json()["access_token"]},
    )
    (project,) = snapshot.json()["projects"]
    assert project["id"] == group.id and project["ribo_prize"] is True
    assert project["materials"] == {
        "try_links": [repo, site],
        "gallery": [gallery],
        "technologies": "Python",
    }
    assert (
        project["demo_url"] == video and project["description"] == description.strip()
    )
    assert "private@example.test" not in snapshot.text


@pytest.mark.parametrize("prefix", ["", "#"])
def test_team_code_with_or_without_hash(client, setup_import, prefix):
    admin, _, _, group, base = setup_import
    response, _, plan = commit(
        client, admin, base, payload(prefix + group.code.removeprefix("#"))
    )
    assert response.status_code == 200
    assert plan["rows"][0]["group_id"] == group.id


@pytest.mark.parametrize("code", ["", "wrongcode"])
def test_unmatched_import_and_manual_assignment(client, setup_import, code):
    admin, member, _, group, base = setup_import
    body = payload(code)
    response, _, plan = commit(client, admin, base, body)
    assert response.status_code == 200 and response.json()["pending"] == 1
    assert (
        plan["rows"][0]["action"] == "pending" and response.json()["created_turns"] == 0
    )
    assert commit(client, admin, base, body)[0].status_code == 200
    (project,) = client.get(base + "/devpost/projects", headers=admin.headers).json()
    assert project["group_id"] is None
    url = base + f"/devpost/projects/{project['id']}/team"
    assignment = {"group_id": group.id, "challenge": "c1"}
    assert client.put(url, headers=member.headers, json=assignment).status_code == 403
    for _ in range(2):
        assert (
            client.put(url, headers=admin.headers, json=assignment).status_code == 200
        )
    assert commit(client, admin, base, body)[0].json()["pending"] == 0
    assert (
        len(client.get(base + "/manage", headers=admin.headers).json()["presentations"])
        == 2
    )
