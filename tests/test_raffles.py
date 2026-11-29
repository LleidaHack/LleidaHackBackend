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
