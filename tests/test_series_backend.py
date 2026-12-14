import numpy as np
import pandas as pd
import pytest

from dashboard import series_backend


@pytest.mark.parametrize('tz', [None, 'Asia/Kathmandu', 'America/New_York'])
def test_series_parity_with_strided_inputs_and_missing_observations(monkeypatch, tz):
    idx = pd.date_range('1969-12-31 23:00', periods=12, freq='30min', tz=tz).as_unit('ms')[::2]
    frame = pd.DataFrame(np.arange(30, dtype=float).reshape(6, 5), index=idx,
                         columns=['Open', 'High', 'Low', 'Close', 'Volume'])
    frame.iloc[3, 2] = np.nan
    labels = series_backend.axis_labels(idx)
    values = series_backend.heikin_ashi(frame)
    assert labels.tolist() == [t.isoformat() for t in idx]
    monkeypatch.setattr(series_backend, '_core', None)
    assert series_backend.axis_labels(idx).tolist() == labels.tolist()
    pd.testing.assert_frame_equal(series_backend.heikin_ashi(frame), values)
