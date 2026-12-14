"""Shared price-series calculations for dashboard renderers, without Streamlit state."""
from __future__ import annotations

import ctypes as ct
from pathlib import Path

import numpy as np
import pandas as pd


def _load_core():
    path = Path(__file__).resolve().parents[1] / 'build' / 'series_core.so'
    if not path.is_file():  # Direct Python runs without the Linux dashboard launcher.
        return None
    core = ct.CDLL(str(path))
    vector = np.ctypeslib.ndpointer(np.float64, ndim=1, flags=('C_CONTIGUOUS', 'ALIGNED'))
    seconds = np.ctypeslib.ndpointer(np.int64, ndim=1, flags=('C_CONTIGUOUS', 'ALIGNED'))
    core.heikin_ashi.argtypes = [ct.c_size_t, vector, vector, vector, vector,
                                np.ctypeslib.ndpointer(np.float64, ndim=2, flags='C_CONTIGUOUS')]
    core.heikin_ashi.restype = None
    core.iso_seconds.argtypes = [ct.c_size_t, seconds, seconds, ct.c_void_p, ct.c_size_t]
    core.iso_seconds.restype = ct.c_int
    return core


_core = _load_core()


def heikin_ashi(frame: pd.DataFrame) -> pd.DataFrame:
    columns = ('Open', 'High', 'Low', 'Close')
    o, h, low, c = (np.require(frame[k].to_numpy(), dtype=np.float64, requirements=['C', 'A'])
                    for k in columns)
    if _core is not None:
        values = np.empty((4, len(frame)), dtype=np.float64)
        _core.heikin_ashi(len(frame), o, h, low, c, values)
        out = pd.DataFrame(values.T, index=frame.index, columns=columns, copy=False)
    else:
        close = (o + h + low + c) / 4
        start = np.empty_like(close)
        if len(start):
            start[0] = (o[0] + c[0]) / 2
        for i in range(1, len(start)):
            start[i] = (start[i - 1] + close[i - 1]) / 2
        out = pd.DataFrame({'Open': start, 'High': np.maximum.reduce([h, start, close]),
                            'Low': np.minimum.reduce([low, start, close]), 'Close': close}, index=frame.index)
    if 'Volume' in frame:
        out['Volume'] = frame['Volume'].to_numpy()
    return out


def axis_labels(index: pd.DatetimeIndex) -> np.ndarray:
    """Build one reusable ISO axis for all traces and panes, at Plotly's second precision."""
    if _core is not None:
        utc = np.require(index.as_unit('s').asi8, requirements=['C', 'A'])
        local = utc if index.tz is None else np.require(index.tz_localize(None).as_unit('s').asi8,
                                                       requirements=['C', 'A'])
        width = 19 if index.tz is None else 25
        data = np.empty(len(index), dtype=f'S{width}')
        if _core.iso_seconds(len(index), utc, local, data.ctypes.data, width):
            return data.astype(f'U{width}').astype(object)
    fmt = '%Y-%m-%dT%H:%M:%S'
    if index.tz is None:
        return index.strftime(fmt).to_numpy()
    return np.array([s[:-2] + ':' + s[-2:] for s in index.strftime(fmt + '%z')], dtype=object)
