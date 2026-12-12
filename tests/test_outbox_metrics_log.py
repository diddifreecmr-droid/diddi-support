import logging

from diddi_support.infrastructure.outbox import OutboxDispatcher


def test_outbox_metrics_is_logged_only_when_a_count_changes(caplog):
    dispatcher = OutboxDispatcher(session_factory=None, publisher=None)

    with caplog.at_level(logging.INFO, logger="diddi_support.infrastructure.outbox"):
        dispatcher._log_metrics_on_change()
        dispatcher._log_metrics_on_change()
        dispatcher.metrics.oldest_age_seconds = 5.0
        dispatcher._log_metrics_on_change()
        dispatcher.metrics.pending = 1
        dispatcher._log_metrics_on_change()

    lines = [r for r in caplog.records if r.getMessage() == "outbox_metrics"]
    assert [r.outbox_pending for r in lines] == [0, 1]
