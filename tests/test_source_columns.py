"""Tests that each tracer accounts for every column of its source files.

`LAYOUTS` records the column layouts found in the data objects of the ICOS Carbon Portal: a scan
of all 1,741 objects of release L2-2026.1, and every 14C object, flask samples included. When a
producer adds or renames a column, add the new layout here; the tests then fail until the tracer
says whether the column is written to the product or why it is not.
"""
# Standard library imports.
from types import SimpleNamespace

# Related third party imports.
import pandas as pd
import pytest

# Local application/library specific imports.
import icoscp_obspack.metadata_and_data_processing as mdp
from icoscp_obspack.data_writer import OPTIONAL_VARIABLES
from icoscp_obspack.metadata_and_data_processing import (
    columns_from_header,
    load_datasets,
    report_unaccounted_columns,
)
from icoscp_obspack.tracers import TRACERS

CALENDAR = 'Site;SamplingHeight;Year;Month;Day;Hour;Minute;DecimalDate'
GHG_LAYOUTS = [
    # Historic (ICOS ObsPack Europe)
    f'{CALENDAR};{{gas}};Stdev;NbPoints;Flag;InstrumentId;QualityId;LTR;CMR;STTB;QcBias;'
    'QcBiasUncertainty;Origin;OriginalFlag',
    # Historic (one CO2 object, BIR)
    f'{CALENDAR};{{gas}};Stdev;NbPoints;Flag;InstrumentId;QualityId;InternalFlag;'
    'AutoDescriptiveFlag;ManualDescriptiveFlag;DataOrigin',
    # Level 2 and FastTrack
    f'{CALENDAR};{{gas}};Stdev;NbPoints;Flag;InstrumentId;QualityId;LTR;CMR;STTB;QcBias;'
    'QcBiasUncertainty;{gas}-WithoutSpikes;Stdev-WithoutSpikes;NbPoints-WithoutSpikes',
    # NRT
    f'{CALENDAR};{{gas}};Stdev;NbPoints;Flag;InstrumentId;QualityId;InternalFlag;'
    'AutoDescriptiveFlag;ManualDescriptiveFlag',
]
LAYOUTS: dict[str, list[str]] = {
    **{gas: [layout.format(gas=gas) for layout in GHG_LAYOUTS] for gas in ['co2', 'ch4', 'n2o', 'co']},
    'rn': [f'{CALENDAR};rn;Stdev;NbPoints;Flag;InstrumentId;QualityId;BackgroundId'],
    # Level 2 from release L2-2021.1 on.
    '14co2': [
        f'{CALENDAR};IntegrationTime;SamplingPattern;14C;WeightedStdErr;NbPoints;Flag;'
        'AnalyticalStdev;SystematicalUncertainty'],
    '14co2-flask': [
        'Site;SamplingHeight;FlaskId;SamplerId;FlaskSamplingId;SamplingStart;SamplingEnd;14c;'
        'MeasUnc;EstRep;ScalLink;CombUnc;NbPoints;Flag;InstrumentId'],
}
# Level 2 up to release L2-2020.1, only found in deprecated objects. Deliberately not accounted
# for: 'Stdev' stands for 'WeightedStdErr' and 'StatisticalUncertainty' for 'AnalyticalStdev'.
OLD_14C_LAYOUT = (
    f'{CALENDAR};IntegrationTime;SamplingPattern;14C;Stdev;NbPoints;Flag;AnalyticalStdev;'
    'StatisticalUncertainty')


def test_every_tracer_has_recorded_layouts():
    assert set(LAYOUTS) == set(TRACERS)


@pytest.mark.parametrize(
    ('tracer_key', 'layout'),
    [(key, layout) for key, layouts in LAYOUTS.items() for layout in layouts])
def test_every_source_column_is_accounted_for(tracer_key, layout):
    unaccounted = set(layout.split(';')) - TRACERS[tracer_key].known_columns()

    assert unaccounted == set()


@pytest.mark.parametrize('tracer', TRACERS.values(), ids=list(TRACERS))
def test_a_column_is_accounted_for_only_once(tracer):
    groups = [
        {tracer.value_column, tracer.std_column}, set(tracer.columns), tracer.ignored_columns,
        tracer.empty_columns, tracer.sampling.source_columns]
    for i, group in enumerate(groups):
        for other in groups[i + 1:]:
            assert group.isdisjoint(other), (tracer.key, group & other)


@pytest.mark.parametrize('tracer', TRACERS.values(), ids=list(TRACERS))
def test_every_written_column_goes_to_a_known_variable(tracer):
    assert set(tracer.columns.values()) <= set(OPTIONAL_VARIABLES)
    # Two columns never go to the same variable.
    assert len(set(tracer.columns.values())) == len(tracer.columns)
    assert set(tracer.header_columns) <= set(tracer.columns)


@pytest.mark.parametrize('tracer', TRACERS.values(), ids=list(TRACERS))
def test_sentinels_are_only_declared_for_written_columns(tracer):
    written = {tracer.value_column, tracer.std_column, 'NbPoints', *tracer.columns}

    assert set(tracer.sentinels) <= written


def test_icos_quantities_are_named_after_their_source_column():
    for tracer in TRACERS.values():
        for source_column, variable in tracer.columns.items():
            if variable.startswith('icos_') and variable != 'icos_SMR':     # SMR holds CMR
                assert variable == f'icos_{source_column}'


# --------------------------------------------------------------------------------------------
# Reporting what a tracer does not account for
# --------------------------------------------------------------------------------------------

def frame_of(layout: str, **values) -> pd.DataFrame:
    columns = layout.split(';')
    return pd.DataFrame({column: [values.get(column)] for column in columns})


def test_a_known_layout_is_not_reported(capsys):
    report_unaccounted_columns(frame_of(LAYOUTS['co2'][2]), TRACERS['co2'], 'source.zip')

    assert capsys.readouterr().out == ''


def test_unknown_columns_are_reported(capsys):
    report_unaccounted_columns(frame_of(OLD_14C_LAYOUT), TRACERS['14co2'], 'old.zip')

    out = capsys.readouterr().out
    assert 'old.zip' in out
    assert 'Stdev, StatisticalUncertainty are unknown' in out


def test_a_column_left_out_for_being_empty_is_reported_once_it_holds_values(capsys):
    tracer = TRACERS['14co2']
    report_unaccounted_columns(frame_of(LAYOUTS['14co2'][0]), tracer, 'empty.zip')
    assert capsys.readouterr().out == ''

    report_unaccounted_columns(
        frame_of(LAYOUTS['14co2'][0], SystematicalUncertainty=1.2), tracer, 'filled.zip')

    assert 'SystematicalUncertainty hold values' in capsys.readouterr().out


# --------------------------------------------------------------------------------------------
# Columns read from the header
# --------------------------------------------------------------------------------------------

INTEGRATED = TRACERS['14co2']


def with_header(dataset: pd.DataFrame, *lines: str) -> pd.DataFrame:
    dataset.attrs['header'] = list(lines)
    return dataset


def test_the_instrument_of_integrated_samples_is_read_from_the_header():
    dataset = with_header(
        frame_of(LAYOUTS['14co2'][0]),
        '# TITLE: 14C - L2-2026.1 for Integrated measurements',
        '# MEASUREMENT METHOD:  low level counting (LLC) (instrument Id 779)')

    result = columns_from_header(dataset, INTEGRATED, 'source.zip')

    assert result['InstrumentId'].tolist() == [779]


@pytest.mark.parametrize('lines', [
    ['# MEASUREMENT METHOD: low level counting (LLC)'],
    ['# MEASUREMENT METHOD: Radon gaz (instrument Id 53); Radon gaz (instrument Id 110)']])
def test_an_instrument_the_header_does_not_settle_is_left_missing(capsys, lines):
    dataset = with_header(frame_of(LAYOUTS['14co2'][0]), *lines)

    result = columns_from_header(dataset, INTEGRATED, 'source.zip')

    assert 'InstrumentId' not in result.columns
    assert 'InstrumentId' in capsys.readouterr().out


def test_a_column_present_in_the_file_wins_over_the_header():
    dataset = with_header(
        frame_of(LAYOUTS['14co2'][0]).assign(InstrumentId=[1]),
        '# MEASUREMENT METHOD: LLC (instrument Id 779)')

    assert columns_from_header(dataset, INTEGRATED, 'source.zip')['InstrumentId'].tolist() == [1]


def test_load_datasets_reads_the_header_of_the_file(monkeypatch, tmp_path):
    """Through the real reader, from a file laid out like the ones of the Carbon Portal."""
    path = tmp_path / 'ICOS_ATC_L2_L2-2026.1_JFJ_6.0_779_14C.zip'
    path.write_text(
        '# TITLE: 14C - L2-2026.1 for Integrated measurements\n'
        '# MEASUREMENT METHOD:  low level counting (LLC) (instrument Id 779)\n'
        '#\n'
        f'#{LAYOUTS["14co2"][0]}\n'
        'JFJ;6;2020;01;01;00;00;2020.0;14;continuous;-5.0;1.1;3;O;1.5;\n')
    monkeypatch.setattr(mdp, 'get_dataset', lambda dobj, zip_dir, cached: (
        mdp._read_data_from_csv_without_headers(path.open('rb'))))
    dobj = SimpleNamespace(
        hash='jfj', fileName=path.name,
        specification=SimpleNamespace(self=SimpleNamespace(
            uri='http://meta.icos-cp.eu/resources/cpmeta/atcC14L2DataObject')))

    data = load_datasets([dobj], INTEGRATED, False, tmp_path, True)[0].data

    assert data['InstrumentId'].tolist() == [779]
    assert data['AnalyticalStdev'].tolist() == [1.5]
