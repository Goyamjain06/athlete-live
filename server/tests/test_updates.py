import json
import random
from datetime import datetime, timezone
from uuid import UUID

import pytest

from live import LiveState, Reading, SharedUpdates
from rules import Verdict


@pytest.fixture
def live():
    return LiveState()


@pytest.fixture
def builds(live, monkeypatch):
    """The (version, until) of every update that was really built."""
    made = []
    build = live.changed_since

    def counted(version, until):
        made.append((version, until))
        return build(version, until)

    monkeypatch.setattr(live, "changed_since", counted)
    return made


def add(live, seq, athlete_id=1):
    """heart_rate carries seq, so a test can see which readings a viewer got."""
    now = datetime.now(timezone.utc)
    session = UUID(int=athlete_id)
    reading = Reading(
        athlete_id, "A", True, f"dev-{athlete_id}", session, seq, seq, 1.0, now, now, Verdict("good")
    )
    live.add([reading], None)


def points(message, athlete_id=1):
    if message is None:
        return []
    return [
        heart_rate
        for athlete in json.loads(message)["athletes"]
        if athlete["athlete_id"] == athlete_id
        for _, heart_rate, _ in athlete["trace"]
    ]


def test_viewers_that_are_up_to_date_share_one_build(live, builds):
    updates = SharedUpdates(live)
    for tick in range(1, 4):
        add(live, tick)
        results = [updates.since(tick - 1, tick) for _ in range(20)]
        assert len({id(message) for _, message in results}) == 1
        assert points(results[0][1]) == [tick]
    assert builds == [(0, 1), (1, 2), (2, 3)]


def test_nothing_new_is_no_message(live):
    add(live, 1)
    updates = SharedUpdates(live)
    assert updates.since(1, 1) == (1, None)


def test_viewer_that_fell_behind_catches_up_then_shares_again(live, builds):
    updates = SharedUpdates(live)
    fast = slow = 0
    for tick in range(1, 4):
        add(live, tick)
        fast, _ = updates.since(fast, tick)

    add(live, 4)
    fast, fast_message = updates.since(fast, 4)
    slow, slow_message = updates.since(slow, 4)
    assert points(fast_message) == [4]
    assert points(slow_message) == [1, 2, 3, 4]
    assert fast == slow

    add(live, 5)
    builds.clear()
    assert updates.since(fast, 5)[1] is updates.since(slow, 5)[1]
    assert len(builds) == 1


def test_reading_that_arrives_during_a_tick_is_sent_once(live):
    updates = SharedUpdates(live)
    add(live, 1)
    first, _ = updates.since(0, 1)
    add(live, 2)
    # Same tick, but this one has to be built after reading 2 arrived.
    behind, message = updates.since(-1, 1)
    assert behind == first
    assert points(message) + points(updates.since(behind, 2)[1]) == [1, 2]


def test_every_viewer_gets_every_reading_exactly_once(live):
    dice = random.Random(1)
    updates = SharedUpdates(live)
    sent = {athlete_id: 0 for athlete_id in (1, 2, 3)}

    def upload():
        athlete_id = dice.choice([1, 2, 3])
        sent[athlete_id] += 1
        add(live, sent[athlete_id], athlete_id)

    viewers = []
    for tick in range(1, 200):
        for _ in range(dice.randrange(4)):
            upload()
        if dice.random() < 0.1:
            viewers.append({"version": live.version, "from": dict(sent), "got": {1: [], 2: [], 3: []}})
        for viewer in viewers:
            # Skipping a tick is what a slow viewer does. The last one is for everybody.
            if dice.random() < 0.3 and tick < 199:
                continue
            viewer["version"], message = updates.since(viewer["version"], tick)
            for athlete_id, got in viewer["got"].items():
                got.extend(points(message, athlete_id))
            if tick < 199 and dice.random() < 0.2:
                upload()
    for viewer in viewers:
        for athlete_id, got in viewer["got"].items():
            assert got == list(range(viewer["from"][athlete_id] + 1, sent[athlete_id] + 1))
    assert len(viewers) > 10
