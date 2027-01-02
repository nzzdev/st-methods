import requests
from requests.adapters import HTTPAdapter, Retry
import logging
import json
import os
from datetime import datetime, date, timedelta
from time import sleep
import pandas as pd
import math



# AGSI can legitimately report fill levels slightly above 100 percent.
# Values above this threshold are treated as data errors and ignored entirely.
MAX_PLAUSIBLE_FILL_PERCENT = 110.0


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


def update_chart(id, title="", subtitle="", notes="", data=pd.DataFrame(), options=""):  # Q helper function
    # read qConfig file
    json_file = open('./q.config.json')
    qConfig = json.load(json_file)
    # update chart properties
    for item in qConfig.get('items'):
        for environment in item.get('environments'):
            if environment.get('id') == id:
                if title != '':
                    item.get('item').update({'title': title})
                if subtitle != '':
                    item.get('item').update({'subtitle': subtitle})
                if notes != '':
                    item.get('item').update({'notes': notes})
                if data.size > 0:
                    # reset_index() and T (for transpose) are used to bring column names into the first row
                    transformed_data = data.astype(str).reset_index(
                        drop=False).T.reset_index().T.apply(list, axis=1).to_list()
                    if 'table' in item.get('item').get('data'):
                        item.get('item').get('data').update(
                            {'table': transformed_data})
                    else:
                        item.get('item').update({'data': transformed_data})
                print('Successfully updated item with id', id,
                      'on', environment.get('name'), 'environment')
                if options != '':
                    item.get('item').update({'options': options})

    # write qConfig file
    with open('./q.config.json', 'w', encoding='utf-8') as json_file:
        json.dump(qConfig, json_file, ensure_ascii=False,
                  indent=1, default=str)
    json_file.close()


if __name__ == '__main__':

    # set working directory, change if necessary
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    from helpers import *

    headers = {
        'sec-fetch-mode': 'cors',
        'accept-language': 'en-GB,en-US;q=0.9,en;q=0.8',
        'user-agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_12_6) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/77.0.3865.120 Safari/537.36',
        'referer': 'https://agsi.gie.eu/historical/DE',
        'authority': 'agsi.gie.eu',
        'sec-fetch-site': 'same-origin',
        'Cache-Control': 'no-cache',
        'Pragma': 'no-cache'
    }

    # create dates
    today = date.today()
    todaystr = today.strftime('%Y-%m-%d')


    # we fetch enough history for the trend chart; the main chart will later be filtered to the latest reported year
    api_from = '2022-05-01'

    # calculate number of pages needed (AGSI uses page=1 as first page; max size is 300)
    start = datetime.strptime(api_from, "%Y-%m-%d")
    end = datetime.strptime(todaystr, "%Y-%m-%d")
    pages = int(math.ceil((end - start + timedelta(days=1)) / timedelta(days=300)))
    pages = max(pages, 1)

    # retry if error
    logging.basicConfig(level=logging.INFO)
    s = requests.Session()
    retries = Retry(total=10, backoff_factor=1,
                    status_forcelist=[502, 503, 504])
    s.mount('https://', HTTPAdapter(max_retries=retries))

    records = []
    for n in range(1, pages + 1):
        params = dict(country='DE', page=n, size=300, to=todaystr)
        params['from'] = api_from
        response = s.get('https://agsi.gie.eu/api', headers=headers,
                         params=params, timeout=(10, 90))
        response.raise_for_status()
        batch = response.json()['data']
        if not isinstance(batch, list):
            raise ValueError(f'AGSI Seite {n} enthält keine Datenliste.')
        for level in batch:
            records.append((level['gasDayStart'], level['full'], level.get('trend')))
        if n < pages:
            sleep(1)

    dfall = pd.DataFrame(records, columns=['Datum', 'Stand', 'Trend'])
    dfall['Datum'] = pd.to_datetime(dfall['Datum'], errors='coerce').dt.normalize()
    dfall = dfall.loc[dfall['Datum'].between(api_from, todaystr)].copy()
    dfall = drop_implausible_storage_rows(dfall, 'Stand')
    dfall['Trend'] = pd.to_numeric(dfall['Trend'], errors='coerce')
    dfall = dfall.sort_values('Datum', kind='stable').drop_duplicates('Datum')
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

    # Vergleichskurve auf das Jahr des jüngsten Messwerts legen.
    dfold = pd.read_csv('./data/gas-storage-2017-2021.tsv', sep='\t')
    md = pd.to_datetime(dfold['Datum']).dt.strftime('%m-%d')
    dfold['Datum'] = pd.to_datetime(str(year) + '-' + md, errors='coerce')
    dfold = dfold.dropna(subset=['Datum']).drop_duplicates('Datum').set_index('Datum')
    days = pd.date_range(f'{year}-01-01', f'{year}-12-31', name='Datum')
    dfold = dfold.reindex(days).reset_index()

    # gas-dashboard.py verwendet das Jahr des gestrigen Kalendertags.
    dashboard_year = (today - timedelta(days=1)).year
    dashboard = annual.rename(columns={'Stand': f'{dashboard_year}²'})

    # get latest date for chart notes
    timecode = dfnew['Datum'].iloc[-1]
    timecodestr = timecode.strftime('%-d. %-m. %Y')
    notes_chart = '¹ Maximum/Minimum der Vorkrisen-Füllstände 2017-2021. ² Die Prozent-Angabe bezieht sich auf die gesicherte Kapazität, unter optimalen Bedingungen kann diese die Marke von 100 Prozent überschreiten.<br>Stand: ' + timecodestr
    notes_chart_trend = 'Stand: ' + timecodestr

    # merge dataframes
    df = dfold.merge(dfnew, on='Datum', how='left')
    df.rename(columns={'Min': ''}, inplace=True)
    df[f'{year}²'] = df[f'{year}²'].astype(object).fillna('')
    df.set_index('Datum', inplace=True)

    # df.index = df.index.strftime('%Y-%m-%d') # convert datetime to string

    # create dynamic chart title for trend chart
    current = dftrend['Trend'].iloc[-1] * 10
    if current <= -0.2:
        chart_title = 'Gasspeicher leeren sich'
    elif current >= 0.2:
        chart_title = 'Gasspeicher füllen sich'
    else:
        chart_title = 'Gasspeicher füllen sich kaum noch'

    # add row with current date for step-after chart
    dftrend.loc[timecode + timedelta(days=1), 'Trend'] = float('nan')

    # banker's rounding
    title_perc = dfnew[f'{year}²'].iloc[-1].round(
        1).astype(str).replace('.', ',')
    title = f'Gasspeicher zu {title_perc} Prozent gefüllt'

    # export as tsv
    os.makedirs('data', exist_ok=True)
    for frame, path, sep, index in [
        (df, './data/gas-storage-current.tsv', '\t', True),
        (dashboard, f'./data/{todaystr}-gasspeicher.csv', ',', False),
    ]:
        frame.to_csv(path + '.tmp', sep=sep, index=index, encoding='utf-8')
        os.replace(path + '.tmp', path)

    # run function
    update_chart(id='cc9eff02ba0867d71af4fbc25304797b',
                 data=df, title=title, notes=notes_chart)
    update_chart(id='0fc405116af43382d715e046012ac4df',
                 data=dftrend, title=chart_title, notes=notes_chart_trend)
