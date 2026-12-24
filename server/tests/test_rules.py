import json
import random

import pytest

from rules import Alert, Sample, State, advance, state_from_json, state_to_json


def samples(*segments, step=1.0, start=0.0):
    """Each segment is (seconds, heart rate) or (seconds, heart rate, motion)."""
    out = []
    time = start
    for seconds, heart_rate, *motion in segments:
        for _ in range(round(seconds / step)):
            out.append(Sample(len(out), time, heart_rate, motion[0] if motion else 1.0))
            time += step
    return out


def qualities(run):
    return [v.quality for v in advance(State(), run).verdicts.values()]


def reasons(run):
    return [v.reason for v in advance(State(), run).verdicts.values()]


def alerts(run):
    return advance(State(), run).alerts


# Signal quality


def test_lost_after_5_seconds_without_heart_rate():
    assert qualities(samples((1, 120), (7, None), (1, 121))) == (
        ["good"] + ["missing"] * 5 + ["lost"] * 2 + ["good"]
    )


def test_single_spike_is_poor_and_the_next_reading_is_good():
    run = samples((3, 120), (1, 190), (2, 121))
    assert qualities(run) == ["good"] * 3 + ["poor"] + ["good"] * 2
    assert reasons(run)[3] == "Sudden jump"


def test_a_change_of_exactly_30_is_not_a_jump():
    assert qualities(samples((1, 120), (1, 150), (1, 181))) == ["good", "good", "poor"]


def test_a_lasting_change_becomes_the_new_baseline_after_5_seconds():
    assert qualities(samples((1, 120), (8, 170))) == ["good"] + ["poor"] * 4 + ["good"] * 4


def test_a_large_change_over_several_seconds_is_not_a_jump():
    run = [Sample(0, 0, 120, 1.0), Sample(1, 3, 160, 1.0)]
    assert qualities(run) == ["good", "good"]


def test_flat_after_60_seconds_until_the_value_changes():
    run = samples((62, 120), (1, 121))
    assert qualities(run) == ["good"] * 60 + ["poor"] * 2 + ["good"]
    assert reasons(run)[60] == "Flat signal"


def test_same_value_on_both_sides_of_an_offline_gap_is_not_flat():
    assert qualities([Sample(0, 0, 120, 1.0), Sample(1, 90, 120, 1.0)]) == ["good", "good"]


def test_high_motion():
    run = samples((1, 120, 3.5), (2, 120, 3.6), (1, 120, None))
    assert qualities(run) == ["good", "poor", "poor", "good"]
    assert reasons(run)[1] == "High motion"


def test_clock_set_back_does_not_leave_the_signal_poor():
    run = [Sample(0, 5000, 100, 1.0), Sample(1, 1000, 160, 1.0), Sample(2, 1001, 161, 1.0)]
    assert qualities(run) == ["good"] * 3


# Alerts


def test_alert_starts_after_30_seconds_above_180():
    assert alerts(samples((30, 181))) == []
    assert alerts(samples((31, 181))) == [Alert(0, 0.0)]


def test_alert_uses_time_not_the_number_of_samples():
    assert alerts(samples((30, 185), step=0.5)) == []
    assert alerts(samples((36, 185), step=5)) == [Alert(0, 0.0)]


def test_alert_ends_after_15_seconds_below_170():
    assert alerts(samples((40, 185), (15, 165))) == [Alert(0, 0.0)]
    assert alerts(samples((40, 185), (16, 165))) == [Alert(0, 0.0, 40.0)]


def test_between_170_and_180_an_alert_neither_starts_nor_ends():
    assert alerts(samples((90, 175))) == []
    run = samples((40, 185), (10, 165), (1, 170), (10, 165), (30, 175))
    assert alerts(run) == [Alert(0, 0.0)]


def test_flicker_between_179_and_181_never_starts_an_alert():
    assert alerts([Sample(i, i, 179 + 2 * (i % 2), 1.0) for i in range(300)]) == []


def test_a_spike_never_starts_an_alert():
    assert alerts(samples((60, 150), (1, 220), (60, 151))) == []


def test_poor_readings_never_start_an_alert():
    assert alerts(samples((60, 190, 4.0))) == []


def test_poor_or_missing_readings_never_end_an_alert():
    assert alerts(samples((40, 185), (60, 160, 4.0), (60, None))) == [Alert(0, 0.0)]


def test_a_short_gap_keeps_the_timer_and_a_long_one_resets_it():
    # The first good reading after the gap is 10 and 11 seconds after the last one.
    assert alerts(samples((20, 185), (9, None), (3, 185))) == [Alert(0, 0.0)]
    assert alerts(samples((20, 185), (10, None), (3, 185))) == []


def test_a_long_gap_also_resets_the_end_timer():
    assert alerts(samples((40, 185), (10, 165), (20, None), (10, 165))) == [Alert(0, 0.0)]


@pytest.mark.parametrize("seed", range(5))
def test_split_batches_and_saved_state_give_the_same_result(seed):
    dice = random.Random(seed)
    levels = [None, 120, 165, 175, 185, 195]
    run = samples(
        *[(dice.randint(1, 50), dice.choice(levels), dice.choice([1, 1, 1, 4])) for _ in range(60)]
    )
    whole = advance(State(), run)

    state, verdicts, found = State(), {}, {}
    while run:
        size = dice.randint(1, 40)
        part = advance(state_from_json(state_to_json(state)), run[:size])
        run = run[size:]
        state = part.state
        verdicts |= part.verdicts
        found |= {alert.start_seq: alert for alert in part.alerts}
    assert (state, verdicts, list(found.values())) == (whole.state, whole.verdicts, whole.alerts)
    assert whole.alerts


# Session totals


def totals(run):
    return advance(State(), run).state.totals


def test_zone_time_uses_the_zone_of_the_earlier_reading():
    # 94 is below 50% of 190, 95 is exactly 50%, 114 is 60%, 133 is 70%, 152 is 80%, 171 is 90%.
    run = samples((3, 94), (1, 95), (1, 114), (1, 133), (1, 152), (2, 171))
    assert (totals(run).below_s, totals(run).zones_s) == (3, (1, 1, 1, 1, 1))


def test_only_steps_of_at_most_2_5_seconds_count():
    assert totals(samples((10, 120), step=2.5)).zones_s == (0, 7.5, 0, 0, 0)
    assert totals(samples((10, 120), step=2.6)).zones_s == (0, 0, 0, 0, 0)


def test_time_offline_or_with_a_bad_signal_is_in_no_zone():
    # Good for 9 steps, 20 s without a heart rate, then good for 9 steps again.
    assert totals(samples((10, 120), (20, None), (10, 120))).zones_s == (0, 18, 0, 0, 0)
    # One bad reading ends the run, even if the good ones around it are 2 s apart.
    assert totals(samples((10, 120), (1, 120, 9.0), (10, 120))).zones_s == (0, 18, 0, 0, 0)
    offline = samples((10, 120)) + [Sample(10 + i, 300.0 + i, 120, 1.0) for i in range(10)]
    assert totals(offline).zones_s == (0, 18, 0, 0, 0)


def test_low_and_high_ignore_poor_readings():
    run = samples((5, 120), (5, 122), (1, 220), (5, 121), (1, 40, 9.0))
    assert (totals(run).low, totals(run).high) == (120, 122)


def test_totals_start_at_the_first_sample_even_without_a_heart_rate():
    assert totals(samples((5, None), (5, 120), start=50.0)).started_at == 50.0


def test_state_saved_before_totals_existed_says_so():
    saved = json.loads(state_to_json(advance(State(), samples((40, 190))).state))
    del saved["totals"]
    state = state_from_json(json.dumps(saved))
    assert state.totals is None
    assert state.alert.active is not None
