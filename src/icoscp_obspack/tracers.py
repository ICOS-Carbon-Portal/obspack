"""Per-tracer descriptors.

A single place capturing everything that varies between the tracers the application supports:
data object specifications, the source columns holding the measured value and its standard
deviation, the units and wording of the netCDF `value` variable, the unit conversion, the
calibration scale, the dataset ID block, the plot labels and the ObsPack object specification
used when uploading individual datasets.

Adding a tracer means adding a descriptor to `TRACERS` and nothing else: the rest of the
application reads these fields rather than branching on the tracer's identity.
"""
# Standard library imports.
from dataclasses import dataclass, replace
from datetime import timedelta

CPMETA = 'http://meta.icos-cp.eu/resources/cpmeta/'

# One FastTrack specification is shared by CO2, CH4, N2O, CO and Rn.
FASTTRACK_SPEC = f'{CPMETA}atcGHGFastTrackNRTDataObject'

# The flask specifications, each shared by every species measured in flask samples (CO2, CH4,
# N2O, CO, H2, SF6, the isotopic ratios of CO2, O2/N2 and 14C).
FLASK_L2_SPEC = f'{CPMETA}atcFlaskDataObject'
FLASK_FASTTRACK_SPEC = f'{CPMETA}atcFlaskFastTrackDataObject'
FLASK_NRT_SPEC = f'{CPMETA}atcFlaskNrtDataObject'
# Generic, non-ICOS flask data in the ICOS format.
GENERIC_FLASK_SPEC = f'{CPMETA}genFlaskFastTrackDataObject'

# Specifications shared by several tracers. Each of their objects still holds a single tracer; it
# is the specification that does not distinguish them, so the tracer has to be read from the file
# name, whose last underscore-separated token before the extension names it
# ('..._WAO_10.0_CTS_RN.zip', '..._HPB_131.0_1480_FLASK_14C.zip'); see `Tracer.file_name_token`.
SHARED_SPECS = frozenset({
    FASTTRACK_SPEC, FLASK_L2_SPEC, FLASK_FASTTRACK_SPEC, FLASK_NRT_SPEC, GENERIC_FLASK_SPEC})

# ICOS data release level per data type. Shared by all tracers.
DATA_LEVEL_PER_TYPE: dict[str, int] = {'historic': 0, 'L2': 2, 'fasttrack': 15, 'nrt': 1}

# Flags indicating data to be kept if the configuration parameter 'use_flags' is True,
# depending on the ICOS data level of the dataset.
GOOD_FLAGS_PER_TYPE: dict[str, list[str]] = {
    'historic': ['O', 'U'],
    'L2': ['O', 'U'],
    'fasttrack': ['O', 'U'],
    'nrt': ['U']}

# Flag given to a row whose measured value is a sentinel but whose flag is good, an inconsistency
# found in some source files. 'K' is 'bad after manual quality check', as opposed to 'N', 'bad
# before manual quality check'.
SENTINEL_VALUE_FLAG = 'K'

# How each data type is referred to in the metadata of individual datasets.
DATA_TYPE_DESCRIPTIONS: dict[str, str] = {
    'historic': 'historical PI QCed data',
    'L2': 'ICOS Level 2 data',
    'fasttrack': 'ICOS FastTrack data',
    'nrt': 'ICOS NRT data'}


@dataclass(frozen=True)
class Sentinel:
    """The value a source column holds in place of a missing measurement."""

    value: float
    # Whether the column also holds genuine negative values. Where it does, a negative value
    # that merely looks like a sentinel (-9.9 for a Delta-14C, for instance) may well be a real
    # measurement, so only `value` itself is treated as missing there.
    negatives_are_valid: bool = False


# Columns written to the product that carry a sentinel in every tracer that has them. Keys are
# the source column names.
COMMON_SENTINELS: dict[str, Sentinel] = {
    'LTR': Sentinel(-999.99),
    'CMR': Sentinel(-999.99),
    # A bias, legitimately negative.
    'STTB': Sentinel(-999.99, negatives_are_valid=True),
    'NbPoints': Sentinel(-9),
}

# Source columns of the calendar timestamp of each row ('Year' to 'Minute').
CALENDAR_COLUMNS = ('Year', 'Month', 'Day', 'Hour', 'Minute')

# Source columns that every tracer handles in the same way, outside of `Tracer.columns`: the
# number of points and the flag, written as 'nvalue' and 'qc_flag', and the decimal date, used
# for the plots.
CORE_COLUMNS = frozenset({'NbPoints', 'Flag', 'DecimalDate'})

# Source columns of every layout that are left out of the product: the station and the sampling
# height, which come from the metadata of the data object instead.
COMMON_IGNORED_COLUMNS = frozenset({'Site', 'SamplingHeight'})


@dataclass(frozen=True)
class Sampling:
    """How the air measured for a tracer is sampled.

    Decides the time interval each row of a source file covers, and how the produced datasets
    describe themselves. Every row is reported in the product at the middle of its interval.
    """

    # Second half of the ObsPack project ('surface-insitu', 'tower-integrated', ...), used in the
    # 'dataset_project' netCDF attribute and in the name of every produced file. The first half
    # is 'tower' for stations sampling at several heights and 'surface' for the others.
    project: str
    # What the dataset holds, as in the 'dataset_selection' netCDF attribute:
    # '{selection} from {height} magl intake'.
    selection: str
    # Each row's interval is given in one of three ways, exactly one of which is set:
    # - the interval covered by every row, when it is the same for all of them, the source
    #   timestamp (columns 'Year' to 'Minute') being its start. Reported as the
    #   'dataset_data_frequency' netCDF attribute;
    fixed_interval: timedelta | None = None
    # - a source column holding the length of each row's interval in whole days, the source
    #   timestamp being again its start;
    interval_in_days_column: str | None = None
    # - source columns holding the start and the end of each row's interval as ISO 8601 times.
    start_column: str | None = None
    end_column: str | None = None

    def __post_init__(self) -> None:
        ways = [self.fixed_interval, self.interval_in_days_column, self.end_column]
        if sum(way is not None for way in ways) != 1 or (
                (self.start_column is None) != (self.end_column is None)):
            raise ValueError(
                'A sampling has exactly one of a fixed interval, an interval column or start and'
                ' end columns.')

    @property
    def source_columns(self) -> frozenset[str]:
        """The source columns that time the rows."""
        if self.start_column is not None and self.end_column is not None:
            return frozenset({self.start_column, self.end_column})
        if self.interval_in_days_column is not None:
            return frozenset({*CALENDAR_COLUMNS, self.interval_in_days_column})
        return frozenset(CALENDAR_COLUMNS)


# Continuous measurements on site, averaged hourly by ICOS ATC.
HOURLY_IN_SITU = Sampling(
    project='insitu', selection='all hourly data', fixed_interval=timedelta(hours=1))

# Air sampled continuously over typically two weeks and analysed afterwards in a laboratory, as
# done for radiocarbon. The source files give the length of the integration in whole days.
INTEGRATED = Sampling(
    project='integrated', selection='all integrated samples',
    interval_in_days_column='IntegrationTime')

# Air collected in a flask, typically over an hour, and analysed afterwards in a laboratory.
FLASK = Sampling(
    project='flask', selection='all flask samples',
    start_column='SamplingStart', end_column='SamplingEnd')


@dataclass(frozen=True)
class Tracer:
    """Everything the application needs to know about one of the tracers it supports."""

    # Identity. Used as the configuration value, the output directory and the name of the
    # ObsPack release.
    key: str
    # The measured quantity in ObsPack terms: the first component of every produced file name
    # and the 'dataset_parameter' netCDF attribute. Differs from `key` where one quantity is
    # sampled in several ways, each a tracer of its own ('14co2' for '14co2' and '14co2-flask').
    parameter: str
    # Source columns holding the measured value and its standard deviation. Renamed to 'Meas'
    # and 'Stdev' when a data file is read.
    value_column: str
    std_column: str
    # Data object specification URI -> data type. Several specifications may provide the same
    # data type.
    specs: dict[str, str]
    # Names the tracer in the file names of the objects of a specification shared with other
    # tracers (see `SHARED_SPECS`), in lower case: the last underscore-separated token of the file
    # name before its extension.
    file_name_token: str
    # How the air is sampled, which decides the time interval each row covers.
    sampling: Sampling
    # Base of the unique per-dataset ID counter in the ObsPack product.
    first_dataset_id: int
    # Source values are multiplied by this before being written to the netCDF file.
    conversion_factor: float
    # Whether negative values are physically impossible and should be set to NaN. True for mole
    # fractions, False for radon activity concentrations, which are near zero and noisy, and for
    # Delta-14C, which is routinely negative. Sentinels are removed beforehand, independently of
    # this; see `sentinels`.
    clip_negatives: bool
    # Units of the 'value' variable, and of every other variable expressed in the same units
    # ('value_std_dev' and the optional measurement variables such as 'icos_LTR').
    value_units: str
    # CF standard name of the 'value' variable. An empty string means that no standard name
    # applies and that the attribute is left out of the netCDF file altogether.
    value_standard_name: str
    value_long_name: str
    value_comment: str
    # WMO GAW (or other) calibration scale. An empty string means that the tracer has none, in
    # which case the scale is left out of the metadata rather than reported as empty.
    calibration_scale: str
    # Warning about a change of calibration scale, reported as the 'warning_dataset_scale'
    # netCDF attribute. Empty for every tracer whose scale has not changed.
    scale_warning: str
    # Name of the measured species as it appears in the metadata of individual datasets.
    species: str
    # The measured quantity, as it appears in the comment of individual datasets, fitting in
    # 'observational timeseries in netCDF format of {metadata_quantity} collected at ...'.
    metadata_quantity: str
    # Keyword attached to individual datasets, describing the measured quantity.
    metadata_keyword: str
    # Specification of the ObsPack result objects, used when uploading individual datasets.
    obspack_obj_spec: str
    plot_label: str
    plot_unit_label: str
    plot_limy: tuple[float, float]
    # Source column name -> the sentinel it holds in place of a missing value, for every column
    # written to the product. One sentinel per column, as observed across every ATC data object
    # of the L2-2026.1 release; anything else that looks like one is reported when read.
    sentinels: dict[str, Sentinel]
    # Every source column is accounted for by exactly one of the following fields, by
    # `value_column` and `std_column`, by the sampling (`Sampling.source_columns`), or by
    # `CORE_COLUMNS` and `COMMON_IGNORED_COLUMNS`. A column that is none of these is reported when
    # read, so that a new or renamed column cannot go unnoticed.
    # - Source column -> the optional variable of the product it is written to (see
    #   `data_writer.OPTIONAL_VARIABLES`). Only the optional variables listed here are written, so
    #   a tracer's product holds no variable that is always empty. ICOS quantities with no matching
    #   ObsPack variable are written as 'icos_' followed by the source column name.
    columns: dict[str, str]
    # - Source columns read from the header of the file, for files that have no such column:
    #   column -> regular expression whose single group captures the value, an integer, from the
    #   header lines. The column still has to be listed in `columns`.
    header_columns: dict[str, str]
    # - Source columns deliberately left out of the product.
    ignored_columns: frozenset[str]
    # - Source columns left out because they are empty in every file. Reported if one is not, so
    #   that it can be added to the product.
    empty_columns: frozenset[str]

    def known_columns(self) -> frozenset[str]:
        """Every source column the tracer accounts for, written to the product or not."""
        return frozenset({
            self.value_column, self.std_column, *self.columns, *self.ignored_columns,
            *self.empty_columns, *self.sampling.source_columns, *CORE_COLUMNS,
            *COMMON_IGNORED_COLUMNS})


def _greenhouse_gas(
        key: str, capitalized_key: str, spelled_out_name: str, conversion_factor: float,
        calibration_scale: str, obspack_obj_spec: str, plot_label: str, plot_unit_label: str,
        plot_limy: tuple[float, float], first_dataset_id: int, scale_warning: str = '') -> Tracer:
    """Build the descriptor of a greenhouse gas measured as a dry air mole fraction.

    The four greenhouse gases share their whole shape: the value column is named after the gas,
    the data is available as all four data types, the FastTrack specification is the common one
    and the values are mole fractions expressed in mol mol-1.
    """
    return Tracer(
        key=key,
        parameter=key,
        value_column=key,
        std_column='Stdev',
        specs={
            f'{CPMETA}atc{capitalized_key}Product': 'historic',
            f'{CPMETA}atc{capitalized_key}L2DataObject': 'L2',
            FASTTRACK_SPEC: 'fasttrack',
            f'{CPMETA}atc{capitalized_key}NrtGrowingDataObject': 'nrt'},
        file_name_token=key,
        sampling=HOURLY_IN_SITU,
        first_dataset_id=first_dataset_id,
        conversion_factor=conversion_factor,
        clip_negatives=True,
        value_units='mol mol-1',
        value_standard_name=f'mole_fraction_of_{spelled_out_name}_in_dry_air',
        value_long_name='measured_mole_fraction_of_trace_gas_in_dry_air',
        value_comment='mole per mole of dry air',
        calibration_scale=calibration_scale,
        scale_warning=scale_warning,
        species=key.upper(),
        metadata_quantity=f'ambient mole fraction of {key.upper()} in dry air',
        metadata_keyword=f'atmospheric dry air {key} mole fraction',
        obspack_obj_spec=obspack_obj_spec,
        plot_label=plot_label,
        plot_unit_label=plot_unit_label,
        plot_limy=plot_limy,
        sentinels={key: Sentinel(-999.99), 'Stdev': Sentinel(-9.99), **COMMON_SENTINELS},
        # NRT files have no LTR, CMR and STTB, nor do a few historic ones; their rows get the fill
        # value.
        columns={
            'InstrumentId': 'instrument', 'QualityId': 'quality_id', 'LTR': 'icos_LTR',
            'CMR': 'icos_SMR', 'STTB': 'icos_STTB'},
        header_columns={},
        ignored_columns=frozenset({
            # Level 2 and FastTrack: the QC bias, empty in most files, and the values computed
            # without the spikes.
            'QcBias', 'QcBiasUncertainty', f'{key}-WithoutSpikes', 'Stdev-WithoutSpikes',
            'NbPoints-WithoutSpikes',
            # NRT: the flags of the automatic quality control.
            'InternalFlag', 'AutoDescriptiveFlag', 'ManualDescriptiveFlag',
            # Historic: where the data comes from and the flag it originally had.
            'Origin', 'OriginalFlag', 'DataOrigin'}),
        empty_columns=frozenset())


CO2_SCALE_WARNING = (
    'In Feb 2021, NOAA updated the WMO CO2 scale from version X2007 to X2019 (Hall et al., 2021).'
    ' The X2019 scale supersedes all previous versions of the WMO scale and is used in this GV+'
    ' release. Values contributed on scales other than X2019 have been adjusted by either known'
    ' scale offsets or with the known X2019 to X2007 relationship to account for changes'
    ' in the scale relationship caused by the X2019 revision.')

# The tracers the application supports. Adding an entry here is all that is needed: no other
# module branches on the identity of a tracer.
TRACERS: dict[str, Tracer] = {
    'co2': _greenhouse_gas(
        'co2', 'Co2', 'carbon_dioxide', 1e-6, 'WMO CO2 X2019', f'{CPMETA}ObspackTimeSerieResult',
        'CO${_2}$', '[µmol/mol]', (380, 460), 1000, scale_warning=CO2_SCALE_WARNING),
    'ch4': _greenhouse_gas(
        'ch4', 'Ch4', 'methane', 1e-9, 'WMO X2004A', f'{CPMETA}ObspackCH4TimeSeriesResult',
        'CH${_4}$', '[nmol/mol]', (1800, 2500), 2000),
    'n2o': _greenhouse_gas(
        'n2o', 'N2o', 'nitrous_oxide', 1e-9, 'NOAA-2006A', f'{CPMETA}ObspackN2oTimeSeriesResult',
        'N${_2}$O', '[nmol/mol]', (315, 370), 3000),
    'co': _greenhouse_gas(
        'co', 'Co', 'carbon_monoxide', 1e-9, 'WMO X2014A', f'{CPMETA}ObspackCOTimeSeriesResult',
        'CO', '[nmol/mol]', (0, 600), 4000),
    # Radon-222. An activity concentration, not a mole fraction, so no unit conversion applies
    # and negative values are not clipped. There is no historic data, and the FastTrack data sits
    # under the specification shared with the greenhouse gases rather than under one of its own.
    'rn': Tracer(
        key='rn',
        parameter='rn',
        value_column='rn',
        std_column='Stdev',
        specs={
            f'{CPMETA}atcRnL2DataObject': 'L2',
            FASTTRACK_SPEC: 'fasttrack',
            f'{CPMETA}atcRnNrtGrowingDataObject': 'nrt'},
        file_name_token='rn',
        sampling=HOURLY_IN_SITU,
        first_dataset_id=5000,
        conversion_factor=1.0,
        clip_negatives=False,
        value_units='Bq m-3',
        value_standard_name='radioactivity_concentration_of_222Rn_in_air',
        value_long_name='radon_222_activity_concentration',
        value_comment='222Rn activity concentration in air (Bq per m3)',
        calibration_scale='',
        scale_warning='',
        species='Rn',
        metadata_quantity='222Rn activity concentration in air',
        metadata_keyword='atmospheric 222Rn activity concentration',
        obspack_obj_spec=f'{CPMETA}ObspackRnTimeSeriesResult',
        plot_label=r'$^{222}$Rn',
        plot_unit_label='[Bq/m³]',
        plot_limy=(0, 20),
        # Unlike the greenhouse gases, radon uses the value's sentinel for its standard
        # deviation too.
        sentinels={
            'rn': Sentinel(-999.99, negatives_are_valid=True), 'Stdev': Sentinel(-999.99),
            'NbPoints': COMMON_SENTINELS['NbPoints']},
        # No LTR, CMR or STTB. 'BackgroundId' is an integer ID like 'QualityId'; what it refers
        # to is still to be confirmed with the producer, and so are the attributes of its
        # variable.
        columns={
            'InstrumentId': 'instrument', 'QualityId': 'quality_id',
            'BackgroundId': 'icos_BackgroundId'},
        header_columns={},
        ignored_columns=frozenset(),
        empty_columns=frozenset()),
    # Radiocarbon in CO2, reported as Delta-14C in per mil and measured by the ICOS Central
    # Radiocarbon Laboratory in air sampled over typically two weeks. Negative values are valid.
    # The source files name their columns differently, have no QualityId and give the instrument
    # in their header only.
    # The CF standard name is the one for *uppercase* Delta-14C, that is the isotopic enrichment
    # corrected for fractionation using the 13C/12C ratio (Stuiver and Polach, 1977), which is
    # what the CRL reports. Its canonical unit is '1e-3', the udunits spelling of per mil. CF
    # asks for the reference standard to be named in the variable's long name; per the ICOS
    # metadata that standard is NIST SRM 4990C, the oxalic acid II of Stuiver and Polach.
    '14co2': Tracer(
        key='14co2',
        parameter='14co2',
        value_column='14C',
        std_column='WeightedStdErr',
        specs={
            f'{CPMETA}atcC14L2DataObject': 'L2',
            f'{CPMETA}atcC14FastTrackNrtDataObject': 'fasttrack',
            f'{CPMETA}atcC14NrtDataObject': 'nrt'},
        # None of its specifications is shared with another tracer.
        file_name_token='14c',
        sampling=INTEGRATED,
        first_dataset_id=6000,
        conversion_factor=1.0,
        clip_negatives=False,
        value_units='1e-3',
        value_standard_name=(
            'enrichment_of_14C_in_carbon_dioxide_in_air_expressed_as_uppercase_delta_14C'),
        value_long_name='delta_14C_in_atmospheric_CO2_relative_to_NIST_SRM_4990C_oxalic_acid_II',
        value_comment=(
            'Activity concentration of the sample with respect to the activity concentration of'
            ' the international standard material NIST SRM 4990C (oxalic acid II), in per mil'
            ' (1e-3)'),
        calibration_scale='',
        scale_warning='',
        species='14CO2',
        metadata_quantity='Delta-14C of atmospheric CO2',
        metadata_keyword='Delta-14C in atmospheric CO2',
        obspack_obj_spec=f'{CPMETA}obspack14CO2TimeSeriesResult',
        plot_label=r'$\Delta^{14}$C',
        plot_unit_label='[‰]',
        plot_limy=(-100, 100),
        sentinels={
            '14C': Sentinel(-999.99, negatives_are_valid=True),
            'WeightedStdErr': Sentinel(-9.99),
            'NbPoints': COMMON_SENTINELS['NbPoints']},
        # 'AnalyticalStdev', the standard deviation of the individual analyses, is only given
        # when there are at least three of them, and is empty otherwise rather than a sentinel.
        columns={'InstrumentId': 'instrument', 'AnalyticalStdev': 'icos_AnalyticalStdev'},
        # The files have no InstrumentId column but name the instrument in their header:
        # '# MEASUREMENT METHOD:  low level counting (LLC) (instrument Id 779)'.
        header_columns={'InstrumentId': r'\(instrument Id (\d+)\)'},
        # Always 'continuous', which the sampling already says.
        ignored_columns=frozenset({'SamplingPattern'}),
        empty_columns=frozenset({'SystematicalUncertainty'})),
}

# Radiocarbon in CO2 measured by the ICOS Central Radiocarbon Laboratory in flask samples, each
# filled over typically an hour. The same quantity as '14co2', but a separate product: the two
# sampling methods run side by side at the same stations, often at the same height, so merging
# them by data type would interleave two different series.
# The flask specifications hold every flask species; the file names single out 14C. Their files
# give the start and end of each sample rather than calendar columns, name the value column in
# lower case, and provide an InstrumentId but no QualityId. 'MeasUnc', the uncertainty of the AMS
# measurement, stands where '14co2' has 'WeightedStdErr': unlike the combined uncertainty
# 'CombUnc', it is only missing where the value is, and its sentinel is that of 'WeightedStdErr'
# rather than the value's. Generic flask data is level-1 data from non-ICOS stations,
# quality controlled like FastTrack data ('O' flags), hence treated as FastTrack.
TRACERS['14co2-flask'] = replace(
    TRACERS['14co2'],
    key='14co2-flask',
    value_column='14c',
    std_column='MeasUnc',
    specs={
        FLASK_L2_SPEC: 'L2',
        FLASK_FASTTRACK_SPEC: 'fasttrack',
        GENERIC_FLASK_SPEC: 'fasttrack',
        FLASK_NRT_SPEC: 'nrt'},
    file_name_token='14c',
    sampling=FLASK,
    first_dataset_id=7000,
    metadata_quantity='Delta-14C of atmospheric CO2 in flask samples',
    sentinels={
        '14c': Sentinel(-999.99, negatives_are_valid=True),
        'MeasUnc': Sentinel(-9.99),
        'EstRep': Sentinel(-999.99),
        'ScalLink': Sentinel(-999.99),
        'CombUnc': Sentinel(-999.99),
        'NbPoints': COMMON_SENTINELS['NbPoints']},
    # The flask sampling event identifies the air sample, which is what ObsPack's 'event_number'
    # is for: relating the measurements of several species in the same sample. The flask is the
    # container the air was sampled in. The sampler has no ObsPack counterpart.
    columns={
        'InstrumentId': 'instrument', 'FlaskSamplingId': 'event_number',
        'FlaskId': 'air_sample_container_id', 'SamplerId': 'icos_SamplerId',
        'EstRep': 'icos_EstRep', 'ScalLink': 'icos_ScalLink', 'CombUnc': 'icos_CombUnc'},
    header_columns={},
    ignored_columns=frozenset(),
    empty_columns=frozenset())
