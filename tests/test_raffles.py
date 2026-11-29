def test_raffle_lifecycle(client, create_user):
    admin = create_user("admin").headers
    hacker = create_user().headers
    path = "/v1/raffles"
    assert client.get(path + "/manage").status_code == 401
    assert client.post(path, json={"name": "Test"}, headers=hacker).status_code == 403
    new = client.post(path, json={"name": "Sorteig de prova"}, headers=admin)
    assert new.status_code == 201
    raffle = f"{path}/{new.json()['id']}"
    entry = {
        "name": "Anna Garcia",
        "email": "Anna@example.org",
        "phone": "+34 600 000 000",
        "postal_code": "25001",
        "city": "Lleida",
    }
    assert client.post(raffle + "/entries", json=entry).status_code == 201
    entry["email"] = entry["email"].lower()
    assert client.post(raffle + "/entries", json=entry).status_code == 201

    def draw(count):
        return client.post(raffle + "/draw", headers=admin, json={"count": count})

    assert draw(2).status_code == 422
    entry["email"] = "segona@example.org"
    assert client.post(raffle + "/entries", json=entry).status_code == 201
    assert draw(2).status_code == 200
    result = client.get(path + "/manage", headers=admin).json()[0]
    assert result["entries"] == 2
    assert {w["email"] for w in result["winners"]} == {
        "anna@example.org",
        "segona@example.org",
    }
    listed = client.get(raffle + "/entries", headers=admin)
    assert listed.status_code == 200
    assert [e["email"] for e in listed.json()] == [
        "anna@example.org",
        "segona@example.org",
    ]
    assert {e["winner_position"] for e in listed.json()} == {1, 2}
    assert listed.json()[0]["city"] == "Lleida"
    assert client.get(raffle + "/entries").status_code == 401
    assert client.get(raffle + "/entries", headers=hacker).status_code == 403
    assert client.get(path + "/999999/entries", headers=admin).status_code == 404
    assert draw(1).status_code == 409
    assert client.post(raffle + "/entries", json=entry).status_code == 409
    assert client.get(path).json()[0].keys() == {"id", "name", "theme", "drawn_at"}


def test_only_coffee_omits_city(client, engine):
    from sqlalchemy import text

    with engine.begin() as connection:
        ids = dict(
            connection.execute(
                text(
                    "INSERT INTO raffle (name, theme) VALUES ('Batalla', 'coffee'), ('JCA', 'cinema') RETURNING theme, id"
                )
            ).all()
        )
    entry = {
        "name": "Prova Cafès",
        "email": "prova@example.org",
        "phone": "600000000",
        "postal_code": "25001",
    }
    assert (
        client.post(f"/v1/raffles/{ids['cinema']}/entries", json=entry).status_code
        == 422
    )
    for extra in ({}, {"email": "antic@example.org", "city": "Valls"}):
        assert (
            client.post(
                f"/v1/raffles/{ids['coffee']}/entries", json=entry | extra
            ).status_code
            == 201
        )
    with engine.connect() as connection:
        assert connection.execute(
            text("SELECT city FROM raffle_entry")
        ).scalars().all() == ["", ""]


def test_jca_requires_explicit_acceptance(client, engine):
    from sqlalchemy import text

    with engine.begin() as connection:
        raffle_id = connection.execute(
            text(
                "INSERT INTO raffle (name, theme) VALUES ('JCA', 'cinema') RETURNING id"
            )
        ).scalar_one()
    path = f"/v1/raffles/{raffle_id}/entries"
    entry = {
        "name": "Prova JCA",
        "email": "jca@example.org",
        "phone": "600000000",
        "postal_code": "25001",
        "city": "Lleida",
    }
    for extra in ({}, {"accepted_terms": False}, {"accepted_terms": "yes"}):
        assert client.post(path, json=entry | extra).status_code == 422
    assert client.post(path, json=entry | {"accepted_terms": True}).status_code == 201
    with engine.connect() as connection:
        version, accepted = connection.execute(
            text("SELECT accepted_terms_version, terms_accepted_at FROM raffle_entry")
        ).one()
        assert version == "jca-hackeps-2026-v1"
        assert accepted is not None

    second = entry | {"email": "updated@example.org", "accepted_terms": True}
    advertised = client.get("/v1/raffles").json()[0]["terms_version"]
    assert advertised == "jca-hackeps-2026-v2"
    assert (
        client.post(path, json=second | {"terms_version": advertised}).status_code
        == 201
    )
    with engine.connect() as connection:
        assert (
            connection.execute(
                text(
                    "SELECT accepted_terms_version FROM raffle_entry WHERE email='updated@example.org'"
                )
            ).scalar_one()
            == advertised
        )


def test_notify_emails_every_winner(client, create_user, monkeypatch):
    from types import SimpleNamespace

    from src.impl.Mail.client import MailClient

    created, sent = [], []
    monkeypatch.setattr(
        MailClient,
        "get_template_by_name",
        lambda self, name: SimpleNamespace(id=77) if name == "raffle_winner" else None,
    )

    def create(self, mail):
        created.append(mail)
        return SimpleNamespace(id=len(created))

    def send(self, mail_id):
        if created[mail_id - 1].receiver_mail == "falla@example.org":
            return SimpleNamespace(status_code=500)
        sent.append(mail_id)
        return SimpleNamespace(status_code=200)

    monkeypatch.setattr(MailClient, "create_mail", create)
    monkeypatch.setattr(MailClient, "send_mail_by_id", send)
    admin = create_user("admin").headers
    raffle_id = client.post(
        "/v1/raffles", json={"name": "Sorteig, JCA"}, headers=admin
    ).json()["id"]
    path = f"/v1/raffles/{raffle_id}"
    for name, email in [
        ("Anna, Garcia <b>", "anna@example.org"),
        ("Pere", "falla@example.org"),
        ("Laia", "laia@example.org"),
    ]:
        entry = {
            "name": name,
            "email": email,
            "phone": "600000000",
            "postal_code": "25001",
            "city": "Lleida",
        }
        assert client.post(path + "/entries", json=entry).status_code == 201
    message = {"message": "Passa per l'estand, a la planta 1.\nPorta el DNI <ok>"}
    assert client.post(path + "/notify", json=message, headers=admin).status_code == 409
    assert (
        client.post(path + "/draw", json={"count": 2}, headers=admin).status_code == 200
    )
    assert client.post(path + "/notify", json=message).status_code == 401
    assert (
        client.post(
            path + "/notify", json={"message": "curt"}, headers=admin
        ).status_code
        == 422
    )
    result = client.post(path + "/notify", json=message, headers=admin)
    assert result.status_code == 200
    winners = {
        e["email"]
        for e in client.get(path + "/entries", headers=admin).json()
        if e["winner_position"]
    }
    body = result.json()
    assert set(body["sent"]) | set(body["failed"]) == winners
    assert body["failed"] == (
        ["falla@example.org"] if "falla@example.org" in winners else []
    )
    assert {m.receiver_mail for m in created} == winners
    for mail in created:
        assert mail.template_id == 77
        assert mail.subject == "Has guanyat el Sorteig, JCA!"
        name, raffle, rest = mail.fields.split(",", 2)
        assert "," not in name and "<" not in name
        assert raffle == "Sorteig JCA"
        assert rest == (
            "Passa per l&#x27;estand, a la planta 1.<br>Porta el DNI &lt;ok&gt;"
        )

    monkeypatch.setattr(MailClient, "get_template_by_name", lambda self, name: None)
    assert client.post(path + "/notify", json=message, headers=admin).status_code == 503
