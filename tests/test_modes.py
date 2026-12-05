import pytest

from sitepdf.modes import RenderMode, When, output_name, parse_when, when_from_iso


def test_a_date_is_a_whole_utc_day():
    assert parse_when("2026-09-12", end_of_day=True) == When(
        "2026-09-12T23:59:59+00:00", "2026-09-12")
    assert parse_when("2026-09-12", end_of_day=False) == When(
        "2026-09-12T00:00:00+00:00", "2026-09-12")


def test_a_time_is_converted_to_utc_and_labeled_without_colons():
    assert parse_when("2026-09-12T10:30:00-05:00", end_of_day=True) == When(
        "2026-09-12T15:30:00+00:00", "2026-09-12T153000Z")
    assert parse_when("2026-09-12T10:30:00Z", end_of_day=False).iso == (
        "2026-09-12T10:30:00+00:00")
    assert parse_when("2026-09-12T10:30:00.75", end_of_day=False).iso == (
        "2026-09-12T10:30:00+00:00")  # no zone means UTC; fractions are dropped
    assert parse_when(" 2026-09-12 ", end_of_day=False).label == "2026-09-12"


@pytest.mark.parametrize("text", ["", "yesterday", "2026-13-01", "2026-02-30",
                                  "12/09/2026"])
def test_bad_dates_are_refused(text):
    with pytest.raises(ValueError):
        parse_when(text, end_of_day=True)


def test_when_from_iso_keeps_the_time():
    assert when_from_iso("2026-10-14T08:05:09+00:00") == When(
        "2026-10-14T08:05:09+00:00", "2026-10-14T080509Z")


def test_output_names():
    day = parse_when("2026-09-12", end_of_day=True)
    assert output_name("e.com", RenderMode()) == "e.com.pdf"
    assert output_name("e.com", RenderMode(include_deleted=True)) == "e.com.pdf"
    assert output_name("e.com", RenderMode(as_of=day)) == "e.com-asof-2026-09-12.pdf"
    assert output_name("e.com", RenderMode(since=day)) == "e.com-since-2026-09-12.pdf"
    stamp = when_from_iso("2026-10-14T08:05:09+00:00")
    assert ":" not in output_name("e.com", RenderMode(since=stamp))
