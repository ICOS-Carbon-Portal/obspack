# Standard library imports.
import datetime as dt
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

# Related third party imports.
import netCDF4
import numpy as np
import pandas as pd
from icoscp_core.icos import meta
from icoscp_core.metacore import Station
from icoscp_core.sparql import BoundUri, SparqlResults

# Local application/library specific imports.
from icoscp_obspack.citation import AuthorWithWeight
from icoscp_obspack.config import Config
from icoscp_obspack.tracers import DATA_TYPE_DESCRIPTIONS, TRACERS
from icoscp_obspack.utils import extract_temporal_components, get_hash_sum, timeit, year_fraction

# How the time variables other than 'start_time' place a value in its averaging interval, as
# worded in NOAA's ObsPack products. Each row's interval is reported in 'time_interval', since it
# varies from row to row for some tracers.
TIME_AVERAGING_COMMENT = (
    'Time-averaged values are reported at the middle of the averaging interval (time_interval).'
    ' For uneven averaging intervals times are rounded down to the nearest second.')

# Reference point of the 'seconds since 1970-01-01T00:00:00Z' units of the time variables.
EPOCH = pd.Timestamp('1970-01-01', tz='UTC')

# Fill values of the netCDF variables, that is what a missing value is written as. Sentinels
# found in the source files are turned into NaN when the data is read (see `mask_sentinels`) and
# stay NaN throughout, NaN being what the scaling, the clipping and the plotting expect; NaN is
# only replaced by `FLOAT_FILL_VALUE` when the netCDF file is written, which makes no difference
# for as long as `FLOAT_FILL_VALUE` is NaN itself. Integer columns cannot hold NaN, so their
# sentinels are replaced by `INT_FILL_VALUE` directly.
FLOAT_FILL_VALUE = np.nan
INT_FILL_VALUE = -9
# How a missing float value is written to the .txt files. Only needed because NaN has no textual
# representation of its own; a numeric `FLOAT_FILL_VALUE` would be written as itself instead.
TXT_FLOAT_FILL_VALUE = '-999999'
# How a missing string is written to the .txt files, the fill value of 'qc_flag'.
TXT_STRING_FILL_VALUE = '-'

# Separates an attribute's name from its value in the header of the .txt files, as in NOAA's
# ObsPack products ('# site_code : HPB', '# value:units : mol mol-1').
TXT_HEADER_SEPARATOR = ' : '


@dataclass(frozen=True)
class OptionalVariable:
    """A variable written only for the tracers that map a source column to it (`Tracer.columns`)."""

    # netCDF type: 'f4' and 'i4' for numbers, 'S1' for a string of `string_length` characters.
    dtype: str
    long_name: str
    comment: str
    # 'measurement': in the units of the tracer, converted like 'value'; written after
    # 'icos_datalevel'. 'identifier': an ID or a count, written as is after 'qc_flag'.
    kind: str
    provider_comment: str = ''
    string_length: int | None = None
    # For measurements: whether negative values are genuine and must not be clipped even for
    # tracers that clip negative values (see `Tracer.clip_negatives`).
    may_be_negative: bool = False


ICOS_UNCERTAINTY_COMMENT = (
    'Analytical uncertainty parameters LTR, CMR and STTB are described in [Yver Kwok et al, 2015]'
    ' https://doi.org/10.5194/amt-8-3867-2015')

# Every optional variable, in the order they are written. ICOS quantities with no matching
# ObsPack variable are named 'icos_' followed by the name of their source column.
# TODO: confirm the wording of the variables added for radon and radiocarbon with the producers.
OPTIONAL_VARIABLES: dict[str, OptionalVariable] = {
    'quality_id': OptionalVariable(
        'i4', 'quality_id',
        'Unique ID linking to the QC provenance - Data processing at ICOS ATC is described in'
        ' [Hazan et al., 2016], doi:10.5194/amt-9-4719-2016.', 'identifier'),
    'instrument': OptionalVariable(
        'i4', 'instrument_ID_to_detect_atmospheric_parameter',
        'Instrument ID used to detect atmospheric parameter. See provider_comment if available.',
        'identifier', provider_comment='This variable is the ICOS provided Instrument ID'),
    'icos_BackgroundId': OptionalVariable(
        'i4', 'icos_background_id', 'ICOS background ID of the measurement.', 'identifier'),
    'event_number': OptionalVariable(
        'S1', 'Unique_Air_Sample_Event_Number',
        'Many laboratories identify each discrete air sample collected at some time and location'
        ' using a unique sample event number. The event number (reported as a string) can be used'
        ' to relate measurements of different trace gases and isotopes from the same sample.'
        ' See provider_comment if available.',
        'identifier', provider_comment='This variable is the ICOS flask sampling ID.',
        string_length=200),
    'air_sample_container_id': OptionalVariable(
        'S1', 'Air_Sample_Container_ID',
        'ID of air sample container. See provider_comment if available.', 'identifier',
        provider_comment='This variable is the ICOS flask ID.', string_length=100),
    'icos_SamplerId': OptionalVariable(
        'i4', 'icos_sampler_id', 'ICOS ID of the sampler that collected the air sample.',
        'identifier'),
    'icos_LTR': OptionalVariable(
        'f4', 'icos_long_term_repeatability', ICOS_UNCERTAINTY_COMMENT, 'measurement'),
    'icos_SMR': OptionalVariable(
        'f4', 'icos_continuous_measurement_repeatability', ICOS_UNCERTAINTY_COMMENT,
        'measurement'),
    # A bias, legitimately negative.
    'icos_STTB': OptionalVariable(
        'f4', 'icos_short_term_target_bias', ICOS_UNCERTAINTY_COMMENT, 'measurement',
        may_be_negative=True),
    'icos_AnalyticalStdev': OptionalVariable(
        'f4', 'icos_analytical_standard_deviation',
        'Standard deviation of the individual analyses of the sample, given when there are at'
        ' least three of them.', 'measurement'),
    'icos_EstRep': OptionalVariable(
        'f4', 'icos_estimated_reproducibility',
        'Long term reproducibility of the measurements, estimated from quality control'
        ' measurements.', 'measurement'),
    'icos_ScalLink': OptionalVariable(
        'f4', 'icos_scale_link_uncertainty',
        'Uncertainty of the propagation of the measurement scale, estimated from independent'
        ' measurements of a reference material.', 'measurement'),
    'icos_CombUnc': OptionalVariable(
        'f4', 'icos_combined_uncertainty',
        'Combined uncertainty of value_std_dev, icos_EstRep and icos_ScalLink.', 'measurement'),
}

# Variables holding a measurement in the units of the tracer, converted from the source units
# before being written.
MEASUREMENT_VARIABLES = ['value', 'value_std_dev'] + [
    name for name, variable in OPTIONAL_VARIABLES.items() if variable.kind == 'measurement']

# Hard-coded country codes for stations that are missing one in the ICOS metadata
COUNTRY_CODE = {'INE': 'CY', 'VTI': 'IE'}


@dataclass(frozen=True)
class StationExtraInfo:
    icos_id: str
    icos_labeled: str
    oscar_id: str
    lab_id: int
    lab_name: str
    timezone: float


@dataclass(frozen=True)
class NetcdfFileInfoForUploader:
    filename: str
    folder: Path
    station: str
    sampling_height: float
    hash: list[str]
    handle: str


class DataWriter:
    def __init__(
            self, config: Config, filename: str, project: str, data: pd.DataFrame,
            station: Station, station_extra_info: StationExtraInfo, height: float,
            authors: list[AuthorWithWeight], citations: list[str],
            nc_cnt: int, row_counter: int, hashsums: list[str],
            dataset_creation_data: dt.datetime, obspack_creation_date: str,
            obspack_name: str, obspack_citation: str) -> None:
        self.config = config
        self.counter = row_counter
        self.obspack_creation_date = obspack_creation_date
        self.dataset_creation_data = dataset_creation_data
        self.filename = filename
        # ObsPack project of the dataset, such as 'tower-insitu'.
        self.project = project
        self.path_to_netcdf_file = Path(self.config.nc, f'{filename}.nc')
        self.data = data
        self.height = height
        self.station = station
        self.station_extra_info = station_extra_info
        self.author_uris = [author.uri for author in authors]
        self.persons = ' AND '.join([
            f'{author.first_name} {author.last_name}' for author in authors])
        self.citations = citations
        self.nc_cnt = nc_cnt
        self.hashsums = hashsums
        self.netcdf_dataset = netCDF4.Dataset(
            self.path_to_netcdf_file, 'w', format='NETCDF4', clobber=True)
        self.obspack_name = obspack_name
        self.obspack_citation = obspack_citation

    def produce_files(self) -> None:
        """Produce the netCDF and CSV files."""
        start_time = dt.datetime.now(dt.timezone.utc)
        variables = self._calculate_variables()
        time_after_calculating_variables = timeit(start_time, f'    Calculate variables for {self.filename}', self.config.print_timing_messages)
        self._initialize_netcdf()
        time_after_initializing_netcdf = timeit(time_after_calculating_variables, f'    Initialize netCDF for {self.filename}', self.config.print_timing_messages)
        self._fill_attributes()
        time_after_filling_attributes = timeit(time_after_initializing_netcdf, f'    Fill attributes for {self.filename}', self.config.print_timing_messages)
        self._fill_netcdf_variables(variables)
        time_after_filling_variables = timeit(time_after_filling_attributes, f'    Fill netCDF variables for {self.filename}', self.config.print_timing_messages)
        self.netcdf_dataset.sync()
        # The .txt mirror writes every variable in the type it has in the netCDF file.
        self.variable_dtypes = {
            name: variable.dtype for name, variable in self.netcdf_dataset.variables.items()}
        time_after_syncing_netcdf = timeit(time_after_filling_variables, f'    Sync netCDF for {self.filename}', self.config.print_timing_messages)
        self.netcdf_dataset.close()
        time_after_closing_netcdf = timeit(time_after_syncing_netcdf, f'    Close netCDF for {self.filename}', self.config.print_timing_messages)
        metadata_filename = Path(self.config.json, f'{self.filename}.json')
        with open(metadata_filename, 'w') as metadata_file:
            json.dump(self._generate_metadata(), metadata_file, indent=2)
        time_after_saving_metadata = timeit(time_after_closing_netcdf, f'    Write metadata for {self.filename}', self.config.print_timing_messages)
        if self.config.do_txt:
            self._produce_csv_file(variables)
        _ = timeit(time_after_saving_metadata, f'    Write CSV for {self.filename}', self.config.print_timing_messages)

    def _initialize_netcdf(self):
        self.netcdf_dataset.createDimension('time', self.data.shape[0])
        self.netcdf_dataset.createDimension('string_of_20chars', 20)
        self.netcdf_dataset.createDimension('calendar_components', 6)
        self.netcdf_dataset.createDimension('string_of_10chars', 10)
        self.netcdf_dataset.createDimension('string_of_200chars', 200)
        self.netcdf_dataset.createDimension('dim_concerns', 6)
        self.netcdf_dataset.createDimension('mip_nmodels', 17)
        self.netcdf_dataset.createDimension('nchar', 40)

        self.netcdf_dataset.createVariable('time', 'i4', ('time',), zlib=True)
        self.netcdf_dataset['time'].standard_name = 'time'
        self.netcdf_dataset['time'].long_name = 'sample_time_in_seconds_since_january_1_1970'
        self.netcdf_dataset['time'].units = 'seconds since 1970-01-01T00:00:00Z'
        self.netcdf_dataset['time'].comment = (
            f'POSIX time. Number of seconds since January 1, 1970 in UTC. {TIME_AVERAGING_COMMENT}')

        self.netcdf_dataset.createVariable('start_time', 'i4', ('time',), zlib=True)
        self.netcdf_dataset['start_time'].long_name = 'sample_start_time_in_seconds_since_january_1_1970'
        self.netcdf_dataset['start_time'].units = 'seconds since 1970-01-01T00:00:00Z'
        self.netcdf_dataset['start_time'].comment = (
            'POSIX start time. Number of seconds since January 1, 1970 in UTC. Beginning of the'
            ' averaging interval (time_interval).')

        self.netcdf_dataset.createVariable('time_interval', 'i4', ('time',), zlib=True)
        self.netcdf_dataset['time_interval'].long_name = 'sample_time_interval_in_seconds'
        self.netcdf_dataset['time_interval'].units = 'seconds'
        self.netcdf_dataset['time_interval'].comment = 'Total number of seconds of the averaging interval.'

        self.netcdf_dataset.createVariable('datetime', 'S1', ('time', 'string_of_20chars',), zlib=True)
        self.netcdf_dataset['datetime'].long_name = 'air_sample_date_and_time_in_UTC'
        self.netcdf_dataset['datetime'].comment = (
            f'Air sample date and time in UTC ISO 8601 format. {TIME_AVERAGING_COMMENT}')

        self.netcdf_dataset.createVariable('time_decimal', 'f8', ('time',), zlib=True)
        self.netcdf_dataset['time_decimal'].long_name = 'sample_decimal_year_in_UTC'
        self.netcdf_dataset['time_decimal'].comment = f'Decimal year in UTC. {TIME_AVERAGING_COMMENT}'

        self.netcdf_dataset.createVariable(
            'time_components', 'i2', ('time', 'calendar_components',), fill_value=-9, zlib=True)
        self.netcdf_dataset['time_components'].long_name = 'integer_components_of_UTC_date/time'
        self.netcdf_dataset['time_components'].order = 'year, month, day, hour, minute, second'
        self.netcdf_dataset['time_components'].comment = (
            f'Calendar time components as integers. Times and dates are UTC. {TIME_AVERAGING_COMMENT}')

        self.netcdf_dataset.createVariable(
            'solartime_components', 'i2', ('time', 'calendar_components',), fill_value=-9, zlib=True)
        self.netcdf_dataset['solartime_components'].long_name = 'integer_components_of_local_solar_date/time'
        self.netcdf_dataset['solartime_components'].order = 'year, month, day, hour, minute, second'
        self.netcdf_dataset['solartime_components'].comment = (
            'Calendar local solar time components as integers. UTC time is converted to local solar'
            f' time based on longitude and day-of-year. {TIME_AVERAGING_COMMENT}')

        tracer = self.config.tracer
        self.netcdf_dataset.createVariable('value', 'f4', ('time',), fill_value=FLOAT_FILL_VALUE, zlib=True)
        self.netcdf_dataset['value'].long_name = tracer.value_long_name
        # Tracers with no applicable CF standard name leave the attribute out altogether rather
        # than report an empty one.
        if tracer.value_standard_name:
            self.netcdf_dataset['value'].standard_name = tracer.value_standard_name
        self.netcdf_dataset['value'].units = tracer.value_units
        self.netcdf_dataset['value'].comment = tracer.value_comment
        self.netcdf_dataset['value'].scale_comment = tracer.calibration_scale

        self.netcdf_dataset.createVariable('nvalue', 'i4', ('time',), fill_value=INT_FILL_VALUE, zlib=True)
        self.netcdf_dataset['nvalue'].long_name = 'number_of_measurements_contributing_to_reported_value'
        self.netcdf_dataset['nvalue'].comment = (
            'Number of individual measurements used to compute reported value.'
            ' See provider_comment if available.')

        self.netcdf_dataset.createVariable('value_std_dev', 'f4', ('time',), fill_value=FLOAT_FILL_VALUE, zlib=True)
        self.netcdf_dataset['value_std_dev'].long_name = 'standard_deviation_in_reported_value'
        self.netcdf_dataset['value_std_dev'].units = tracer.value_units
        self.netcdf_dataset['value_std_dev'].comment = (
            'This is the standard deviation of the reported mean value when nvalue is greater than 1.'
            ' See provider_comment if available.')

        self.netcdf_dataset.createVariable('latitude', 'f4', ('time',), fill_value=FLOAT_FILL_VALUE, zlib=True)
        self.netcdf_dataset['latitude'].standard_name = 'latitude'
        self.netcdf_dataset['latitude'].long_name = 'sample_latitude_in_decimal_degrees'
        self.netcdf_dataset['latitude'].units = 'degrees_north'
        self.netcdf_dataset['latitude'].comment = 'Latitude at which air sample was collected.'

        self.netcdf_dataset.createVariable('longitude', 'f4', ('time',), fill_value=FLOAT_FILL_VALUE, zlib=True)
        self.netcdf_dataset['longitude'].standard_name = 'longitude'
        self.netcdf_dataset['longitude'].long_name = 'sample_longitude_in_decimal_degrees'
        self.netcdf_dataset['longitude'].units = 'degrees_east'
        self.netcdf_dataset['longitude'].comment = (
            'Longitude at which air sample was collected using a range of -180 degrees to +180 degrees.')

        self.netcdf_dataset.createVariable('altitude', 'f4', ('time',), fill_value=FLOAT_FILL_VALUE, zlib=True)
        self.netcdf_dataset['altitude'].standard_name = 'altitude'
        self.netcdf_dataset['altitude'].long_name = 'sample_altitude_in_meters_above_sea_level'
        self.netcdf_dataset['altitude'].units = 'm'
        self.netcdf_dataset['altitude'].comment = \
            'Altitude (in meters above sea level). See provider_comment if available.'
        self.netcdf_dataset['altitude'].provider_comment = (
            'Altitude for this dataset is the sum of surface elevation (masl) and sample intake height'
            ' (magl).')

        self.netcdf_dataset.createVariable('intake_height', 'f4', ('time',), fill_value=FLOAT_FILL_VALUE, zlib=True)
        self.netcdf_dataset['intake_height'].long_name = \
            'sample_intake_height_in_meters_above_ground_level'
        self.netcdf_dataset['intake_height'].units = 'm'
        self.netcdf_dataset['intake_height'].comment = \
            'Sample intake height in meters above ground level (magl). See provider_comment if available.'

        self.netcdf_dataset.createVariable('qc_flag', 'S1', ('time',), fill_value='-', zlib=True)
        self.netcdf_dataset['qc_flag'].long_name = 'quality_control_flag'
        self.netcdf_dataset['qc_flag'].comment = (
            'This quality control flag is provided by the contributing PIs. See provider_comment if'
            ' available.')
        self.netcdf_dataset['qc_flag'].provider_comment = (
            '- Flag U = data correct before manual quality control - Flag O = data correct after manual'
            ' quality control, other flags denote incorrect data. Data processing at ICOS ATC is described'
            ' in [Hazan et al., 2016], doi:10.5194/amt-9-4719-2016.')

        self._create_optional_variables('identifier')

        self.netcdf_dataset.createVariable('icos_datalevel', 'i1', ('time',), fill_value=127, zlib=True)
        self.netcdf_dataset['icos_datalevel'].long_name = 'icos_data_release_level'
        self.netcdf_dataset['icos_datalevel'].comment = (
            'Level 0 means pre-ICOS or non-ICOS data (processing by PI); Level 1 means NRT=near real-time'
            ' data (Automatic Quality Control by ICOS ATC) delay max 24 hrs; Level 15 (1.5) means FastTrack'
            ' data (Automatic and some manual QC and reprocessed calibration and target corrections by ATC'
            ' and PI); Level 2 means final quality data (Manual and automatic QC by PI and ATC - Data'
            ' processing at ICOS ATC is described in [Hazan et al., 2016], doi:10.5194/amt-9-4719-2016.')

        self._create_optional_variables('measurement')

        self.netcdf_dataset.createVariable('obs_flag', 'i1', ('time',), fill_value=INT_FILL_VALUE, zlib=True)
        self.netcdf_dataset['obs_flag'].long_name = 'obs_flag'
        self.netcdf_dataset['obs_flag'].units = 'binary'
        self.netcdf_dataset['obs_flag'].comment = (
            'Determined by data provider (1: large spatial scale representation; 0: local/regional'
            ' influence). The implementation of this flag is still being developed.')

        self.netcdf_dataset.createVariable('obspack_id', 'S1', ('time', 'string_of_200chars',), zlib=True)
        self.netcdf_dataset['obspack_id'].long_name = 'unique_ObsPack_identification_string'
        self.netcdf_dataset['obspack_id'].comment = (
            'ObsPack observation identification string. Unique across ALL ObsPack data products. Includes'
            ' Obspack name, data set name, and ObsPack observation number delimited by a tilde (~).')

        self.netcdf_dataset.createVariable('assimilation_concerns', 'i1', ('time', 'dim_concerns'), zlib=True)
        self.netcdf_dataset['assimilation_concerns'].long_name = 'assimilation_concerns'
        self.netcdf_dataset['assimilation_concerns'].units = 'NA'
        self.netcdf_dataset['assimilation_concerns'].order = \
            'time window, representivity, variability, under review, wdcgg-background, scale_conversion'
        self.netcdf_dataset['assimilation_concerns'].comment = (
            'Values in this array indicate if the given observation has the assimilation concern defined'
            ' by each column. A value of 0 means that there is no concern or it is not known to exist,'
            ' and a non-zero value means that this concern does exist. Data suitable for a global scale'
            ' model in general will have a 0 in the time window, representivity, and variability columns'
            ' of this variable. The implementation of this variable is still being developed.')

        self.netcdf_dataset.createVariable('obs_num', 'i4', ('time',), zlib=True)
        self.netcdf_dataset['obs_num'].long_name = 'unique_dataset_observation_number'
        self.netcdf_dataset['obs_num'].comment = \
            f'Unique observation number in this data set.  Range is from 1 to {self.data.shape[0] + 1}'

        self.netcdf_dataset.createVariable('obspack_num', 'i4', ('time',), zlib=True)
        self.netcdf_dataset['obspack_num'].long_name = 'unique_ObsPack_observation_number'
        self.netcdf_dataset['obspack_num'].comment = (
            'Unique observation index number across all data sets in the ObsPack data product. '
            'Range is from 1 to max_obspack_num')

    def _optional_variables(self) -> list[str]:
        """The optional variables the tracer writes, in the order of `OPTIONAL_VARIABLES`."""
        written = set(self.config.tracer.columns.values())
        return [name for name in OPTIONAL_VARIABLES if name in written]

    def _create_optional_variables(self, kind: str) -> None:
        """Create the optional variables of the tracer of one kind; see `OptionalVariable`."""
        for name in self._optional_variables():
            variable = OPTIONAL_VARIABLES[name]
            if variable.kind != kind:
                continue
            if variable.string_length is not None:
                dimension = f'string_of_{variable.string_length}chars'
                if dimension not in self.netcdf_dataset.dimensions:
                    self.netcdf_dataset.createDimension(dimension, variable.string_length)
                self.netcdf_dataset.createVariable(name, 'S1', ('time', dimension), zlib=True)
            else:
                fill_value = INT_FILL_VALUE if variable.dtype == 'i4' else FLOAT_FILL_VALUE
                self.netcdf_dataset.createVariable(
                    name, variable.dtype, ('time',), fill_value=fill_value, zlib=True)
            self.netcdf_dataset[name].long_name = variable.long_name
            if variable.kind == 'measurement':
                self.netcdf_dataset[name].units = self.config.tracer.value_units
            self.netcdf_dataset[name].comment = variable.comment
            if variable.provider_comment:
                self.netcdf_dataset[name].provider_comment = variable.provider_comment

    def _fill_attributes(self):
        """
        Fill the attributes of the netCDF file.
        Most value are default and copied from Obspack V7 2021 and some need to be replaced
        with actual info before writing to netCDF.
        """

        attributes: dict[str, Any] = {
            'site_code': self.station.id,
            'site_name': self.station.org.name,
            'site_country': self.station.countryCode or COUNTRY_CODE[self.station.id],
            'site_latitude': self.station.location.lat if self.station.location is not None else np.nan,
            'site_longitude': self.station.location.lon if self.station.location is not None else np.nan,
            'site_elevation': (
                self.station.location.alt
                if self.station.location is not None and self.station.location.alt is not None
                else np.nan),
            'site_elevation_unit': 'masl',
            'site_position_comment': (
                'This is the nominal location of the site. The sampling location at many sites has changed'
                ' over time, and we report here the most recent nominal location. The actual sampling'
                ' location for each observation is not necessarily the site location. The sampling locations'
                ' for each observation are reported in the latitude, longitude, and altitude variables.'),
            'site_utc2lst': self.station_extra_info.timezone,
            'site_utc2lst_comment': (
                'Add site_utc2lst hours to convert a time stamp in UTC (Coordinated Universal Time) to LST'
                ' (Local Standard Time).'),
            'site_url': self.station.org.self.uri,
            'site_oscar_id': self.station_extra_info.oscar_id,
            'warning_dataset_scale': self.config.tracer.scale_warning,
            'dataset_creation_date': self.dataset_creation_data.isoformat().replace('+00:00', 'Z'),
            'dataset_num': self.nc_cnt,
            'dataset_name': self.filename,
            'dataset_globalview_prefix': f'{self.station.id}_{self.station_extra_info.lab_id}C0',
            'dataset_process': "PassThru",
            'dataset_alternative_names': 'NA',
            'dataset_alternative_names_description': (
                'The attribute dataset_alternative_names is used to identify all other dataset names'
                ' that have been used for the record in this dataset. To obtain the full record for'
                ' this dataset please use all alternatively named datasets that appear in this ObsPack'
                ' product and the corresponding release of other ObsPacks if applicable.'),
            'dataset_alternative_names_comment': '',
            'dataset_parameter': self.config.tracer.parameter,
            'dataset_project': self.project,
            'dataset_platform': 'fixed',
            'dataset_map': (
                f'https://meta.icos-cp.eu/station/?station=/resources/stations/AS_{self.station.id}'
                '&icon=https://static.icos-cp.eu/share/stations/icons/as.png'),
            'dataset_selection': f'{self.config.tracer.sampling.selection} from {self.height} magl intake',
            'dataset_selection_tag': f'all-{self.height}magl',
            'dataset_comment': (
                'Please note that some datasets included in past Obspack releases are now provided'
                ' by the ICOS program. The valid data selection scheme for ICOS datasets may differ'
                ' significantly from the selection scheme provided previously by contributing laboratories.'),
            'dataset_contains_ICOS_L1_and_or_L2_data': self.station_extra_info.icos_labeled,
            'dataset_calibration_scale': self.config.tracer.calibration_scale,
            'dataset_start_date': self.data.index[0].isoformat().replace('+00:00', 'Z'),
            'dataset_stop_date': self.data.index[-1].isoformat().replace('+00:00', 'Z'),
            **self._data_frequency_attributes(),
            'dataset_time_window_lst': '0-23',
            'dataset_time_window_utc': '0-23',
            'dataset_time_window_exclusion': 'F',
            'dataset_intake_ht': self.height,
            'dataset_intake_ht_unit': 'magl',
            'dataset_description': (
                'This data package is intended for use in carbon cycle inverse modeling, model evaluation,'
                ' and satellite validation studies. Please report errors and send comments'
                ' regarding this product to the ObsPack originators. Please read carefully the ObsPack'
                ' Fair Use statement and cite appropriately. DOI metadata for this product are available'
                f' at https://commons.datacite.org/doi.org/{self.config.doi}.'),
            'dataset_usage_url': f'https://doi.org/{self.config.doi}',
            'dataset_usage_description': (
                'In addition to this product\'s citation we ask that you please cite the following'
                ' provider citations when using data from this dataset.'),
            'dataset_provider_citation_total': str(len(self.citations))}

        for i in range(0, len(self.citations)):
            attributes.update({f'dataset_provider_citation_{i + 1}': self.citations[i]})

        more_attributes: dict[str, Any] = {
            'dataset_provider_license': (
                'DATA POLICY: ICOS DATA is licensed under a Creative Commons Attribution 4.0 international'
                ' licence (http://creativecommons.org/licenses/by/4.0/.The ICOS data licence is described'
                ' at https://data.icos-cp.eu/licence.'),
            'dataset_provider_license_url': 'http://creativecommons.org/licenses/by/4.0/',
            'dataset_reference_total_listed': 0,
            'dataset_contribution': (
                f'These data are provided by ICOS-RI AND {self.station_extra_info.lab_name} AND ICOS ATC,'
                f' CAL, Carbon Portal. Principal investigators and contributors include {self.persons}.'),
            'obspack_variables_and_attributes': (
                'ObsPack variables and attributes are described at '
                'www.gml.noaa.gov/ccgg/obspack/documentation.html#MetaData'),
            'obspack_name': self.obspack_name,
            'obspack_description': (
                'This data file is part of a data package called Obspack that is intended for use in carbon'
                ' cycle inverse modeling, model evaluation, and satellite validation studies. Please report'
                ' errors and send comments regarding this product to the ObsPack originators. Please read'
                ' carefully the ObsPack Fair Use statement and cite appropriately. DOI metadata for this'
                f' product are available at https://commons.datacite.org/doi.org/{self.config.doi}.'
                ' Please visit http://www.gml.noaa.gov/ccgg/obspack/ for more information.'),
            'obspack_creation_date': self.obspack_creation_date,
            'obspack_warning': (
                'Every effort is made to create the most accurate and precise data product possible.'
                ' Contributors reserve the right to make corrections to this product and data based'
                ' on recalibration of standard gases or for other reasons deemed scientifically justified.'
                ' Contributors to this product are not responsible for results and conclusions based on use'
                ' of this product without regard to this warning.'),
            'obspack_fair_use': (
                'This cooperative data product is made freely available to the scientific community and'
                ' is intended to stimulate and support carbon cycle modeling studies. We rely on the ethics'
                ' and integrity of the user to assure that each contributing national and university'
                ' laboratory receives fair credit for their work. Fair credit will depend on the nature of'
                ' the work and the requirements of the institutions involved. Your use of this data product'
                ' implies an agreement to contact each contributing laboratory for data sets used to discuss'
                ' the nature of the work and the appropriate level of acknowledgement. If this product is'
                ' essential to the work, or if an important result or conclusion depends on this product,'
                ' co-authorship may be appropriate. This should be discussed with the appropriate data'
                ' providers at an early stage in the work. Contacting the data providers is not optional;'
                ' if you use this data product, you must contact the applicable data providers. To help you'
                ' meet your obligation, the data product includes an e-mail distribution list of all data'
                ' providers. This data product must be obtained directly from the ICOS Data Portal at'
                ' https://data.icos-cp.eu/portal/ and we ask you to not re-distribute. In addition to'
                ' the conditions of fair use as stated above, users are requested to include the ObsPack'
                ' product citation in any publication or presentation using the product. The required'
                ' citation is included in every data product.'),
            'obspack_usage_policy': 'https://www.icos-cp.eu/data-services/about-data-portal/data-license',
            'obspack_data_license': 'https://creativecommons.org/licenses/by/4.0/',
            'obspack_identifier_link': f'https://doi.org/{self.config.doi}',
            'obspack_citation': self.obspack_citation,
            'Conventions': 'CF-1.7',
            'nc.institution': 'Unidata',
            'source': 'ICOS RI',
            'history': f'{self.dataset_creation_data.isoformat()} ICOS CP Obspack Python tool'
        }
        attributes.update(more_attributes)

        self.netcdf_dataset.setncatts(attributes)

    def _data_frequency_attributes(self) -> dict[str, Any]:
        """
        The 'dataset_data_frequency' attributes, for data sampled at a fixed interval. Left out
        where the interval varies from row to row, as NOAA does for flask data; 'time_interval'
        holds each row's interval in every case.
        """
        fixed_interval = self.config.tracer.sampling.fixed_interval
        if fixed_interval is None:
            return {}
        return {
            'dataset_data_frequency': fixed_interval / dt.timedelta(hours=1),
            'dataset_data_frequency_unit': 'hour'}

    def _calculate_variables(self) -> dict[str, Any]:
        variables: dict[str, Any] = {}
        # Each row is timed by the start of the interval it covers (the index) and the length of
        # that interval ('Duration'), and reported at its middle, rounded down to the second.
        index: pd.DatetimeIndex = self.data.index
        # Convert to seconds. Subtracting a Timestamp and floor-dividing by a Timedelta is
        # independent of the resolution of the index, unlike `astype('int64')`, which returns the
        # underlying integers in whatever unit the index happens to carry (that unit depends on
        # the pandas version and on how the index was built).
        start_times = ((index - EPOCH) // pd.Timedelta('1s')).to_numpy()
        intervals = (pd.to_timedelta(self.data['Duration']) // pd.Timedelta('1s')).to_numpy()
        half_intervals = intervals // 2
        index_mid = index + pd.to_timedelta(half_intervals, unit='s')
        time_before_calculating_temporal_variables = dt.datetime.now(dt.timezone.utc)
        variables['start_time'] = start_times
        variables['time'] = start_times + half_intervals
        variables['time_interval'] = intervals
        variables['datetime'] = [t.isoformat().replace('+00:00', 'Z') for t in index_mid]
        variables['time_decimal'] = [year_fraction(t) for t in index_mid]
        variables['time_components'] = [extract_temporal_components(t) for t in index_mid]
        variables['solartime_components'] = [
            extract_temporal_components(t, self.station_extra_info.timezone * 3600) for t in index_mid]
        _ = timeit(time_before_calculating_temporal_variables, f'        Calculate time variables for {self.filename}', self.config.print_timing_messages)
        variables['value'] = self.data['Meas'].array
        variables['value_std_dev'] = self.data['Stdev'].array
        variables['nvalue'] = self.data['NbPoints'].array
        variables['latitude'] = self.station.location.lat if self.station.location is not None else np.nan
        variables['longitude'] = self.station.location.lon if self.station.location is not None else np.nan
        variables['altitude'] = (
            float(self.station.location.alt) + self.height
            if self.station.location is not None and self.station.location.alt is not None
            else np.nan)
        variables['intake_height'] = self.height
        variables['qc_flag'] = self.data['Flag'].array
        variables['icos_datalevel'] = self.data['Level'].array
        for source_column, name in self.config.tracer.columns.items():
            variables[name] = self._optional_values(name, source_column)
        variables['obs_flag'] = 1
        variables['obs_num'] = np.arange(1, self.data.shape[0] + 1, 1)
        variables['obspack_num'] = np.arange(self.counter + 1, self.counter + self.data.shape[0] + 1, 1)
        variables['obspack_id'] = [
            f'{self.obspack_name}~{self.filename}~{self.counter + i + 1}' for i in range(self.data.shape[0])]
        variables['assimilation_concerns'] = 0
        return variables

    def _optional_values(self, name: str, source_column: str) -> np.ndarray:
        """
        The values of an optional variable, from its source column. Rows without one, from a data
        type whose files lack the column, are missing: NaN for floats, `INT_FILL_VALUE` for
        integers and an empty string for strings.
        """
        variable = OPTIONAL_VARIABLES[name]
        n_rows = self.data.shape[0]
        values = self.data[source_column] if source_column in self.data.columns else None
        if variable.string_length is not None:
            if values is None:
                return np.full(n_rows, '')
            return np.array(['' if pd.isna(v) else str(v) for v in values])
        if variable.dtype == 'i4':
            if values is None:
                return np.full(n_rows, INT_FILL_VALUE)
            numbers = pd.to_numeric(values, errors='coerce')
            unreadable = numbers.isna() & values.notna()
            if unreadable.any():
                print(
                    f'Warning: {self.filename}: {unreadable.sum()} value(s) of column'
                    f' {source_column} are not numbers; written as missing.')
            return numbers.fillna(INT_FILL_VALUE).astype('int64').to_numpy()
        if values is None:
            return np.full(n_rows, np.nan)
        return values.to_numpy(dtype=float)

    def _fill_netcdf_variables(self, variables: dict[str, Any]):
        for variable, values in variables.items():
            if variable in ['datetime', 'obspack_id'] or (
                    variable in OPTIONAL_VARIABLES
                    and OPTIONAL_VARIABLES[variable].string_length is not None):
                var_shape = self.netcdf_dataset[variable].shape
                self.netcdf_dataset[variable][:] = \
                    np.array(values, f"S{var_shape[1]}").view("S1").reshape(var_shape)
            elif variable in MEASUREMENT_VARIABLES:
                new_values = self._convert_measurement(variable, values)
                # Missing values are NaN in memory, whatever the fill value of the file.
                new_values = np.where(np.isnan(new_values), FLOAT_FILL_VALUE, new_values)
                self.netcdf_dataset[variable][:] = new_values
            else:
                self.netcdf_dataset[variable][:] = values

    def _convert_measurement(self, variable: str, values: Any) -> np.ndarray:
        """
        Convert a measurement variable to the units declared in the files, the same for the
        netCDF file and its .txt mirror. Missing values stay NaN.
        """
        new_values = np.asarray(values, dtype=float) * self.config.tracer.conversion_factor
        # Negative values are impossible for a mole fraction, but valid for tracers such as
        # Delta-14C, and for some variables, such as the bias `icos_STTB`, whatever the tracer.
        # Sentinels are already gone by now; this only removes genuine negatives.
        may_be_negative = variable in OPTIONAL_VARIABLES and OPTIONAL_VARIABLES[variable].may_be_negative
        if not may_be_negative and self.config.tracer.clip_negatives:
            new_values[new_values < 0] = np.nan
        return new_values

    def _produce_csv_file(self, variables: dict[str, Any]):
        start_time = dt.datetime.now(dt.timezone.utc)
        optional_variables = self._optional_variables()
        order_of_variables = [
            'datetime', 'year', 'month', 'day', 'hour', 'minute', 'second',
            'time', 'start_time', 'time_interval', 'time_decimal', 'value', 'value_std_dev', 'nvalue',
            'qc_flag', 'icos_datalevel',
            *[name for name in optional_variables if OPTIONAL_VARIABLES[name].kind == 'measurement'],
            *[name for name in optional_variables if OPTIONAL_VARIABLES[name].kind == 'identifier'],
            'latitude', 'longitude', 'altitude', 'intake_height', 'obs_flag', 'obs_num', 'obspack_num',
            'obspack_id'
        ]
        # The same calendar components as the netCDF variable 'time_components', at the middle of
        # each row's interval like 'datetime'.
        time_components: dict[str, Any] = dict(zip(
            ['year', 'month', 'day', 'hour', 'minute', 'second'],
            np.array(variables['time_components']).reshape(-1, 6).T, strict=True))
        csv_data = pd.DataFrame(columns=order_of_variables)
        time_after_initializing_csv = timeit(start_time, f'        Initialize CSV data table for {self.filename}', self.config.print_timing_messages)
        for variable in order_of_variables:
            if variable in MEASUREMENT_VARIABLES:
                csv_data[variable] = self._convert_measurement(variable, variables[variable])
            elif variable in OPTIONAL_VARIABLES and OPTIONAL_VARIABLES[variable].string_length is not None:
                # An empty string would leave an empty column in a space-separated file.
                csv_data[variable] = [value or TXT_STRING_FILL_VALUE for value in variables[variable]]
            elif variable in variables.keys():
                csv_data[variable] = variables[variable]
            elif variable in ['year', 'month', 'day', 'hour', 'minute', 'second']:
                csv_data[variable] = time_components[variable]
            else:
                print(f'Variable {variable} is not defined but is requested by the CSV file, skipping.')
        # Float variables are written in their netCDF type, which pandas prints at the shortest
        # length that represents the value exactly: '0.000405536' for a float32 mole fraction,
        # all digits for the float64 decimal time. Fixed decimals would lose the mole fractions.
        for variable in csv_data.columns:
            dtype = self.variable_dtypes.get(variable)
            if dtype is not None and np.issubdtype(dtype, np.floating):
                csv_data[variable] = csv_data[variable].astype(dtype)
        time_after_filling_csv = timeit(time_after_initializing_csv, f'        Fill CSV data table for {self.filename}', self.config.print_timing_messages)
        csv_path = Path(self.config.txt, f'{self.filename}.txt')
        skipped_variables = set(variables.keys()).difference(set(order_of_variables))
        header = self._create_txt_header(skipped_variables=skipped_variables)
        time_after_creating_csv_header = timeit(time_after_filling_csv, f'        Create header for CSV {self.filename}', self.config.print_timing_messages)
        with open(csv_path, 'w') as csv_file:
            for line in header:
                csv_file.write(f'{line}\n')
        time_after_writing_csv_header = timeit(time_after_creating_csv_header, f'        Write header for CSV {self.filename}', self.config.print_timing_messages)
        csv_data.to_csv(
            csv_path, mode='a', sep=' ', na_rep=TXT_FLOAT_FILL_VALUE, header=True, index=False)
        _ = timeit(time_after_writing_csv_header, f'        Write CSV data for {self.filename}', self.config.print_timing_messages)

    def _create_txt_header(self, skipped_variables: set[str]) -> list[str]:
        with open(self.config.header) as f:
            header_template = f.readlines()
        stream = os.popen(f'ncdump -h {self.path_to_netcdf_file.resolve()}')
        header_netcdf = stream.readlines()
        header_filtered: list[str] = []
        header_variables = [
            '#', '# ------------------------------------------------------------->>>>',
            '# VARIABLE ATTRIBUTES', '#']
        for line in header_netcdf:
            if line.startswith('\t\t'):
                cleaned_line = line.strip('\t\n; ')
                index_of_separator = cleaned_line.find(' = ')
                key = cleaned_line[:index_of_separator]
                val = cleaned_line[index_of_separator + 3:]
                # ncdump quotes text values and leaves numbers bare.
                val = val.strip('"') if val.startswith('"') else without_ncdump_type_suffixes(val)
                val = as_written_to_txt(key, val)
                if key.startswith(':'):
                    header_filtered.append(TXT_HEADER_SEPARATOR.join([f'# {key[1:]}', val]))
                elif key.startswith('string :'):
                    header_filtered.append(TXT_HEADER_SEPARATOR.join([f'# {key[8:]}', val]))
                elif key.split(':')[0] not in skipped_variables:
                    header_variables.append(TXT_HEADER_SEPARATOR.join([f'# {key}', val]))
        header_variables.append('#')
        header_variables.append('# VARIABLE ORDER')
        header_variables.append('#')
        # As in NOAA's ObsPack products, the count includes this first line and the line naming
        # the columns that follows the header proper, so that it is the line number of the latter.
        h_len = len(header_template) + len(header_filtered) + len(header_variables) + 2

        txt_header: list[str] = [f'# header_lines : {h_len}']
        for header_line in header_template:
            line = header_line.replace('\n', '')
            if 'doi_xxx' in line:
                line = line.replace('doi_xxx', self.config.doi)
            if 'citation_xxx' in line:
                line = line.replace('citation_xxx', self.obspack_citation)
            if 'obspack_xxx' in line:
                line = line.replace('obspack_xxx', self.obspack_name)
            if 'dataset_xxx' in line:
                line = line.replace('dataset_xxx', self.filename)
            txt_header.append(line)
        for line in header_filtered:
            txt_header.append(line)
        for line in header_variables:
            txt_header.append(line)
        return txt_header

    def _generate_metadata(self) -> dict[str, Any]:
        """Generate and upload metadata."""
        tracer = self.config.tracer
        # Only the data types the tracer actually provides are listed.
        data_types = _enumerate(
            [DATA_TYPE_DESCRIPTIONS[data_type] for data_type in DATA_TYPE_DESCRIPTIONS
             if data_type in tracer.specs.values()])
        # Tracers with no calibration scale leave the sentence about it out entirely rather
        # than report an empty scale.
        calibration = (
            f' The measurements were calibrated using the WMO GAW calibration scale'
            f' {tracer.calibration_scale}.' if tracer.calibration_scale else '')

        hashsum_of_previous_version = get_prev_by_name(filename=self.path_to_netcdf_file.name)

        metadata_for_upload: dict[str, Any] = {
            "submitterId": "CP",
            "hashSum": get_hash_sum(path=self.path_to_netcdf_file),
            "fileName": self.path_to_netcdf_file.name,
            "specificInfo": {
                "station": self.station.org.self.uri,
                "samplingHeight": self.height,
                "production": {
                    "creator": self.author_uris[0] if len(self.author_uris) > 0 else "http://meta.icos-cp.eu/resources/organizations/CP",
                    "contributors": self.author_uris[1:] if len(self.author_uris) > 1 else [],
                    "hostOrganization": "http://meta.icos-cp.eu/resources/organizations/CP",
                    "comment": (
                        f"This data file contains high accuracy European ObsPack observational timeseries"
                        f" in netCDF format of {tracer.metadata_quantity}"
                        f" collected at {self.station.org.name} ({self.height} m).{calibration}"
                        f" Included are (all whenever available) {data_types}."
                        f" It is part of {self.config.obspack_product_description} and is intended for use"
                        f" in carbon cycle inverse modeling, model evaluation, and satellite validation"
                        f" studies. Metadata for the full {tracer.species} product release are available"
                        f" at https://commons.datacite.org/doi.org/{self.config.doi}."
                        f" Please also visit http://www.gml.noaa.gov/ccgg/obspack/ for more information."
                        f" If you use these data in your research, please consider citing the full ObsPack"
                        f" release that this file is part of"
                        f" (https://commons.datacite.org/doi.org/{self.config.all_tracers_obspack_doi})."),
                    "creationDate": self.dataset_creation_data.isoformat().replace('+00:00', 'Z'),
                    "sources": self.hashsums
                }
            },
            "objectSpecification": tracer.obspack_obj_spec,
            "references": {
                "autodeprecateSameFilenameObjects": True,
                "keywords": (
                    ([tracer.calibration_scale] if tracer.calibration_scale else [])
                    + [tracer.metadata_keyword])
            }
        }

        # Not strictly needed as long as "autodeprecateSameFilenameObjects" is set to True
        if hashsum_of_previous_version is not None:
            metadata_for_upload["isNextVersionOf"] = [hashsum_of_previous_version]

        return metadata_for_upload


# The type suffix ncdump appends to a number in its CDL output: 'b' (byte), 's' (short), 'f'
# (float), 'L'/'LL' (64-bit integer) and the unsigned 'UB', 'US', 'U', 'UL', 'ULL'.
NCDUMP_TYPE_SUFFIX = re.compile(r'(?<=[0-9.NaInfity])(?:UB|US|ULL|UL|U|LL|L|b|s|f)$')


def without_ncdump_type_suffixes(value: str) -> str:
    """
    Remove the type suffixes ncdump appends to numbers ('-9b' -> '-9', 'NaNf' -> 'NaN',
    '1019LL' -> '1019'), so that the .txt header reads like NOAA's. `value` is a bare, numeric
    ncdump value, possibly a comma-separated list of them.
    """
    return ', '.join(NCDUMP_TYPE_SUFFIX.sub('', number) for number in value.split(', '))


def as_written_to_txt(attribute: str, value: str) -> str:
    """
    The value of a netCDF variable attribute as the .txt header reports it. The header describes
    the .txt file, so a NaN `_FillValue` is reported as `TXT_FLOAT_FILL_VALUE`, which is what the
    .txt file holds in place of NaN. `attribute` is the ncdump key, as in 'value:_FillValue'.
    """
    if attribute.endswith(':_FillValue') and value == 'NaN':
        return TXT_FLOAT_FILL_VALUE
    return value


def _enumerate(items: list[str]) -> str:
    """Join items into an enumeration reading 'a, b and c'."""
    if not items:
        return ''
    *all_but_last, last = items
    if not all_but_last:
        return last
    return f"{', '.join(all_but_last)} and {last}"


def get_prev_by_name(filename: str) -> str | None:
    # Every ObsPack result specification, so that a dataset finds its previous version whichever
    # tracer it is about.
    specs = '\n'.join(
        f'            <{tracer.obspack_obj_spec}>'
        for tracer in TRACERS.values() if tracer.obspack_obj_spec)
    query = f"""
    PREFIX cpmeta: <http://meta.icos-cp.eu/ontologies/cpmeta/>
    SELECT ?dobj
    WHERE {{
        VALUES ?spec {{
{specs}
        }}
        ?dobj cpmeta:hasObjectSpec ?spec .
        ?dobj cpmeta:hasName ?fileName .
        ?dobj cpmeta:hasSizeInBytes ?size .
        FILTER(STRSTARTS(str(?fileName), "{filename}"))
        FILTER NOT EXISTS {{[] cpmeta:isNextVersionOf ?dobj}}
    }}
    """
    sparql_res: SparqlResults = meta.sparql_select(query=query)
    if sparql_res.bindings:
        dobj_value = sparql_res.bindings[0]['dobj']
        assert isinstance(dobj_value, BoundUri)
        prev_uri = dobj_value.uri
        return prev_uri.split('/')[-1]
    else:
        print(f'No previous version found for data object of file "{filename}".')
        return None
