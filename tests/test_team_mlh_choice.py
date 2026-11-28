import csv
import io

from test_challenge_votes import control, voting  # noqa: F401
from test_devpost_import import commit, setup_import  # noqa: F401


def test_team_can_also_take_mlh_challenge(client, voting):  # noqa: F811
    o, member, teammate, _, _, group, base = voting
    endpoint = base + f"/teams/{group.id}/challenge-vote"
    assert control(client, o, base, True, True).status_code == 200
    assert client.get(endpoint, headers=member.headers).json()["mlh"] is False
    saved = client.put(
        endpoint,
        headers=member.headers,
        json={"challenge": "one", "mlh": True, "version": 0},
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["mlh"] is True and saved.json()["version"] == 1
    # Older clients that omit the field keep the team's MLH choice.
    kept = client.put(
        endpoint, headers=teammate.headers, json={"challenge": "two", "version": 1}
    )
    assert kept.json()["mlh"] is True and kept.json()["choice"] == "two"
    # Toggling only MLH is a real change and is audited.
    off = client.put(
        endpoint,
        headers=teammate.headers,
        json={"challenge": "two", "mlh": False, "version": 2},
    )
    assert off.json()["mlh"] is False and off.json()["version"] == 3
    on = client.put(
        endpoint,
        headers=member.headers,
        json={"challenge": "two", "mlh": True, "version": 3},
    )
    assert on.json()["mlh"] is True
    result = client.get(base + "/challenge-votes", headers=o.headers).json()
    assert result["mlh"] == 1 and result["teams"][0]["mlh"] is True
    audit = client.get(base + "/audit?action=challenge.vote", headers=o.headers).json()
    assert audit[0]["details"]["mlh"] is True
    assert audit[0]["details"]["previous_mlh"] is False
    # MLH is a checkbox, never the main challenge.
    assert (
        client.put(
            endpoint,
            headers=member.headers,
            json={"challenge": "mlh", "version": 4},
        ).status_code
        == 422
    )


def test_devpost_import_uses_team_mlh_choice_without_mlh_column(
    client,
    setup_import,  # noqa: F811
):
    o, hacker, _event, group, base = setup_import
    config = client.get(base + "/manage", headers=o.headers).json()
    assert (
        client.put(
            base + "/challenge-controls",
            headers=o.headers,
            json={
                "version": config["version"],
                "challenges_released": True,
                "challenge_votes_open": True,
                "reason": "Enable team choices",
            },
        ).status_code
        == 200
    )
    saved = client.put(
        base + f"/teams/{group.id}/challenge-vote",
        headers=hacker.headers,
        json={"challenge": "c1", "mlh": True, "version": 0},
    )
    assert saved.status_code == 200, saved.text
    stream = io.StringIO()
    writer = csv.writer(stream)
    writer.writerow(["Project URL", "Project Title", "HackEPS Team Code", "Status"])
    writer.writerow(
        ["https://devpost.com/software/tractor", "Tractor", group.code, "Submitted"]
    )
    response, _, plan = commit(client, o, base, {"csv_text": stream.getvalue()})
    assert response.status_code == 200, response.text
    assert plan["rows"][0]["mlh"] is True and plan["rows"][0]["challenge"] == "c1"
    turns = client.get(base + "/manage", headers=o.headers).json()["presentations"]
    assert sorted(t["track"] for t in turns) == ["c1", "mlh"]
