"""Tests for the pure helpers of the netCDF and .txt writer."""
# Standard library imports.
from datetime import timedelta
from types import SimpleNamespace

# Related third party imports.
import numpy as np
import pandas as pd
import pytest

# Local application/library specific imports.
from icoscp_obspack.data_writer import (
    INT_FILL_VALUE,
    OPTIONAL_VARIABLES,
    TXT_FLOAT_FILL_VALUE,
    DataWriter,
    as_written_to_txt,
    without_ncdump_type_suffixes,
)
from icoscp_obspack.tracers import INTEGRATED, TRACERS, Sampling


@pytest.mark.parametrize(
    ('ncdump_value', 'expected'),
    [('-9b', '-9'), ('-9s', '-9'), ('127b', '127'), ('NaNf', 'NaN'), ('1019LL', '1019'),
     ('1.e+34f', '1.e+34'), ('-Infinityf', '-Infinity'), ('200UB', '200'), ('8ULL', '8'),
     ('1, 2, 3s', '1, 2, 3')])
def test_ncdump_type_suffixes_are_removed(ncdump_value, expected):
    assert without_ncdump_type_suffixes(ncdump_value) == expected


@pytest.mark.parametrize('ncdump_value', ['-9', '934.', '-1.e+34', '2015.67129'])
def test_numbers_without_a_suffix_are_left_alone(ncdump_value):
    assert without_ncdump_type_suffixes(ncdump_value) == ncdump_value


def test_the_txt_header_reports_the_fill_value_the_txt_holds():
    assert as_written_to_txt('value:_FillValue', 'NaN') == TXT_FLOAT_FILL_VALUE
    assert as_written_to_txt('icos_LTR:_FillValue', 'NaN') == TXT_FLOAT_FILL_VALUE


@pytest.mark.parametrize(('attribute', 'value'), [
    ('nvalue:_FillValue', '-9'), ('qc_flag:_FillValue', '-'), ('value:units', 'NaN'),
    ('value:comment', 'NaN marks a missing value')])
def test_other_attributes_are_reported_as_they_are(attribute, value):
    assert as_written_to_txt(attribute, value) == value


# --------------------------------------------------------------------------------------------
# Timing of the rows
# --------------------------------------------------------------------------------------------

def writer(tracer_key: str, starts: list[str], durations: list[timedelta]) -> DataWriter:
    """A DataWriter holding just what `_calculate_variables` reads, without opening a file."""
    data = pd.DataFrame(
        {'Meas': 1.0, 'Stdev': 0.1, 'NbPoints': 1, 'Flag': 'O', 'Level': 2,
         'Duration': durations},
        index=pd.DatetimeIndex(pd.to_datetime(starts, utc=True), name='Datetime'))
    data_writer = DataWriter.__new__(DataWriter)
    data_writer.config = SimpleNamespace(tracer=TRACERS[tracer_key], print_timing_messages=False)
    data_writer.data = data
    data_writer.station = SimpleNamespace(location=None)
    data_writer.station_extra_info = SimpleNamespace(timezone=1.0)
    data_writer.height = 10.0
    data_writer.counter = 0
    data_writer.obspack_name = 'obspack'
    data_writer.filename = 'dataset'
    return data_writer


def test_hourly_values_are_reported_at_the_half_hour():
    variables = writer('co2', ['2020-01-01T10:00Z'], [timedelta(hours=1)])._calculate_variables()

    assert variables['time_interval'].tolist() == [3600]
    assert variables['time'][0] - variables['start_time'][0] == 1800
    assert variables['datetime'] == ['2020-01-01T10:30:00Z']
    assert variables['time_components'] == [[2020, 1, 1, 10, 30, 0]]
    assert variables['solartime_components'] == [[2020, 1, 1, 11, 30, 0]]


def test_integrated_samples_are_reported_at_the_middle_of_their_own_interval():
    variables = writer(
        '14co2', ['2020-01-01T00:00Z', '2020-01-15T00:00Z'],
        [timedelta(days=14), timedelta(days=13)])._calculate_variables()

    assert variables['time_interval'].tolist() == [14 * 86400, 13 * 86400]
    assert variables['datetime'] == ['2020-01-08T00:00:00Z', '2020-01-21T12:00:00Z']
    assert variables['time_components'][1] == [2020, 1, 21, 12, 0, 0]


def test_flask_samples_keep_the_seconds_of_their_middle():
    variables = writer(
        '14co2-flask', ['2024-01-21T12:00:03Z'], [timedelta(seconds=3601)])._calculate_variables()

    assert variables['time_interval'].tolist() == [3601]
    assert variables['datetime'] == ['2024-01-21T12:30:03Z']    # rounded down from 12:30:03.5
    assert variables['time_components'] == [[2024, 1, 21, 12, 30, 3]]


def test_both_radiocarbon_tracers_report_the_same_parameter():
    assert TRACERS['14co2'].parameter == TRACERS['14co2-flask'].parameter == '14co2'
    assert TRACERS['14co2-flask'].sampling.project == 'flask'
    assert writer('14co2-flask', [], [])._data_frequency_attributes() == {}


def test_only_a_fixed_interval_is_reported_as_the_data_frequency():
    assert writer('co2', [], [])._data_frequency_attributes() == {
        'dataset_data_frequency': 1.0, 'dataset_data_frequency_unit': 'hour'}
    assert writer('14co2', [], [])._data_frequency_attributes() == {}


def test_radiocarbon_is_not_described_as_hourly_in_situ_data():
    assert TRACERS['14co2'].sampling == INTEGRATED
    assert TRACERS['14co2'].sampling.project == 'integrated'


# --------------------------------------------------------------------------------------------
# Optional variables
# --------------------------------------------------------------------------------------------

def writer_with(tracer_key: str, **columns: list) -> DataWriter:
    """A writer over as many rows as `columns` holds, each an hour long."""
    n_rows = len(next(iter(columns.values())))
    data_writer = writer(
        tracer_key, [f'2020-01-01T{hour:02d}:00Z' for hour in range(n_rows)],
        [timedelta(hours=1)] * n_rows)
    data_writer.data = data_writer.data.assign(**columns)
    return data_writer


def test_greenhouse_gases_keep_their_variables():
    assert writer('co2', [], [])._optional_variables() == [
        'quality_id', 'instrument', 'icos_LTR', 'icos_SMR', 'icos_STTB']


@pytest.mark.parametrize(('tracer_key', 'expected'), [
    ('rn', ['quality_id', 'instrument', 'icos_BackgroundId']),
    ('14co2', ['instrument', 'icos_AnalyticalStdev']),
    ('14co2-flask', [
        'instrument', 'event_number', 'air_sample_container_id', 'icos_SamplerId', 'icos_EstRep',
        'icos_ScalLink', 'icos_CombUnc'])])
def test_a_tracer_only_writes_the_variables_of_its_columns(tracer_key, expected):
    variables = writer_with(tracer_key, Flag=['O'])._calculate_variables()

    assert writer(tracer_key, [], [])._optional_variables() == expected
    assert set(OPTIONAL_VARIABLES) & set(variables) == set(expected)


def test_flask_identifiers_are_written_as_strings():
    variables = writer_with(
        '14co2-flask', FlaskSamplingId=[16157], FlaskId=['F04555'], SamplerId=[737],
        CombUnc=[1.54])._calculate_variables()

    assert variables['event_number'].tolist() == ['16157']
    assert variables['air_sample_container_id'].tolist() == ['F04555']
    assert variables['icos_SamplerId'].tolist() == [737]
    assert variables['icos_CombUnc'].tolist() == [1.54]


def test_rows_of_a_data_type_without_the_column_are_missing():
    """Concatenating data types where only some have a column leaves NaN in the others."""
    variables = writer_with(
        'co2', InstrumentId=[1513.0, np.nan], LTR=[0.007, np.nan])._calculate_variables()

    assert variables['instrument'].tolist() == [1513, INT_FILL_VALUE]
    assert np.isnan(variables['icos_LTR'][1])


def test_a_column_missing_from_every_row_is_written_as_missing():
    variables = writer_with('14co2-flask', Flag=['O'])._calculate_variables()

    assert variables['instrument'].tolist() == [INT_FILL_VALUE]
    assert variables['event_number'].tolist() == ['']
    assert np.isnan(variables['icos_EstRep'][0])


def test_only_variables_that_may_be_negative_escape_clipping():
    data_writer = writer('co2', [], [])

    assert np.isnan(data_writer._convert_measurement('icos_LTR', [-1.0])[0])
    assert data_writer._convert_measurement('icos_STTB', [-1.0])[0] == pytest.approx(-1e-6)


@pytest.mark.parametrize(
    'timing',
    [{}, {'fixed_interval': timedelta(hours=1), 'interval_in_days_column': 'IntegrationTime'},
     {'fixed_interval': timedelta(hours=1), 'start_column': 'Start', 'end_column': 'End'},
     {'start_column': 'Start'}, {'end_column': 'End'}])
def test_a_sampling_has_exactly_one_way_of_timing_its_rows(timing):
    with pytest.raises(ValueError):
        Sampling('insitu', 'all data', **timing)
