from datetime import datetime, timedelta, timezone


def batch_from(athlete_id, seqs, recorded_at, heart_rate=120, session=1, **overrides):
    """All samples share one recorded_at; seq decides which is newest."""
    return {
        "device_id": f"dev-{athlete_id}",
        "session_id": f"00000000-0000-0000-0000-{session:012d}",
        "athlete_id": athlete_id,
        "simulated": True,
        "samples": [
            {
                "seq": seq,
                "recorded_at": recorded_at.isoformat(),
                "heart_rate": heart_rate,
                "motion_g": 1.0,
            }
            for seq in seqs
        ],
    } | overrides


def ago(seconds):
    return datetime.now(timezone.utc) - timedelta(seconds=seconds)
