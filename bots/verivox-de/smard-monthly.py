import calendar
import logging
import os
import re
from datetime import datetime
from urllib.parse import urljoin
from zoneinfo import ZoneInfo

import numpy as np
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


BERLIN_TZ = ZoneInfo('Europe/Berlin')

DW_ID_GENERATION = 'rcnPY'
DW_ID_TRADE = 'UbT7x'
Q_ID_IMPORT_MIX = '9f8267c303898ae5bcb59486c5ae1068'

GENERATION_TSV = './data/smard_generation_monthly.tsv'
TRADE_TSV = './data/smard_trade_monthly.tsv'
IMPORT_MIX_TSV = './data/smard_imports_energy_mix_monthly.tsv'

SMARD_CHART_DATA_BASE = 'https://www.smard.de/app/chart_data'
SMARD_IMPORT_ARTICLE_URL = 'https://www.smard.de/page/home/topic-article/211972/214548'
SMARD_IMPORT_CSV_FALLBACK = 'https://www.smard.de/resource/blob/217306/-/data-csv-data.csv'
SMARD_IMPORT_MONTHLY_KEY = 's-ents_im-1-2'

# SMARD filter IDs for German realized power generation (DE, MWh)
GENERATION_FILTERS = {
    'Biomasse': 4066,
    'Kernenergie': 1224,
    'Braunkohle': 1223,
    'Steinkohle': 4069,
    'Erdgas': 4071,
    'Sonstige Konventionelle': 1227,
    'Wasserkraft': 1226,
    'Sonstige Erneuerbare': 1228,
    'Wind Offshore': 1225,
    'Wind Onshore': 4067,
    'Photovoltaik': 4068,
}
REQUIRED_GENERATION_KEYS = tuple(k for k in GENERATION_FILTERS if k != 'Kernenergie')
TRADE_SALDO_FILTER = 4629

IMPORT_MIX_RAW_COLUMNS = [
    'Steinkohle',
    'Sonst. Konventionelle',
    'Pumpspeicher',
    'Kernenergie',
    'Erdgas',
    'Braunkohle',
    'Wind Onshore',
    'Wind Offshore',
    'Wasserkraft',
    'Sonst. Erneuerbare',
    'Photovoltaik',
    'Biomasse',
]

GENERATION_OUTPUT_COLUMNS = [
    'Datum',
    'Biomasse',
    'Kernkraft',
    'Fossile',
    'Sonstige',
    'Wind',
    'Sonne',
]

IMPORT_MIX_Q_COLUMNS = [
    'Kernkraft',
    'Fossile',
    'Wasserkraft und Sonstige¹',
    'Wind',
    'Sonne',
]

MONTH_NAMES_DE = {
    1: 'Januar',
    2: 'Februar',
    3: 'März',
    4: 'April',
    5: 'Mai',
    6: 'Juni',
    7: 'Juli',
    8: 'August',
    9: 'September',
    10: 'Oktober',
    11: 'November',
    12: 'Dezember',
}

GENERATION_REFRESH_MONTHS = 6
TRADE_REFRESH_MONTHS = 12
TRADE_BALANCE_THRESHOLD_GWH = 500.0
MIN_PLAUSIBLE_BIOMASS_MWH = 1_000_000.0
MIN_PLAUSIBLE_TOTAL_GEN_MWH = 15_000_000.0


def build_session() -> requests.Session:
    session = requests.Session()
    retries = Retry(
        total=4,
        connect=4,
        read=4,
        backoff_factor=1,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=['GET'],
    )
    adapter = HTTPAdapter(max_retries=retries)
    session.mount('https://', adapter)
    session.mount('http://', adapter)
    session.headers.update({
        'User-Agent': 'Mozilla/5.0 (compatible; NZZ-Verivox-Bot/1.0)',
        'Accept': 'application/json, text/csv, text/html, */*;q=0.8',
        'Cache-Control': 'no-cache',
        'Pragma': 'no-cache',
    })
    return session


def max_eligible_month(now: datetime) -> pd.Period:
    """Return latest completed month allowed to be published at `now` (Europe/Berlin).

    A newly finished month becomes eligible on the 1st of the following month at 09:00 Berlin time.
    """
    if now.tzinfo is None:
        now_berlin = now.replace(tzinfo=BERLIN_TZ)
    else:
        now_berlin = now.astimezone(BERLIN_TZ)

    current_month = pd.Period(year=now_berlin.year, month=now_berlin.month, freq='M')
    if now_berlin.day == 1 and now_berlin.hour < 9:
        return current_month - 2
    return current_month - 1


def _days_in_period(period: pd.Period) -> int:
    return calendar.monthrange(period.year, period.month)[1]


def fetch_smard_series(
    session: requests.Session,
    filter_id: int,
    resolution: str,
    last_n_chunks: int = 2,
    region: str = 'DE',
) -> dict[str, float]:
    """Fetch SMARD chart_data JSON series for the latest `last_n_chunks` index chunks."""
    idx_url = f'{SMARD_CHART_DATA_BASE}/{filter_id}/{region}/index_{resolution}.json'
    resp = session.get(idx_url, timeout=20)
    resp.raise_for_status()
    timestamps = resp.json().get('timestamps', [])
    if not timestamps:
        return {}

    date_fmt = '%Y-%m' if resolution == 'month' else '%Y-%m-%d'
    values: dict[str, float] = {}
    for ts in timestamps[-last_n_chunks:]:
        data_url = f'{SMARD_CHART_DATA_BASE}/{filter_id}/{region}/{filter_id}_{region}_{resolution}_{ts}.json'
        r_data = session.get(data_url, timeout=20)
        r_data.raise_for_status()
        for t_ms, val in r_data.json().get('series', []):
            if val is not None and np.isfinite(val):
                key = datetime.fromtimestamp(t_ms / 1000.0, tz=BERLIN_TZ).strftime(date_fmt)
                values[key] = float(val)
    return values


def count_complete_days(daily_values: dict[str, float], period: pd.Period) -> int:
    prefix = f'{period.year:04d}-{period.month:02d}-'
    return sum(1 for k in daily_values if k.startswith(prefix))


def is_month_complete_in_daily(daily_values: dict[str, float], period: pd.Period) -> bool:
    return count_complete_days(daily_values, period) >= _days_in_period(period)


def fetch_generation_monthly(session: requests.Session) -> tuple[dict[str, dict[str, float]], dict[str, dict[str, float]]]:
    """Fetch recent monthly and daily SMARD generation series across all sources."""
    monthly: dict[str, dict[str, float]] = {}
    daily: dict[str, dict[str, float]] = {}
    for name, fid in GENERATION_FILTERS.items():
        monthly[name] = fetch_smard_series(session, fid, resolution='month', last_n_chunks=2)
        if name in REQUIRED_GENERATION_KEYS:
            daily[name] = fetch_smard_series(session, fid, resolution='day', last_n_chunks=3)
    return monthly, daily


def build_generation_updates(
    monthly_by_source: dict[str, dict[str, float]],
    daily_by_source: dict[str, dict[str, float]],
    eligible_month: pd.Period,
    existing_latest: pd.Period | None = None,
) -> pd.DataFrame:
    """Compute validated monthly TWh generation rows (rcnPY schema) up to eligible_month."""
    candidate_keys = set()
    for name in REQUIRED_GENERATION_KEYS:
        candidate_keys.update(monthly_by_source.get(name, {}).keys())

    rows = []
    for key in sorted(candidate_keys):
        period = pd.Period(key, freq='M')
        if period > eligible_month:
            continue

        # Ensure every required non-nuclear source has a valid monthly value.
        vals = {}
        missing = False
        for name in REQUIRED_GENERATION_KEYS:
            v = monthly_by_source.get(name, {}).get(key)
            if v is None or not np.isfinite(v) or v < 0:
                missing = True
                break
            vals[name] = float(v)
        if missing:
            continue

        # For any new month (or the latest eligible month), verify every calendar day is present.
        needs_daily_check = (
            period == eligible_month
            or (existing_latest is not None and period > existing_latest)
        )
        if needs_daily_check:
            if any(
                not is_month_complete_in_daily(daily_by_source.get(name, {}), period)
                for name in REQUIRED_GENERATION_KEYS
            ):
                logging.info('Generation month %s is still incomplete in SMARD daily data; waiting.', key)
                continue

        nuclear = float(monthly_by_source.get('Kernenergie', {}).get(key, 0.0) or 0.0)
        if nuclear < 0 or not np.isfinite(nuclear):
            nuclear = 0.0

        biomass = vals['Biomasse']
        fossile = (
            vals['Braunkohle']
            + vals['Steinkohle']
            + vals['Erdgas']
            + vals['Sonstige Konventionelle']
        )
        sonstige = vals['Wasserkraft'] + vals['Sonstige Erneuerbare']
        wind = vals['Wind Offshore'] + vals['Wind Onshore']
        sonne = vals['Photovoltaik']
        total_mwh = biomass + nuclear + fossile + sonstige + wind + sonne

        if biomass < MIN_PLAUSIBLE_BIOMASS_MWH or total_mwh < MIN_PLAUSIBLE_TOTAL_GEN_MWH:
            logging.warning('Generation month %s failed plausibility check (total=%.0f MWh).', key, total_mwh)
            continue

        rows.append({
            'Datum': f'{period.month:02d}-{period.year:04d}',
            'Biomasse': round(biomass / 1e6, 8),
            'Kernkraft': round(nuclear / 1e6, 8) if nuclear else 0.0,
            'Fossile': round(fossile / 1e6, 8),
            'Sonstige': round(sonstige / 1e6, 8),
            'Wind': round(wind / 1e6, 8),
            'Sonne': round(sonne / 1e6, 8),
        })

    return pd.DataFrame(rows, columns=GENERATION_OUTPUT_COLUMNS)


def _parse_mm_yyyy_period(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, format='%m-%Y').dt.to_period('M')


def merge_generation_history(
    df_hist: pd.DataFrame,
    df_updates: pd.DataFrame,
    eligible_month: pd.Period,
    refresh_months: int = GENERATION_REFRESH_MONTHS,
) -> pd.DataFrame:
    """Merge validated monthly generation updates into historical TSV without altering old years."""
    base = df_hist[GENERATION_OUTPUT_COLUMNS].copy()
    base['_period'] = _parse_mm_yyyy_period(base['Datum'])
    base = base.loc[base['_period'] <= eligible_month].copy()

    if not df_updates.empty:
        upd = df_updates[GENERATION_OUTPUT_COLUMNS].copy()
        upd['_period'] = _parse_mm_yyyy_period(upd['Datum'])
        cutoff = eligible_month - (refresh_months - 1)
        existing_max = base['_period'].max() if not base.empty else None
        upd = upd.loc[
            (upd['_period'] <= eligible_month)
            & ((upd['_period'] >= cutoff) | (existing_max is None) | (upd['_period'] > existing_max))
        ]
        if not upd.empty:
            base = pd.concat([base, upd], ignore_index=True)

    base = base.sort_values('_period').drop_duplicates('_period', keep='last')
    return base[GENERATION_OUTPUT_COLUMNS].reset_index(drop=True)


def build_generation_title_and_notes(df_gen: pd.DataFrame, now: datetime) -> tuple[str, str]:
    """Build dynamic title and notes for Datawrapper rcnPY."""
    if df_gen.empty:
        raise RuntimeError('Monthly generation DataFrame is empty.')

    last = df_gen.iloc[-1]
    latest_period = pd.Period(pd.to_datetime(last['Datum'], format='%m-%Y'), freq='M')
    total = float(
        last['Biomasse'] + last['Kernkraft'] + last['Fossile']
        + last['Sonstige'] + last['Wind'] + last['Sonne']
    )
    perc_fossile = int(round(100.0 * float(last['Fossile']) / total))
    verb = 'stammten' if perc_fossile != 1 else 'stammte'

    now_berlin = now.replace(tzinfo=BERLIN_TZ) if now.tzinfo is None else now.astimezone(BERLIN_TZ)
    prev_calendar_month = pd.Period(year=now_berlin.year, month=now_berlin.month, freq='M') - 1

    if latest_period == prev_calendar_month:
        title = f'{perc_fossile} Prozent des Stroms {verb} im vergangenen Monat aus fossilen Quellen'
    else:
        month_de = MONTH_NAMES_DE[latest_period.month]
        title = f'{perc_fossile} Prozent des Stroms {verb} im {month_de} aus fossilen Quellen'

    stand_dt = (latest_period + 1).to_timestamp()
    stand_str = f'{stand_dt.day}.\u2009{stand_dt.month}.\u2009{stand_dt.year}'
    notes = (
        'Auf der Y-Achse: Stromerzeugung in absoluten Zahlen (TWh) gemäss EU-Transparenzverordnung; '
        'diese entsprachen im Jahr 2020 93 Prozent des insgesamt erzeugten Stroms. '
        f'Ohne Pumpspeicher. Nachmeldungen möglich.<br>Stand: {stand_str}'
    )
    return title, notes


def fetch_trade_monthly(session: requests.Session) -> tuple[dict[str, float], dict[str, float]]:
    monthly = fetch_smard_series(session, TRADE_SALDO_FILTER, resolution='month', last_n_chunks=2)
    daily = fetch_smard_series(session, TRADE_SALDO_FILTER, resolution='day', last_n_chunks=3)
    return monthly, daily


def build_trade_updates(
    monthly_mwh: dict[str, float],
    daily_mwh: dict[str, float],
    eligible_month: pd.Period,
    existing_latest: pd.Period | None = None,
) -> pd.DataFrame:
    """Compute validated monthly GWh trade-balance rows (UbT7x schema) up to eligible_month."""
    rows = []
    for key in sorted(monthly_mwh):
        period = pd.Period(key, freq='M')
        if period > eligible_month:
            continue
        val = monthly_mwh[key]
        if val is None or not np.isfinite(val):
            continue

        needs_daily_check = (
            period == eligible_month
            or (existing_latest is not None and period > existing_latest)
        )
        if needs_daily_check and not is_month_complete_in_daily(daily_mwh, period):
            logging.info('Trade month %s is still incomplete in SMARD daily data; waiting.', key)
            continue

        rows.append({'ID': key, 'Wert': round(float(val) / 1000.0, 1)})
    return pd.DataFrame(rows, columns=['ID', 'Wert'])


def merge_trade_history(
    df_hist: pd.DataFrame,
    df_updates: pd.DataFrame,
    eligible_month: pd.Period,
    refresh_months: int = TRADE_REFRESH_MONTHS,
) -> pd.DataFrame:
    """Merge validated monthly trade updates while keeping 2015-2020 historical base intact."""
    base = df_hist[['ID', 'Wert']].copy()
    base['_period'] = pd.PeriodIndex(base['ID'], freq='M')
    base = base.loc[base['_period'] <= eligible_month].copy()

    if not df_updates.empty:
        upd = df_updates[['ID', 'Wert']].copy()
        upd['_period'] = pd.PeriodIndex(upd['ID'], freq='M')
        cutoff = max(pd.Period('2021-01', freq='M'), eligible_month - (refresh_months - 1))
        existing_max = base['_period'].max() if not base.empty else None
        upd = upd.loc[
            (upd['_period'] <= eligible_month)
            & ((upd['_period'] >= cutoff) | (existing_max is None) | (upd['_period'] > existing_max))
        ]
        if not upd.empty:
            base = pd.concat([base, upd], ignore_index=True)

    base = base.sort_values('_period').drop_duplicates('_period', keep='last')
    base['Wert'] = pd.to_numeric(base['Wert'], errors='coerce').round(1)
    return base[['ID', 'Wert']].reset_index(drop=True)


def build_trade_title_and_notes(df_trade: pd.DataFrame) -> tuple[str, str]:
    """Build dynamic title (based on 12-month net export/import regime) and notes for UbT7x."""
    if df_trade.empty:
        raise RuntimeError('Monthly trade DataFrame is empty.')

    ordered = df_trade.copy()
    ordered['_period'] = pd.PeriodIndex(ordered['ID'], freq='M')
    ordered = ordered.sort_values('_period')
    values = pd.to_numeric(ordered['Wert'], errors='coerce').dropna()
    latest_period = ordered['_period'].iloc[-1]

    t12 = float(values.iloc[-12:].sum()) if len(values) >= 12 else float(values.sum())
    prev_t12 = float(values.iloc[-24:-12].sum()) if len(values) >= 24 else None

    if abs(t12) < TRADE_BALANCE_THRESHOLD_GWH:
        title = 'Stromimporte und -exporte halten sich die Waage'
    elif t12 > 0:
        if prev_t12 is not None and prev_t12 < 0:
            title = 'Deutschland ist wieder Netto-Exporteur'
        else:
            title = 'Deutschland exportiert mehr Strom, als es importiert'
    else:
        if prev_t12 is not None and prev_t12 > 0:
            title = 'Deutschland ist erneut Netto-Importeur'
        else:
            title = 'Deutschland bleibt Netto-Importeur beim Strom'

    stand_dt = (latest_period + 1).to_timestamp()
    stand_str = f'{stand_dt.day}.\u2009{stand_dt.month}.\u2009{stand_dt.year}'
    notes = (
        'Negative Werte in Rot bedeuten Importe, positive Werte in Blau Exporte. '
        f'Nachmeldungen möglich.<br><br>Stand: {stand_str}'
    )
    return title, notes


def resolve_import_mix_csv_url(session: requests.Session) -> str:
    """Resolve current static BNetzA data-csv-data.csv URL from SMARD article -> mod_urls.js."""
    try:
        r_html = session.get(SMARD_IMPORT_ARTICLE_URL, timeout=20)
        r_html.raise_for_status()
        m_js = re.search(r'src=["\']([^"\']*mod_urls[^"\']+\.js)["\']', r_html.text)
        if m_js:
            js_url = urljoin('https://www.smard.de/', m_js.group(1))
            r_js = session.get(js_url, timeout=20)
            r_js.raise_for_status()
            m_csv = re.search(r'data\s*:\s*["\']([^"\']+data-csv-data\.csv)["\']', r_js.text)
            if m_csv:
                return urljoin('https://www.smard.de/', m_csv.group(1))
    except Exception as exc:
        logging.warning('Could not dynamically resolve SMARD import-mix CSV URL: %s', exc)
    return SMARD_IMPORT_CSV_FALLBACK


def parse_import_mix_csv(csv_text: str, eligible_month: pd.Period) -> pd.DataFrame:
    """Extract validated monthly `s-ents_im-1-2` rows (GWh) from SMARD data-csv-data.csv."""
    rows = []
    expected_fields = 2 + len(IMPORT_MIX_RAW_COLUMNS)
    for line in csv_text.splitlines():
        if not line.startswith(SMARD_IMPORT_MONTHLY_KEY + ';'):
            continue
        parts = [p.strip() for p in line.split(';')]
        if len(parts) < expected_fields:
            continue
        date_match = re.match(r'^(\d{4})-(\d{2})', parts[1])
        if not date_match:
            continue
        ym = f'{date_match.group(1)}-{date_match.group(2)}'
        period = pd.Period(ym, freq='M')
        if period > eligible_month:
            continue

        nums = []
        valid = True
        for raw_val in parts[2:expected_fields]:
            try:
                num = float(raw_val.replace(',', '.'))
            except ValueError:
                valid = False
                break
            if not np.isfinite(num) or num < 0:
                valid = False
                break
            nums.append(round(num, 2))
        if not valid or sum(nums) <= 0:
            continue

        row = {'Datum': ym}
        for col, num in zip(IMPORT_MIX_RAW_COLUMNS, nums):
            row[col] = num
        rows.append(row)

    df = pd.DataFrame(rows, columns=['Datum', *IMPORT_MIX_RAW_COLUMNS])
    if not df.empty:
        df = df.sort_values('Datum').drop_duplicates('Datum', keep='last').reset_index(drop=True)
    return df


def merge_import_mix_history(
    df_hist: pd.DataFrame,
    df_updates: pd.DataFrame,
    eligible_month: pd.Period,
) -> pd.DataFrame:
    """Merge rolling 18-month BNetzA import-mix rows onto persistent 2015+ historical TSV."""
    cols = ['Datum', *IMPORT_MIX_RAW_COLUMNS]
    base = df_hist[cols].copy()
    base['_period'] = pd.PeriodIndex(base['Datum'], freq='M')
    base = base.loc[base['_period'] <= eligible_month].copy()

    if not df_updates.empty:
        upd = df_updates[cols].copy()
        upd['_period'] = pd.PeriodIndex(upd['Datum'], freq='M')
        upd = upd.loc[upd['_period'] <= eligible_month]
        if not upd.empty:
            base = pd.concat([base, upd], ignore_index=True)

    base = base.sort_values('_period').drop_duplicates('_period', keep='last')
    for col in IMPORT_MIX_RAW_COLUMNS:
        base[col] = pd.to_numeric(base[col], errors='coerce').round(2)
    return base[cols].reset_index(drop=True)


def build_import_mix_q_outputs(df_raw: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    """Aggregate raw GWh import-mix rows into Q chart 9f8267c303898ae5bcb59486c5ae1068 TWh schema."""
    if df_raw.empty:
        raise RuntimeError('Monthly import-mix DataFrame is empty.')

    ordered = df_raw.copy()
    ordered['_period'] = pd.PeriodIndex(ordered['Datum'], freq='M')
    ordered = ordered.sort_values('_period')
    latest_period = ordered['_period'].iloc[-1]

    q_df = pd.DataFrame(index=pd.Index(ordered['Datum'], name='Datum'))
    q_df['Kernkraft'] = (ordered['Kernenergie'] / 1000.0).to_numpy()
    q_df['Fossile'] = (
        (
            ordered['Steinkohle']
            + ordered['Sonst. Konventionelle']
            + ordered['Braunkohle']
            + ordered['Erdgas']
        ) / 1000.0
    ).to_numpy()
    q_df['Wasserkraft und Sonstige¹'] = (
        (
            ordered['Pumpspeicher']
            + ordered['Wasserkraft']
            + ordered['Sonst. Erneuerbare']
            + ordered['Biomasse']
        ) / 1000.0
    ).to_numpy()
    q_df['Wind'] = ((ordered['Wind Onshore'] + ordered['Wind Offshore']) / 1000.0).to_numpy()
    q_df['Sonne'] = (ordered['Photovoltaik'] / 1000.0).to_numpy()

    for col in IMPORT_MIX_Q_COLUMNS:
        q_df[col] = q_df[col].map(lambda v: f'{float(v):.2f}')

    # Q renders this chart as step-after: append the next month with empty cells
    # so the latest data month is drawn with its full horizontal step width.
    next_month_str = str(latest_period + 1)
    q_df.loc[next_month_str, IMPORT_MIX_Q_COLUMNS] = ''

    month_de = MONTH_NAMES_DE[latest_period.month]
    notes = f'¹ Darunter Biomasse und Geothermie.<br>\nStand: {month_de} {latest_period.year}'
    return q_df[IMPORT_MIX_Q_COLUMNS], notes


def write_tsv_atomic(df: pd.DataFrame, path: str) -> None:
    tmp_path = f'{path}.tmp'
    df.to_csv(tmp_path, sep='\t', index=False, encoding='utf-8')
    os.replace(tmp_path, path)


if __name__ == '__main__':
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    logging.basicConfig(level=logging.INFO)

    from datawrapper import Datawrapper
    from helpers import update_chart

    dw_key = os.environ['DATAWRAPPER_API']
    dw = Datawrapper(access_token=dw_key)
    session = build_session()

    now = datetime.now(BERLIN_TZ)
    eligible = max_eligible_month(now)
    logging.info('SMARD monthly run (%s Berlin), max eligible month: %s', now.strftime('%Y-%m-%d %H:%M'), eligible)

    # a) Monthly power generation (Datawrapper rcnPY)
    df_gen_hist = pd.read_csv(GENERATION_TSV, sep='\t')
    gen_existing_latest = _parse_mm_yyyy_period(df_gen_hist['Datum']).max() if not df_gen_hist.empty else None
    try:
        gen_monthly, gen_daily = fetch_generation_monthly(session)
        df_gen_upd = build_generation_updates(
            gen_monthly, gen_daily, eligible_month=eligible, existing_latest=gen_existing_latest
        )
    except Exception as exc:
        logging.warning('SMARD monthly generation fetch failed; using stored history: %s', exc)
        df_gen_upd = pd.DataFrame(columns=GENERATION_OUTPUT_COLUMNS)

    df_gen = merge_generation_history(df_gen_hist, df_gen_upd, eligible_month=eligible)
    if not df_gen_upd.empty:
        write_tsv_atomic(df_gen, GENERATION_TSV)

    title_gen, notes_gen = build_generation_title_and_notes(df_gen, now=now)
    logging.info('rcnPY latest=%s | title=%s', df_gen['Datum'].iloc[-1], title_gen)
    dw.add_data(chart_id=DW_ID_GENERATION, data=df_gen)
    dw.update_chart(
        chart_id=DW_ID_GENERATION,
        title=title_gen,
        metadata={'annotate': {'notes': notes_gen}},
    )
    dw.publish_chart(chart_id=DW_ID_GENERATION, display=False)

    # b) Monthly cross-border trade balance (Datawrapper UbT7x)
    df_trade_hist = pd.read_csv(TRADE_TSV, sep='\t')
    trade_existing_latest = pd.PeriodIndex(df_trade_hist['ID'], freq='M').max() if not df_trade_hist.empty else None
    try:
        trade_monthly, trade_daily = fetch_trade_monthly(session)
        df_trade_upd = build_trade_updates(
            trade_monthly, trade_daily, eligible_month=eligible, existing_latest=trade_existing_latest
        )
    except Exception as exc:
        logging.warning('SMARD monthly trade fetch failed; using stored history: %s', exc)
        df_trade_upd = pd.DataFrame(columns=['ID', 'Wert'])

    df_trade = merge_trade_history(df_trade_hist, df_trade_upd, eligible_month=eligible)
    if not df_trade_upd.empty:
        write_tsv_atomic(df_trade, TRADE_TSV)

    title_trade, notes_trade = build_trade_title_and_notes(df_trade)
    logging.info('UbT7x latest=%s | title=%s', df_trade['ID'].iloc[-1], title_trade)
    dw.add_data(chart_id=DW_ID_TRADE, data=df_trade)
    dw.update_chart(
        chart_id=DW_ID_TRADE,
        title=title_trade,
        metadata={'annotate': {'notes': notes_trade}},
    )
    dw.publish_chart(chart_id=DW_ID_TRADE, display=False)

    # c) Monthly power imports by energy source (Q chart 9f8267c303898ae5bcb59486c5ae1068)
    df_imp_hist = pd.read_csv(IMPORT_MIX_TSV, sep='\t')
    try:
        csv_url = resolve_import_mix_csv_url(session)
        r_csv = session.get(csv_url, timeout=30)
        r_csv.raise_for_status()
        df_imp_upd = parse_import_mix_csv(r_csv.text, eligible_month=eligible)
    except Exception as exc:
        logging.warning('SMARD import-mix CSV fetch failed; using stored history: %s', exc)
        df_imp_upd = pd.DataFrame(columns=['Datum', *IMPORT_MIX_RAW_COLUMNS])

    df_imp = merge_import_mix_history(df_imp_hist, df_imp_upd, eligible_month=eligible)
    if not df_imp_upd.empty:
        write_tsv_atomic(df_imp, IMPORT_MIX_TSV)

    df_imp_q, notes_imp_q = build_import_mix_q_outputs(df_imp)
    logging.info('Q %s latest=%s | %s', Q_ID_IMPORT_MIX, df_imp['Datum'].iloc[-1], notes_imp_q.replace('\n', ' '))
    update_chart(
        id=Q_ID_IMPORT_MIX,
        notes=notes_imp_q,
        data=df_imp_q,
    )
