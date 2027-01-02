import logging
import math
import os
from datetime import date, datetime, timedelta
from time import sleep

import pandas as pd
import requests
from requests.adapters import HTTPAdapter, Retry


# AGSI can legitimately report fill levels slightly above 100 percent.
# Values above this threshold are treated as data errors and ignored entirely.
MAX_PLAUSIBLE_FILL_PERCENT = 110.0
API_URL = 'https://agsi.gie.eu/api'
API_FROM = '2022-05-01'
PAGE_SIZE = 300


def drop_implausible_storage_rows(df, fill_column):
    """Drop AGSI rows with implausible storage fill levels.

    A small overshoot above 100 percent is possible because the published
    percentage refers to secured capacity. The 110 percent ceiling leaves
    room for that while filtering obvious API/data errors such as 40613.86%.
    The entire row is removed so a corrupt trend value from the same gas day
    cannot leak into the trend chart either.
    """
    fill_values = pd.to_numeric(df[fill_column], errors='coerce')
    valid = fill_values.between(0, MAX_PLAUSIBLE_FILL_PERCENT, inclusive='both')

    if (~valid).any():
        for _, row in df.loc[~valid, ['Datum', fill_column]].iterrows():
            logging.warning(
                'Ignoring implausible AGSI storage value for %s: %s%%',
                row['Datum'].strftime('%Y-%m-%d'),
                row[fill_column],
            )

    filtered = df.loc[valid].copy()
    filtered[fill_column] = fill_values.loc[valid]
    return filtered


def fetch_agsi_records(session, headers, api_from: str, to_date: str, sleep_seconds: float = 1.0):
    """Fetch all AGSI gas-storage pages for DE, honoring last_page from the API."""
    start = datetime.strptime(api_from, '%Y-%m-%d')
    end = datetime.strptime(to_date, '%Y-%m-%d')
    expected_pages = max(1, int(math.ceil((end - start + timedelta(days=1)) / timedelta(days=PAGE_SIZE))))

    records = []
    page = 1
    total_pages = expected_pages
    while page <= total_pages:
        params = {
            'country': 'DE',
            'from': api_from,
            'to': to_date,
            'page': page,
            'size': PAGE_SIZE,
        }
        response = session.get(API_URL, headers=headers, params=params, timeout=(10, 30))
        response.raise_for_status()
        payload = response.json()
        batch = payload.get('data')
        if not isinstance(batch, list):
            raise ValueError(f'AGSI Seite {page} enthält keine Datenliste.')

        if page == 1 and payload.get('last_page'):
            api_last_page = int(payload['last_page'])
            if api_last_page > 0:
                total_pages = api_last_page

        for level in batch:
            records.append((level['gasDayStart'], level['full'], level.get('trend')))

        if page < total_pages and sleep_seconds > 0:
            sleep(sleep_seconds)
        page += 1

    return records


def build_reference_calendar(dfold_raw: pd.DataFrame, year: int) -> pd.DataFrame:
    """Project 2017-2021 reference storage curves onto all calendar days of year (incl. leap years)."""
    dfold = dfold_raw.copy()
    md = pd.to_datetime(dfold['Datum']).dt.strftime('%m-%d')
    dfold['Datum'] = pd.to_datetime(f'{int(year)}-' + md, errors='coerce')
    dfold = dfold.dropna(subset=['Datum']).drop_duplicates('Datum').set_index('Datum')
    for col in dfold.columns:
        dfold[col] = pd.to_numeric(dfold[col], errors='coerce')

    days = pd.date_range(f'{int(year)}-01-01', f'{int(year)}-12-31', name='Datum')
    dfold = dfold.reindex(days)
    # Fill leap day (02-29) smoothly by time interpolation so Q never receives "nan".
    dfold = dfold.interpolate(method='time', limit_direction='both').round(2)
    return dfold.reset_index()


def prepare_storage_outputs(records, dfold_raw: pd.DataFrame, today: date, api_from: str = API_FROM):
    """Validate AGSI records and build chart DataFrames, dashboard DataFrame, titles, and notes."""
    todaystr = today.strftime('%Y-%m-%d')
    dfall = pd.DataFrame(records, columns=['Datum', 'Stand', 'Trend'])
    dfall['Datum'] = pd.to_datetime(dfall['Datum'], errors='coerce').dt.normalize()
    dfall = dfall.loc[dfall['Datum'].between(api_from, todaystr)].copy()
    dfall = drop_implausible_storage_rows(dfall, 'Stand')
    dfall['Trend'] = pd.to_numeric(dfall['Trend'], errors='coerce')
    dfall = dfall.sort_values('Datum', kind='stable').drop_duplicates('Datum', keep='last')
    if dfall.empty:
        raise RuntimeError('AGSI liefert keine gültigen Füllstände. Keine Ausgabe geändert.')

    latest = dfall['Datum'].iloc[-1]
    year = latest.year
    logging.info('Letzter gültiger AGSI-Gastag %s, Grafikjahr %s', latest.date(), year)
    if year != today.year:
        logging.warning('Noch keine gültigen Werte für %s. Zeige %s.', today.year, year)
    if (today - latest.date()).days > 3:
        logging.warning('AGSI-Daten sind älter als drei Tage.')
    if pd.isna(dfall['Trend'].iloc[-1]):
        raise RuntimeError(f'AGSI-Trend fehlt für {latest.date()}. Keine Ausgabe geändert.')

    annual = dfall.loc[dfall['Datum'].dt.year == year].copy()
    dfnew = annual[['Datum', 'Stand']].rename(columns={'Stand': f'{year}²'})
    dftrend = dfall[['Datum', 'Trend']].set_index('Datum')

    dfold = build_reference_calendar(dfold_raw, year)

    # gas-dashboard.py verwendet das Jahr des gestrigen Kalendertags.
    dashboard_year = (today - timedelta(days=1)).year
    dashboard = annual.rename(columns={'Stand': f'{dashboard_year}²'})

    timecode = dfnew['Datum'].iloc[-1]
    timecodestr = timecode.strftime('%-d.\u2009%-m.\u2009%Y')
    notes_chart = (
        '¹ Maximum/Minimum der Vorkrisen-Füllstände 2017-2021. '
        '² Die Prozent-Angabe bezieht sich auf die gesicherte Kapazität, '
        'unter optimalen Bedingungen kann diese die Marke von 100 Prozent überschreiten.'
        '<br>Stand: ' + timecodestr
    )
    notes_chart_trend = 'Stand: ' + timecodestr

    df = dfold.merge(dfnew, on='Datum', how='left')
    df.rename(columns={'Min': ''}, inplace=True)
    col_year = f'{year}²'
    df[col_year] = df[col_year].astype(object).where(df[col_year].notna(), '')
    df.set_index('Datum', inplace=True)

    current = float(dftrend['Trend'].iloc[-1]) * 10
    if current <= -0.2:
        chart_title = 'Gasspeicher leeren sich'
    elif current >= 0.2:
        chart_title = 'Gasspeicher füllen sich'
    else:
        chart_title = 'Gasspeicher füllen sich kaum noch'

    # add row with next date for step-after chart
    dftrend.loc[timecode + timedelta(days=1), 'Trend'] = float('nan')

    title_perc = f"{round(float(dfnew[f'{year}²'].iloc[-1]), 1):.1f}".replace('.', ',')
    title = f'Gasspeicher zu {title_perc} Prozent gefüllt'

    return {
        'year': year,
        'df': df,
        'dftrend': dftrend,
        'dashboard': dashboard,
        'title': title,
        'chart_title': chart_title,
        'notes_chart': notes_chart,
        'notes_chart_trend': notes_chart_trend,
    }


if __name__ == '__main__':
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    from helpers import update_chart

    headers = {
        'sec-fetch-mode': 'cors',
        'accept-language': 'en-GB,en-US;q=0.9,en;q=0.8',
        'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_12_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/77.0.3865.120 Safari/537.36',
        'referer': 'https://agsi.gie.eu/historical/DE',
        'authority': 'agsi.gie.eu',
        'sec-fetch-site': 'same-origin',
        'Cache-Control': 'no-cache',
        'Pragma': 'no-cache',
    }

    today = date.today()
    todaystr = today.strftime('%Y-%m-%d')

    logging.basicConfig(level=logging.INFO)
    session = requests.Session()
    retries = Retry(
        total=4,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=['GET'],
    )
    session.mount('https://', HTTPAdapter(max_retries=retries))

    records = fetch_agsi_records(session, headers=headers, api_from=API_FROM, to_date=todaystr)
    dfold_raw = pd.read_csv('./data/gas-storage-2017-2021.tsv', sep='\t')
    result = prepare_storage_outputs(records, dfold_raw=dfold_raw, today=today, api_from=API_FROM)

    os.makedirs('data', exist_ok=True)
    for frame, path, sep, index in [
        (result['df'], './data/gas-storage-current.tsv', '\t', True),
        (result['dashboard'], f'./data/{todaystr}-gasspeicher.csv', ',', False),
    ]:
        frame.to_csv(path + '.tmp', sep=sep, index=index, encoding='utf-8')
        os.replace(path + '.tmp', path)

    update_chart(
        id='cc9eff02ba0867d71af4fbc25304797b',
        data=result['df'],
        title=result['title'],
        notes=result['notes_chart'],
    )
    update_chart(
        id='0fc405116af43382d715e046012ac4df',
        data=result['dftrend'],
        title=result['chart_title'],
        notes=result['notes_chart_trend'],
    )
