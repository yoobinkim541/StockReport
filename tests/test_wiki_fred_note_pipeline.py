from reports import source_collector


def test_numeric_fred_event_remains_a_structured_snapshot():
    event = source_collector._classify_event({"source": "fred", "title": "M2 value",
                                             "url": "https://fred.stlouisfed.org/series/M2SL",
                                             "body": "Latest value: 3.2", "fulltext_status": "full",
                                             "body_coverage": "full"})
    assert event["classification"]["kind"] == "macro_snapshot"
    assert event["wiki_eligible"] is False
