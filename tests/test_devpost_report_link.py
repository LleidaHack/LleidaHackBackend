"""Devpost's organizer report: link projects to teams by code or member email."""

import csv
import io

from test_devpost_import import commit, setup_import  # noqa: F401

HEADERS = [
    "Project Title",
    "Submission Url",
    "Project Status",
    "Opt-In Prizes",
    "Submitter First Name",
    "Submitter Last Name",
    "Submitter Email",
    "Team",
    "Repte",
    "Additional Team Member Count",
    "Team Member 1 First Name",
    "Team Member 1 Last Name",
    "Team Member 1 Email",
    "...",
]


def report(*rows):
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(HEADERS)
    for row in rows:
        writer.writerow(row)
    return stream.getvalue()


def test_report_links_by_code_or_email_maps_company_and_mlh_opt_in(
    client,
    create_user,
    create_group,
    setup_import,  # noqa: F811
):
    o, _hacker, event, group, base = setup_import
    other = create_user()
    second = create_group(event, [other])
    config = client.get(base + "/manage", headers=o.headers).json()
    config["challenges"][0]["company"] = "La Paeria"
    assert (
        client.put(
            base + "/config",
            headers=o.headers,
            json={"version": config["version"], "config": config, "reason": "Company"},
        ).status_code
        == 200
    )
    csv_text = report(
        # Valid code, challenge given as the company name, MLH sponsor prize.
        [
            "Conviu",
            "https://hackeps.devpost.com/submissions/1-conviu",
            "Submitted (Gallery/Visible)",
            "[MLH] Best Use of Auth0, [MLH] Best Use of Vultr",
            "A",
            "B",
            "outsider@example.test",
            "#" + group.code,
            "La Paeria",
            "0",
        ],
        # Bogus code, but a team member's email belongs to a registered team.
        [
            "Second",
            "https://hackeps.devpost.com/submissions/2-second",
            "Submitted (Gallery/Visible)",
            "",
            "C",
            "D",
            "nobody@example.test",
            "Pmk@3553",
            "la paeria",
            "1",
            "E",
            "F",
            other.email.upper(),
        ],
        # Unknown people and code: stays pending for manual assignment.
        [
            "Stranger",
            "https://hackeps.devpost.com/submissions/3-stranger",
            "Submitted (Gallery/Visible)",
            "[MLH] Best Use of Gemini API",
            "G",
            "H",
            "stranger@example.test",
            "5",
            "La Paeria",
            "0",
        ],
    )
    response, _, plan = commit(client, o, base, {"csv_text": csv_text})
    assert response.status_code == 200, response.text
    first, linked, stranger = plan["rows"]
    assert first["group_id"] == group.id and first["challenge"] == "c1"
    assert first["mlh"] is True
    assert linked["group_id"] == second.id and linked["challenge"] == "c1"
    assert linked["mlh"] is False
    assert any("participant email" in w for w in linked["warnings"])
    assert stranger["action"] == "pending" and stranger["group_id"] is None
    assert "stranger@example.test" not in str(plan)
    turns = client.get(base + "/manage", headers=o.headers).json()["presentations"]
    assert sorted((t["group_id"], t["track"]) for t in turns) == sorted(
        [(group.id, "c1"), (group.id, "mlh"), (second.id, "c1")]
    )
