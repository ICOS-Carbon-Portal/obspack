"""Tests for the curve fit drawn on the figures."""
# Related third party imports.
import numpy as np
import pandas as pd
import pytest

# Local application/library specific imports.
from icoscp_obspack.plotting import ghg_filter_ts


def test_missing_values_do_not_prevent_the_trend():
    """Rows with a missing value stay in the product with `use_flags: false`."""
    # Three years of hourly values rising by 2.5 a year, with a seasonal cycle.
    time = pd.Series(2015 + np.arange(3 * 365 * 24) / (365 * 24))
    meas = 400 + 2.5 * (time - 2015) + 5 * np.sin(2 * np.pi * time)
    meas.iloc[::50] = np.nan

    trend = ghg_filter_ts(time, meas)['Trend']

    assert not trend.isna().any()
    assert trend.iloc[-1] - trend.iloc[0] == pytest.approx(2.5 * 3, rel=0.1)
