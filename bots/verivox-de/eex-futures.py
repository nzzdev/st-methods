import os
from datetime import datetime, timedelta

import numpy as np
import pandas as pd
import requests
from dateutil.easter import easter
from requests.adapters import HTTPAdapter
from requests.exceptions import RequestException
from urllib3.util.retry import Retry


API_URL = 'https://api.eex-group.com/pub/market-data/table-data'
HISTORICAL_PATH = './data/eex-power-stock-historical.tsv'
DASH_FULL_PATH = './data/eex-ac-stock-dash_full.csv'
DASH_SHORT_PATH = './data/eex-ac-stock-dash.csv'
REFERENCE_COLUMNS = ('2022', 'Vorkrisenniveau²')


def eex_trading_days(year: int) -> pd.DatetimeIndex:
    """Return EEX Power Derivatives Europe trading days (Mon-Fri minus holidays)."""
    sunday = pd.Timestamp(easter(year))
    holidays = {
        pd.Timestamp(year, 1, 1),
        sunday - pd.Timedelta(days=2),  # Good Friday
        sunday + pd.Timedelta(days=1),  # Easter Monday
        pd.Timestamp(year, 5, 1),
        pd.Timestamp(year, 12, 24),
        pd.Timestamp(year, 12, 25),
        pd.Timestamp(year, 12, 26),
        pd.Timestamp(year, 12, 31),
    }
    days = pd.date_range(f'{year}-01-01', f'{year}-12-31', freq='B', name='Datum')
    return days[~days.isin(holidays)]


def front_year_maturity(trade_year: int) -> str:
    """Front-year German power base future traded during trade_year (Cal Y+1)."""
    return f'{trade_year + 1}01'


def query_windows(today, base_year: int, lookback_days: int = 30):
    """Split the EEX lookup window by trade year so each year uses its own front-year maturity."""
    today_ts = pd.Timestamp(today).normalize()
    end_date = today_ts - pd.Timedelta(days=1)
    start_date = today_ts - pd.Timedelta(days=lookback_days)
    if end_date < start_date:
        return []

    first_year = max(start_date.year, int(base_year))
    windows = []
    for trade_year in range(first_year, end_date.year + 1):
        win_start = max(start_date, pd.Timestamp(trade_year, 1, 1))
        win_end = min(end_date, pd.Timestamp(trade_year, 12, 31))
        if win_start <= win_end:
            windows.append((trade_year, front_year_maturity(trade_year), win_start, win_end))
    return windows


def parse_eex_table_response(payload, trade_year: int, max_date) -> pd.Series:
    """Validate and normalize an EEX table-data JSON response for one trade year."""
    empty = pd.Series(dtype=float, name=str(trade_year), index=pd.DatetimeIndex([], name='Datum'))
    if not isinstance(payload, dict):
        return empty

    header = payload.get('header', [])
    data = payload.get('data', [])
    if not header or not data:
        return empty

    df = pd.DataFrame(data, columns=header)
    missing_cols = {'tradeDate', 'settlPx'} - set(df.columns)
    if missing_cols:
        print(f'EEX response for {trade_year} is missing expected columns: {missing_cols}.')
        return empty

    dates = pd.to_datetime(df['tradeDate'], errors='coerce').dt.normalize()
    prices = pd.to_numeric(df['settlPx'], errors='coerce')
    max_ts = pd.Timestamp(max_date).normalize()

    valid = (
        dates.notna()
        & (dates.dt.year == int(trade_year))
        & (dates <= max_ts)
        & prices.notna()
        & np.isfinite(prices)
        & (prices > 0)
    )
    if 'maturityDate' in df.columns:
        expected_maturity = front_year_maturity(int(trade_year))
        valid &= df['maturityDate'].astype(str).str.strip() == expected_maturity

    if not valid.any():
        return empty

    result = pd.Series(
        prices.loc[valid].round(2).astype(float).to_numpy(),
        index=pd.DatetimeIndex(dates.loc[valid], name='Datum'),
        name=str(trade_year),
    )
    result = result.sort_index()
    return result[~result.index.duplicated(keep='last')]


def roll_historical_to_year(dfold: pd.DataFrame, target_year: int) -> pd.DataFrame:
    """Roll historical comparison table onto target_year's EEX trading calendar."""
    target_year = int(target_year)
    target_col = str(target_year)
    dfold = dfold.copy()
    dfold.index = pd.to_datetime(dfold.index).normalize()
    dfold.index.name = 'Datum'

    if not dfold.empty and int(dfold.index.year.max()) == target_year:
        if target_col not in dfold.columns:
            dfold.insert(0, target_col, np.nan)
        return dfold

    trading_days = eex_trading_days(target_year)
    cols = list(dfold.columns)

    numeric = pd.DataFrame(index=dfold.index)
    for col in cols:
        numeric[col] = pd.to_numeric(dfold[col], errors='coerce')

    # Anchor existing MM-DD observations onto target_year so edge days
    # (e.g. Jan 4 between Jan 2 and Jan 5) interpolate accurately.
    anchored_dates = pd.to_datetime(
        numeric.index.strftime(f'{target_year}-%m-%d'),
        format='%Y-%m-%d',
        errors='coerce',
    )
    valid_anchor = anchored_dates.notna()
    anchored = numeric.loc[valid_anchor].copy()
    anchored.index = pd.DatetimeIndex(anchored_dates[valid_anchor], name='Datum')
    anchored = anchored.sort_index()
    anchored = anchored[~anchored.index.duplicated(keep='last')]

    combined_index = anchored.index.union(trading_days).sort_values()
    out = anchored.reindex(combined_index).interpolate(method='time', limit_direction='both')
    out = out.reindex(trading_days)
    out.index.name = 'Datum'

    if target_col in out.columns:
        out[target_col] = np.nan
    else:
        out.insert(0, target_col, np.nan)
    return out


def merge_eex_prices(dfold: pd.DataFrame, fetched_by_year: dict) -> tuple[pd.DataFrame, str]:
    """Merge per-year front-year prices into dfold, rolling the calendar only on new-year data."""
    updated = dfold.copy()
    updated.index = pd.to_datetime(updated.index).normalize()
    updated.index.name = 'Datum'
    for col in updated.columns:
        updated[col] = pd.to_numeric(updated[col], errors='coerce')

    base_year = int(updated.index.year.max())

    for trade_year in sorted(int(y) for y in fetched_by_year):
        series = fetched_by_year[trade_year]
        if series is None or series.empty:
            continue
        series = pd.to_numeric(series, errors='coerce').dropna()
        series.index = pd.to_datetime(series.index).normalize()
        series = series.loc[series.index.year == trade_year]
        if series.empty or trade_year < base_year:
            continue

        if trade_year > base_year:
            updated = roll_historical_to_year(updated, trade_year)
            base_year = trade_year

        col = str(trade_year)
        if col not in updated.columns:
            updated.insert(0, col, np.nan)

        extra_dates = series.index.difference(updated.index)
        if len(extra_dates) > 0:
            ref_cols = [c for c in updated.columns if c != col]
            updated = updated.reindex(updated.index.union(extra_dates)).sort_index()
            updated.index.name = 'Datum'
            if ref_cols:
                updated[ref_cols] = updated[ref_cols].interpolate(
                    method='time', limit_direction='both'
                )

        updated.loc[series.index, col] = series.round(2).astype(float).values

    active_col = str(base_year)
    if active_col in updated.columns and updated[active_col].notna().any():
        return updated, active_col

    numeric_years = sorted(
        (int(c) for c in updated.columns if str(c).isdigit()),
        reverse=True,
    )
    for yr in numeric_years:
        col = str(yr)
        if updated[col].notna().any():
            return updated, col

    raise RuntimeError('No valid EEX power futures prices available.')


def _anchor_year(series: pd.Series, year: int) -> pd.Series:
    s = pd.to_numeric(series, errors='coerce')
    md = pd.Series(s.index.strftime('%m-%d'), index=s.index)
    if not pd.Timestamp(f'{year}-01-01').is_leap_year:
        md = md.where(md != '02-29', '02-28')
    s.index = pd.DatetimeIndex(pd.to_datetime(md.map(lambda d: f'{year}-{d}')), name='Datum')
    s = s.sort_index()
    return s[~s.index.duplicated(keep='last')]


def build_dashboard_series(dfold: pd.DataFrame, start_year: int = 2025) -> pd.DataFrame:
    """Build continuous daily dashboard time series from start_year onward."""
    year_cols = sorted(
        int(col) for col in dfold.columns
        if str(col).isdigit() and int(col) >= start_year
    )
    anchored = [_anchor_year(dfold[str(yr)], yr) for yr in year_cols]
    if not anchored:
        return pd.DataFrame(columns=['Strom-Terminmarkt'], index=pd.DatetimeIndex([], name='Datum'))

    df_dash = pd.concat(anchored).to_frame(name='Strom-Terminmarkt')
    df_dash.index.name = 'Datum'
    df_dash = df_dash.sort_index()
    df_dash = df_dash[~df_dash.index.duplicated(keep='last')]
    df_dash = df_dash[df_dash.index >= pd.Timestamp(f'{start_year}-01-01')]
    df_dash = df_dash[df_dash['Strom-Terminmarkt'].notna()]
    return df_dash


def prepare_chart_outputs(dfold: pd.DataFrame, year: str) -> tuple[pd.DataFrame, str, str]:
    """Prepare chart DataFrame (ct/kWh), dynamic title, and notes for Q/Datawrapper."""
    dfnew = dfold[[year, *REFERENCE_COLUMNS]].copy()
    for col in dfnew.columns:
        dfnew[col] = pd.to_numeric(
            dfnew[col].replace(r'^\s*$', np.nan, regex=True), errors='coerce'
        )
    # Only bridge interior gaps; never backfill late-year prices across the whole year.
    dfnew[year] = dfnew[year].interpolate(method='linear', limit_area='inside')

    # Convert Euro / MWh to Cent / kWh
    dfnew = dfnew.divide(10).round(3)

    last_valid = dfnew[year].last_valid_index()
    if last_valid is None:
        raise RuntimeError(f'No valid EEX values for chart year {year}.')

    kwh_new = float(dfnew.loc[last_valid, year])
    kwh_old = float(dfnew.loc[last_valid, 'Vorkrisenniveau²'])
    title_kwh_diff = round(kwh_new - kwh_old, 1)
    title_kwh_diff_perc = int(round(100 * (kwh_new - kwh_old) / kwh_old))
    title_kwh = round(kwh_new, 1)
    title_kwh_str = f'{title_kwh:.1f}'.replace('.', ',')

    if title_kwh_diff > 0:
        title = (
            f'Strom kostet im Grosshandel {title_kwh_str} Cent – '
            f'{title_kwh_diff_perc} Prozent mehr als vor der Krise'
        )
    elif title_kwh_diff == 0:
        title = (
            f'Strom kostet im Grosshandel {title_kwh_str} Cent – '
            f'so viel wie vor der Krise'
        )
    else:
        title = (
            f'Strom kostet im Grosshandel {title_kwh_str} Cent – '
            f'{abs(title_kwh_diff_perc)} Prozent weniger als vor der Krise'
        )

    timecode = pd.to_numeric(dfold[year], errors='coerce').last_valid_index()
    timecode_str = timecode.strftime('%-d.\u2009%-m.\u2009%Y')
    notes_chart = (
        '¹ Preise für die Grundlastlieferung Strom im jeweils nächsten Kalenderjahr '
        '(«Frontjahr») im deutschen Marktgebiet.<br>'
        '² Durchschnitt 2018-2020.<br>'
        'Stand: ' + timecode_str
    )

    dfnew[year] = dfnew[year].astype(object).fillna('')
    return dfnew, title, notes_chart


def fetch_eex_prices(session: requests.Session, today, base_year: int) -> dict[int, pd.Series]:
    """Fetch matching front-year settlement prices per trade year from EEX."""
    fetched = {}
    for trade_year, maturity, win_start, win_end in query_windows(today, base_year):
        params = {
            'shortCode': 'DEBY',
            'commodity': 'POWER',
            'pricing': 'F',
            'area': 'DE',
            'product': 'Base',
            'maturity': maturity,
            'startDate': win_start.strftime('%Y-%m-%d'),
            'endDate': win_end.strftime('%Y-%m-%d'),
            'maturityType': 'Year',
            'isRolling': 'true',
        }
        try:
            r = session.get(API_URL, params=params, timeout=20)
            r.raise_for_status()
            series = parse_eex_table_response(r.json(), trade_year=trade_year, max_date=win_end)
            if not series.empty:
                fetched[trade_year] = series
        except RequestException as e:
            print(f'EEX request failed for {trade_year} (maturity {maturity}): {e}')
        except ValueError as e:
            print(f'EEX returned non-JSON response for {trade_year} (maturity {maturity}): {e}')
    return fetched


def write_csv_atomic(df: pd.DataFrame, path: str, sep: str = ',', index: bool = True) -> None:
    tmp_path = f'{path}.tmp'
    df.to_csv(tmp_path, sep=sep, index=index)
    os.replace(tmp_path, path)


if __name__ == '__main__':
    try:
        from datawrapper import Datawrapper

        # set working directory, change if necessary
        os.chdir(os.path.dirname(os.path.abspath(__file__)))
        from helpers import *

        # Datawrapper API key
        dw_key = os.environ['DATAWRAPPER_API']
        dw = Datawrapper(access_token=dw_key)
        dw_id = 'QhtLB'

        headers = {
            'Accept': 'application/json, text/javascript, */*; q=0.01',
            'Accept-Language': 'de,en-US;q=0.9,en;q=0.8,en-GB;q=0.7',
            'Cache-Control': 'no-cache',
            'Pragma': 'no-cache',
            'DNT': '1',
            'Origin': 'https://www.eex.com',
            'Referer': 'https://www.eex.com/',
            'Sec-Fetch-Dest': 'empty',
            'Sec-Fetch-Mode': 'cors',
            'Sec-Fetch-Site': 'cross-site',
            'User-Agent': (
                'Mozilla/5.0 (Linux; Android 6.0; Nexus 5 Build/MRA58N) '
                'AppleWebKit/537.36 (KHTML, like Gecko) '
                'Chrome/147.0.0.0 Mobile Safari/537.36'
            ),
        }
        session = requests.Session()
        retry = Retry(
            total=2,
            connect=2,
            read=2,
            backoff_factor=1,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=['GET'],
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount('https://', adapter)
        session.mount('http://', adapter)
        session.headers.update(headers)

        # Load historical data first so we know which trading-year calendar is active.
        dfold = pd.read_csv(HISTORICAL_PATH, sep='\t', index_col=None)
        dfold['Datum'] = pd.to_datetime(dfold['Datum']).dt.normalize()
        dfold.set_index('Datum', inplace=True)

        today = datetime.today()
        base_year = int(dfold.index.year.max())
        fetched_by_year = fetch_eex_prices(session, today=today, base_year=base_year)

        if not fetched_by_year:
            print('No EEX data received after all attempts. Using existing historical data.')

        dfold, year = merge_eex_prices(dfold, fetched_by_year)
        if fetched_by_year:
            write_csv_atomic(dfold, HISTORICAL_PATH, sep='\t', index=True)

        # Generate CSVs for dashboard (continuous series from 2025 onward)
        df_dash = build_dashboard_series(dfold, start_year=2025)
        write_csv_atomic(df_dash, DASH_FULL_PATH, sep=',', index=True)
        write_csv_atomic(df_dash.tail(2), DASH_SHORT_PATH, sep=',', index=True)

        # Prepare chart data, dynamic title, and notes
        dfnew, title, notes_chart = prepare_chart_outputs(dfold, year)

        # run Q function
        update_chart(
            id='addc121537e4d1aed887b57de0582f99',
            title=title,
            notes=notes_chart,
            data=dfnew,
        )

        # Rename column for Datawrapper
        df_dw = dfnew.rename(columns={'Vorkrisenniveau²': 'Vorkrisen-Niveau²'}).reset_index()

        # update Datawrapper chart (including year-dependent line style & annotations)
        sync_datawrapper_year_chart(
            dw=dw,
            chart_id=dw_id,
            data=df_dw,
            title=title,
            notes=notes_chart,
            year=year,
            series_color='#374e8e',
        )
    except Exception:
        raise
