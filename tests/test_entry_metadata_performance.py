import numpy as np
import pandas as pd
from pandas.testing import assert_frame_equal, assert_series_equal
from ml.entry_analyzer import _calculation_data, _compute_ticker_features
from ml.strategy_studio.contracts import DataSnapshot, DataStamp

class NoDeepcopy:
    def __deepcopy__(self, memo):
        raise AssertionError("calculation must not deepcopy provenance")

def test_calculation_copy_preserves_original_metadata_and_values():
    for source in (pd.Series([1., 2.], name="Close"),
                   pd.DataFrame({"Close": [1., 2.], "Volume": [1, 2]})):
        expected = type(source)(source, copy=True)
        marker = NoDeepcopy()
        source.attrs["data_snapshot"] = marker
        result = _calculation_data(source)
        assert result.attrs == {}
        assert source.attrs["data_snapshot"] is marker
        if isinstance(source, pd.Series):
            assert_series_equal(result, expected)
            result.iloc[0] = 99
            assert source.iloc[0] == 1
        else:
            assert_frame_equal(result, expected)
            result.iloc[0, 0] = 99
            assert source.to_numpy()[0, 0] == 1

def test_features_ignore_snapshot_without_changing_results():
    index = pd.date_range("2020-01-01", periods=400)
    price = pd.Series(100 + np.arange(400) * .03 + np.sin(np.arange(400)), index=index)
    vix = pd.Series(20 + np.cos(np.arange(400)), index=index)
    expected = _compute_ticker_features(price, vix)
    marker = NoDeepcopy()
    price.attrs["data_snapshot"] = marker
    vix.attrs["data_snapshot"] = marker
    actual = _compute_ticker_features(price, vix)
    assert_frame_equal(actual, expected)
    assert price.attrs["data_snapshot"] is marker
    assert vix.attrs["data_snapshot"] is marker

def test_series_operations_share_the_immutable_data_snapshot():
    """pandas 는 연산마다 attrs 를 deepcopy 한다. 봉마다 스탬프가 붙은 스냅샷을 그때마다
    복사해 대시보드 홈의 상세 시장 데이터가 194초 걸렸다(2026-12-11 서버 실측)."""
    snapshot = DataSnapshot([DataStamp("A", "2026-08-28T10:00:00Z", "kis", "1d", "complete")], None, "complete")
    frame = pd.DataFrame({"Close": [1., 2., 3.]})
    frame.attrs["data_snapshot"] = snapshot
    assert frame["Close"].pct_change().attrs["data_snapshot"] is snapshot
