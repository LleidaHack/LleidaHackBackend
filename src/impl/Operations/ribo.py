"""Judging room for the Josep Maria Ribó prize.

Teams opt in from their challenge choice and present first in their company
room. Each company then nominates one entrant; only nominated candidates get a
turn in the prize room to demo for the Ribó jury.
"""

from fastapi import HTTPException
from fastapi_sqlalchemy import db

from src.impl.Operations.model import Presentation

ROOM_ID = "josep-maria-ribo"
OPEN_STATES = {"waiting", "called", "postponed"}


def ensure_room(state):
    rooms = state.config.get("rooms", [])
    if not any(room["id"] == ROOM_ID for room in rooms):
        state.config = {
            **state.config,
            "rooms": [
                *rooms,
                {"id": ROOM_ID, "title": "Josep Maria Ribó", "paused": False},
            ],
        }
        state.version += 1


def candidates(config):
    return {int(k): v for k, v in config.get("ribo_candidates", {}).items()}


def prize_turn(event_id, group_id):
    return (
        db.session.query(Presentation)
        .filter_by(event_id=event_id, group_id=group_id, track=ROOM_ID)
        .first()
    )


def drop_turn(state, group_id):
    """Remove a candidate's prize turn unless the demo already started."""
    turn = prize_turn(state.event_id, group_id)
    if turn is None:
        return
    if turn.state not in OPEN_STATES:
        raise HTTPException(
            409, "That team already presented to the Josep Maria Ribó jury"
        )
    db.session.delete(turn)
    state.version += 1


def nominate(state, grant_id, group_id):
    """Set (or clear with None) one company's candidate and sync prize turns."""
    chosen = candidates(state.config)
    previous = chosen.get(grant_id)
    if previous == group_id:
        return False
    others = {v for k, v in chosen.items() if k != grant_id}
    if previous is not None and previous not in others:
        drop_turn(state, previous)
    if group_id is None:
        chosen.pop(grant_id, None)
    else:
        chosen[grant_id] = group_id
        if prize_turn(state.event_id, group_id) is None:
            ensure_room(state)
            db.session.add(
                Presentation(
                    event_id=state.event_id,
                    group_id=group_id,
                    room=ROOM_ID,
                    track=ROOM_ID,
                )
            )
    state.config = {
        **state.config,
        "ribo_candidates": {str(k): v for k, v in chosen.items()},
    }
    state.version += 1
    db.session.flush()
    return True


def sync_choice(state, group_id, participating):
    """A team leaving the prize also loses any nomination and pending demo."""
    if participating:
        ensure_room(state)
        return
    chosen = candidates(state.config)
    if group_id in chosen.values():
        state.config = {
            **state.config,
            "ribo_candidates": {str(k): v for k, v in chosen.items() if v != group_id},
        }
        state.version += 1
    drop_turn(state, group_id)
