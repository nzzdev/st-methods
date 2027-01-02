import json
import pandas as pd
import os
import numpy as np
from dateutil.easter import easter


# This file is written only after successful data checks. It contains
# previously observed rolling TTF prices (EUR/MWh), not one ICE contract.
TTF_CACHE = './data/ttf-gas-stock-dash_full.csv'


def normalize_yahoo_download(raw, label):
    """Return a clean daily rolling TTF price series in EUR/MWh."""
    if raw is None or raw.empty:
        print(f"Yahoo {label}: empty response")
        return pd.DataFrame(columns=['Kosten'], index=pd.DatetimeIndex([], name='Datum'))

    if isinstance(raw.columns, pd.MultiIndex):
        if ('Close', 'TTF=F') in raw.columns:
            close = raw[('Close', 'TTF=F')]
        else:
            close = raw['Close']
            if isinstance(close, pd.DataFrame):
                close = close.iloc[:, 0]
    else:
        close = raw['Close']

    dates = pd.to_datetime(close.index, errors='coerce')
    if dates.tz is not None:
        dates = dates.tz_localize(None)

    result = pd.DataFrame(
        {'Kosten': pd.to_numeric(close.to_numpy(), errors='coerce')},
        index=dates.normalize()
    )
    result.index.name = 'Datum'
    result = result.loc[result.index >= pd.Timestamp('2020-12-31')]
    result = result.dropna().sort_index()
    result = result[~result.index.duplicated(keep='last')]
    result = result[result['Kosten'] > 0]
    result['Kosten'] = result['Kosten'].round(2)
    print(f"Yahoo {label}: {len(result)} valid daily prices")
    return result


def load_rolling_ttf_cache(path):
    """Read last good dashboard history; never infer history from one ICE contract."""
    if not os.path.exists(path):
        print(f"TTF cache not found: {path}")
        return pd.DataFrame(columns=['Kosten'], index=pd.DatetimeIndex([], name='Datum'))

    try:
        cached = pd.read_csv(path)
        date_col = 'Datum' if 'Datum' in cached.columns else cached.columns[0]
        price_col = ('Gas-Börsenpreis' if 'Gas-Börsenpreis' in cached.columns
                     else ('Kosten' if 'Kosten' in cached.columns else None))
        if price_col is None:
            raise ValueError(f'Expected price column missing: {list(cached.columns)}')

        dates = pd.to_datetime(cached[date_col], errors='coerce')
        values = pd.to_numeric(cached[price_col], errors='coerce')
        result = pd.DataFrame({'Kosten': values.to_numpy()}, index=pd.DatetimeIndex(dates))
        result.index.name = 'Datum'
        result = result.dropna().sort_index()
        result = result[~result.index.duplicated(keep='last')]
        result = result[(result.index >= pd.Timestamp('2025-01-01')) & (result['Kosten'] > 0)]
        if not result.empty and result['Kosten'].median() < 5:
            raise ValueError('Cached units look like ct/kWh, expected EUR/MWh')
        print(f"TTF cache loaded: {len(result)} values; last {result.index.max():%Y-%m-%d}" if not result.empty else 'TTF cache empty')
        return result
    except Exception as exc:
        print(f"WARNING: TTF cache unusable: {type(exc).__name__}: {exc}")
        return pd.DataFrame(columns=['Kosten'], index=pd.DatetimeIndex([], name='Datum'))


def ttf_trading_days(year):
    """ICE Endex energy derivatives. Early settlements are trading days.
    https://www.ice.com/publicdocs/ICE_Endex_Trading_Schedule.pdf
    """
    sunday = pd.Timestamp(easter(year))
    closed = [pd.Timestamp(year, 1, 1), sunday - pd.Timedelta(days=2),
              sunday + pd.Timedelta(days=1), pd.Timestamp(year, 12, 25)]
    weekdays = pd.bdate_range(f'{year}-01-01', f'{year}-12-31', name='Datum')
    return weekdays[~weekdays.isin(closed)]


def chart_calendar(today, latest=None):
    """Wait for the first completed session or an early first-day ICE price."""
    days = ttf_trading_days(today.year)
    if days[0] < today or days[0] == today == latest:
        return days
    return ttf_trading_days(today.year - 1)


def minimum_observations(days, today):
    return max(1, int((days < today).sum() * 0.6))


def has_rolling_history(df, days, needed):
    # Even on the first trading day the dashboard trend needs two prices.
    return len(df) >= 2 and df.index.isin(days).sum() >= needed


def validate_price_coverage(df, days, today):
    """Check actual prices on the chart calendar before interpolation."""
    year = days[0].year
    minimum_values = minimum_observations(days, today)
    values = df['Kosten'].reindex(days).dropna()
    actual = len(values)
    print(f'TTF {year}: {actual} genuine observations, minimum required: '
          f'{minimum_values} ({(days < today).sum()} completed trading days)')
    if actual < minimum_values:
        raise RuntimeError(
            f'Incomplete TTF data for {year}: {actual} genuine observations, '
            f'at least {minimum_values} required. Charts will not be updated.'
        )
    if len(df) < 2:
        raise RuntimeError('TTF dashboard needs at least two rolling prices.')
    if actual < 0.9 * (df.index.year == year).sum() or values.index.max() != df.index.max():
        raise RuntimeError('TTF chart calendar lost observations or the latest price.')
    if (today - values.index.max()).days > 7:
        raise RuntimeError('TTF series is stale (>7 calendar days). Charts not updated.')
    if len(values) > 1:
        largest_gap = values.index.to_series().diff().dt.days.max()
        if largest_gap > 14:
            raise RuntimeError(
                f'TTF contains an unexplained {int(largest_gap)}-day gap. '
                'Charts will not be updated.'
            )


def prepare_comparison(df, historical, today):
    days = chart_calendar(today, df.index.max())
    validate_price_coverage(df, days, today)

    # The historical TSV compares the nth trading day of each year.
    # As in the TSV generator, extend only the reference series if needed.
    reference = historical.sort_values('Datum')[['2022', 'Vorkrisenniveau²']]
    reference = reference.reset_index(drop=True).reindex(range(len(days)), method='ffill')
    reference.index = days
    prices = df['Kosten'].reindex(days).interpolate(method='linear', limit_area='inside')
    reference.insert(0, str(days[0].year), prices)
    return reference


if __name__ == '__main__':
    try:
        from user_agent import generate_user_agent
        import yfinance as yf
        from datawrapper import Datawrapper

        # set working directory, change if necessary
        os.chdir(os.path.dirname(__file__))
        from helpers import *
        import market_ids

        today = pd.Timestamp.today().normalize()
        days = chart_calendar(today)
        needed = minimum_observations(days, today)

        # Datawrapper API key
        dw_key = os.environ['DATAWRAPPER_API']
        dw = Datawrapper(access_token=dw_key)
        dw_id = 'C3pJx'

        """
        # SpaceX stock chart in Q
        spacex_ticker = 'SPCX'
        spacex_chart_id = 'cd90678a1369ca3d8a0e9f5c2febd9f1'
        """

        # headers for ICE data
        fheaders = {
            'user-agent': generate_user_agent(),
            'Cache-Control': 'no-cache',
            'Pragma': 'no-cache'
        }

        # Yahoo sometimes returns only one row even for period='5y'.
        # Try independent date ranges before considering the cached history.
        yahoo_attempts = [
            ('5y', {'period': '5y'}),
            ('explicit 2025+', {
                'start': '2025-01-01',
                'end': (today + pd.Timedelta(days=1)).strftime('%Y-%m-%d')
            }),
            ('2y', {'period': '2y'}),
        ]
        yahoo_frames = []

        for label, kwargs in yahoo_attempts:
            try:
                raw = yf.download(
                    'TTF=F', auto_adjust=False, progress=False,
                    threads=False, timeout=20, **kwargs
                )
                attempt = normalize_yahoo_download(raw, label)
                # Never count an unfinished Yahoo close towards coverage.
                attempt = attempt.loc[attempt.index < today]
                if not attempt.empty:
                    yahoo_frames.append(attempt)
                if has_rolling_history(attempt, days, needed):
                    break
            except Exception as exc:
                print(f"WARNING: Yahoo {label} failed: {type(exc).__name__}: {exc}")

        if yahoo_frames:
            df = pd.concat(yahoo_frames).sort_index()
            df = df[~df.index.duplicated(keep='last')]
        else:
            df = pd.DataFrame(columns=['Kosten'], index=pd.DatetimeIndex([], name='Datum'))

        # Only a previous *complete* rolling series can replace missing
        # historical Yahoo prices. ICE bars for a single futures contract
        # must NEVER be treated as rolling front-month prices all year.
        if not has_rolling_history(df, days, needed):
            print('WARNING: Yahoo history incomplete; checking last good TTF cache')
            cached = load_rolling_ttf_cache(TTF_CACHE)
            cached = cached.loc[cached.index < today]
            if not cached.empty:
                df = pd.concat([cached, df]).sort_index()
                df = df[~df.index.duplicated(keep='last')]
                print(f"Yahoo + cache: {len(df)} prices; "
                      f"chart year: {df.index.isin(days).sum()}")

        if df.empty:
            raise RuntimeError('No Yahoo or cached TTF data. Charts not updated.')

        print('Yahoo / cached rolling TTF data prepared')
        print(f"Rolling TTF date range: {df.index.min():%Y-%m-%d} -> {df.index.max():%Y-%m-%d}")
        print(f"Rolling TTF latest value: {df['Kosten'].iloc[-1]}")

        """
        # as Dataframe instead of Series
        # extract the Series and convert to DataFrame
        df = df[('Close', 'TTF=F')]
        df = df[df.index >= '2020-12-31'].dropna()
        df = df.to_frame(name='Kosten')

        # rename the index and adjust values
        df.index.rename('Datum', inplace=True)
        df['Kosten'] = df['Kosten'].round(2).astype(float)
        """

        # ------------------------------------------------------------------
        # Get latest data from ICE.
        #
        # ICE occasionally returns an empty response, HTML, a block page,
        # or otherwise invalid JSON. In that case we keep the Yahoo data
        # and allow the rest of the script to continue.
        # ------------------------------------------------------------------

        print("")
        print("========== ICE DEBUG ==========")
        bars = None
        try:
            # Missing monthly IDs must not disable the rolling Yahoo series.
            market_id = market_ids.market_id
            url = (
                'https://www.ice.com/marketdata/api/productguide/charting/'
                f'data/historical?marketId={market_id}&historicalSpan=2'
            )
            print(f"ICE market ID: {market_id}")
            print(f"ICE URL: {url}")
            resp = download_data(url, headers=fheaders)

            status_code = getattr(resp, 'status_code', 'unknown')

            if hasattr(resp, 'headers'):
                content_type = resp.headers.get('content-type', 'unknown')
            else:
                content_type = 'unknown'

            response_text = getattr(resp, 'text', '')

            if response_text is None:
                response_text = ''

            print(f"ICE HTTP status: {status_code}")
            print(f"ICE content-type: {content_type}")
            print(f"ICE response length: {len(response_text)} characters")
            print(f"ICE response start: {response_text[:500]!r}")

            # Raise an exception for HTTP errors such as 403, 429, 500 etc.
            if hasattr(resp, 'raise_for_status'):
                resp.raise_for_status()

            # Explicit check because json.loads('') produces an
            # unhelpful JSONDecodeError.
            if not response_text.strip():
                raise ValueError("ICE returned an empty response")

            # Parse response as JSON
            try:
                full_data = resp.json()
            except (AttributeError, ValueError):
                full_data = json.loads(response_text)

            print(f"ICE JSON type: {type(full_data).__name__}")

            if isinstance(full_data, dict):
                print(f"ICE top-level keys: {list(full_data.keys())}")

                # Determine bars data in ICE response.
                # The key used by ICE may vary.
                for key in ['bars', 'data']:
                    if key in full_data and full_data[key]:
                        bars = full_data[key]
                        print(f"ICE bars found under key: {key}")
                        break

                # Some ICE responses can contain bars inside a series list.
                if not bars and isinstance(full_data.get('series'), list):
                    for series_entry in full_data['series']:
                        if (
                            isinstance(series_entry, dict)
                            and series_entry.get('bars')
                        ):
                            bars = series_entry['bars']
                            print("ICE bars found under series -> bars")
                            break

            elif isinstance(full_data, list):
                # Debug information in case ICE changes to a list response.
                print(
                    f"ICE returned a top-level list "
                    f"with {len(full_data)} entries"
                )

                # If it already looks like bar data, use it.
                if full_data:
                    bars = full_data

            else:
                print(
                    "Warning: ICE returned an unexpected JSON structure: "
                    f"{type(full_data).__name__}"
                )

            if bars:
                print(f"ICE bars count: {len(bars)}")
                print(f"ICE latest bar raw: {bars[-1]}")
            else:
                print("ICE response contains no usable bars")

        except Exception as e:
            print(f"Warning: ICE request/parsing failed: {type(e).__name__}: {e}")
            print("Skipping ICE update and using Yahoo Finance data only")
            bars = None

        print("======== END ICE DEBUG ========")
        print("")

        # If no ICE data found, skip merging ICE price
        if not bars:
            print("Warning: No ICE data found; skipping ICE update")

        else:
            try:
                df_ice = pd.DataFrame(
                    bars,
                    columns=['Datum', 'Kosten']
                )

                df_ice = df_ice.tail(1)

                print("ICE latest row after DataFrame conversion:")
                print(df_ice.to_string(index=False))

                df_ice['Datum'] = pd.to_datetime(
                    df_ice['Datum']
                ).dt.strftime('%Y-%m-%d')

                df_ice['Datum'] = pd.to_datetime(df_ice['Datum'])
                df_ice.set_index('Datum', inplace=True)

                df_ice['Kosten'] = (
                    df_ice['Kosten']
                    .round(2)
                    .astype(float)
                )

                print(
                    f"ICE latest parsed date: "
                    f"{df_ice.index[-1].strftime('%Y-%m-%d')}"
                )
                print(
                    f"ICE latest parsed value: "
                    f"{df_ice['Kosten'].iloc[-1]}"
                )

                ice_date = df_ice.index[-1]
                ice_price = df_ice['Kosten'].iloc[-1]
                if (pd.isna(ice_date) or ice_date > today
                        or ice_date not in ttf_trading_days(ice_date.year)
                        or not np.isfinite(ice_price) or ice_price <= 0):
                    raise ValueError('Invalid ICE trading date or price')

                # merge with main DataFrame, avoiding duplicates
                df = pd.concat([df, df_ice], axis=0)
                df = df[~df.index.duplicated(keep='last')]
                df = df.sort_index()

                print("ICE latest value successfully merged with Yahoo data")

            except Exception as e:
                print(
                    f"Warning: ICE bars could not be processed: "
                    f"{type(e).__name__}: {e}"
                )
                print("Continuing with Yahoo Finance data only")

        print(
            f"Final latest TTF date before chart processing: "
            f"{df.index[-1].strftime('%Y-%m-%d')}"
        )
        print(
            f"Final latest TTF value before chart processing: "
            f"{df['Kosten'].iloc[-1]}"
        )

        # create chart with comparison
        dfold = pd.read_csv(
            './data/ttf-gas-stock-historical.tsv',
            sep='\t',
            index_col=None
        )

        dfnew = prepare_comparison(df, dfold, today)
        year = dfnew.index[0].year

        df['Kosten'] = df['Kosten'].round(0).astype(int)

        """
        # get weekdays for current year from Dutch stock market
        # import pandas_market_calendars as mcal
        xams = mcal.get_calendar('LSE')  # ICE US
        early = xams.schedule(
            start_date='2024-01-01',
            end_date='2024-12-31'
        )
        df_tradingdays = pd.DataFrame(
            pd.DatetimeIndex(
                mcal.date_range(
                    early,
                    frequency='1D'
                )
            )
        )
        """

        """
        # START historical ICE data from
        # theice.com/products/27996665/Dutch-TTF-Gas-Futures/
        # data?marketId=5396828

        url = (
            'https://www.theice.com/marketdata/'
            'DelayedMarkets.shtml?getHistoricalChartDataAsJson=&marketId='
            + market_id
            + '&historicalSpan=3'
        )

        resp = download_data(url, headers=fheaders)
        json_file = resp.text
        full_data = json.loads(json_file)

        # create dataframe and format date column
        df = pd.DataFrame(
            full_data['bars'],
            columns=['Datum', 'Kosten']
        )

        df['Datum'] = pd.to_datetime(df['Datum'])
        df.set_index('Datum', inplace=True)

        df = (
            df['Kosten'][df.index >= '2020-12-31']
            .to_frame()
            .dropna()
        )

        # round numbers
        df['Kosten'] = df['Kosten'].round(0).astype(int)
        # END old historical ICE data
        """

        # save current price as csv for dashboard
        df_intra_today = df.copy()

        # df_intra_today.index = pd.to_datetime(
        #     df_intra_today.index
        # ).strftime('%Y-%m-%d')

        df_intra_today = df_intra_today.rename(
            columns={
                df_intra_today.columns[0]: 'Gas-Börsenpreis'
            }
        )

        df_intra_today = pd.concat(
            [df_intra_today.tail(2)]
        )

        df_intra_today.to_csv(
            './data/ttf-gas-stock-dash.csv'
        )

        # Generate dashboard history from 2025 onwards (Yahoo + last ICE point).
        df_dash_full = df.copy()

        # ensure clean index and column name for dashboard
        df_dash_full = (
            df_dash_full[
                ~df_dash_full.index.duplicated(keep='last')
            ]
            .sort_index()
        )

        # keep from 2025-01-01 onward
        df_dash_full = df_dash_full[
            df_dash_full.index >= pd.Timestamp('2025-01-01')
        ]

        # rename to dashboard column name
        df_dash_full = df_dash_full.rename(
            columns={
                'Kosten': 'Gas-Börsenpreis'
            }
        )

        # drop non-trading days / holidays (rows without data)
        df_dash_full = df_dash_full[
            df_dash_full['Gas-Börsenpreis'].notna()
        ]

        df_dash_full.to_csv(
            './data/ttf-gas-stock-dash_full.csv'
        )

        """
        # START hourly prices (not reliable)

        # save current price as csv for dashboard

        # get latest intraday data from ICE
        # (avoid errors with Yahoo Finance)
        url = (
            'https://www.theice.com/marketdata/'
            'DelayedMarkets.shtml?getIntradayChartDataAsJson=&marketId='
            + market_id
        )

        resp = download_data(url, headers=fheaders)
        json_file = resp.text
        full_data = json.loads(json_file)

        df_intra = pd.DataFrame(
            full_data['bars'],
            columns=['Datum', 'Intraday']
        )

        df_intra = df_intra.tail(1)
        df_intra['Datum'] = pd.to_datetime(df_intra['Datum'])
        df_intra.set_index('Datum', inplace=True)

        df_intra_today = df_intra.copy()
        df_intra_today = df.copy()

        # df_intra_today.index = pd.to_datetime(
        #     df_intra_today.index
        # ).strftime('%Y-%m-%d')

        df_intra_today = df_intra_today.rename(
            columns={
                df_intra_today.columns[0]:
                'Gas-Börsenpreis'
            }
        )

        df_intra_today = pd.concat(
            [df_intra_today.head(1), df_intra_today.tail(1)]
        )

        df_intra_today.to_csv(
            './data/ttf-gas-stock-dash.csv'
        )

        # END hourly prices (not reliable)

        # calculate intraday mean and drop everything except last row
        df_intra['Kosten'] = df_intra['Intraday'].mean()

        df_intra = df_intra.drop(
            df_intra.index.to_list()[0:-1],
            axis=0
        )

        df_intra = df_intra.drop(
            'Intraday',
            axis=1
        )

        df_intra['Kosten'] = (
            df_intra['Kosten']
            .round(0)
            .astype(int)
        )

        # create final dataframe with historical and intraday data
        # drop last pseudo historical value from Yahoo
        # and replace with intraday data
        df.drop(df.tail(1).index, inplace=True)

        df_full = pd.concat(
            [df, df_intra]
        )
        """

        # convert Euro / MWh to Cent / kWh
        dfnew[f'{year}'] = dfnew[f'{year}'].replace(
            r'^\s*$',
            np.nan,
            regex=True
        )

        dfnew = dfnew.divide(10).round(3)
        df = df.divide(10)

        # get pre-crisis value
        kwh_new = dfnew[f'{year}'].loc[
            dfnew[f'{year}'].last_valid_index()
        ]

        kwh_new_pos = dfnew[f'{year}'].index.get_loc(
            dfnew[f'{year}'].last_valid_index()
        )

        kwh_old = dfnew.iloc[
            kwh_new_pos
        ]['Vorkrisenniveau²']

        title_kwh_diff = round(
            (kwh_new - kwh_old),
            1
        )

        title_kwh_diff_perc = round(
            100 * (kwh_new - kwh_old) / kwh_old,
            0
        ).astype(int)

        title_kwh = round(kwh_new, 1)

        dfnew[f'{year}'] = dfnew[f'{year}'].fillna('')

        print("")
        print("========== CHART DEBUG ==========")
        print(f"Current chart year: {year}")
        print(f"Latest current-year value: {kwh_new}")
        print(f"Vorkrisenniveau: {kwh_old}")
        print(f"Difference: {title_kwh_diff}")
        print(f"Difference percent: {title_kwh_diff_perc}")
        print("======== END CHART DEBUG ========")
        print("")

        # dynamic chart title
        title_old = (
            f'Gas kostet im Grosshandel '
            f'{title_kwh.astype(str).replace(".", ",")} Cent'
        )

        if title_kwh_diff > 0:
            title = (
                f'Gas kostet im Grosshandel '
                f'{title_kwh.astype(str).replace(".", ",")} Cent – '
                f'{title_kwh_diff_perc} Prozent mehr als vor der Krise'
            )

        elif title_kwh_diff == 0:
            title = (
                f'Gas kostet im Grosshandel '
                f'{title_kwh.astype(str).replace(".", ",")} Cent – '
                f'so viel wie vor der Krise'
            )

        else:
            title = (
                f'Gas kostet im Grosshandel '
                f'{title_kwh.astype(str).replace(".", ",")} Cent – '
                f'{abs(title_kwh_diff_perc)} Prozent weniger als '
                f'vor der Krise'
            )

        """
        title_old = (
            f'Gas kostet im Grosshandel '
            f'{title_kwh.astype(str).replace(".", ",")} Cent'
        )

        if title_kwh_diff > 0:
            title = (
                f'Gas kostet im Grosshandel '
                f'{title_kwh.astype(str).replace(".", ",")} Cent – '
                f'{title_kwh_diff.astype(str).replace(".", ",")} '
                f'Cent mehr als vor der Krise'
            )

        elif title_kwh_diff == 0:
            title = (
                f'Gas kostet im Grosshandel '
                f'{title_kwh.astype(str).replace(".", ",")} Cent – '
                f'so viel wie vor der Krise'
            )

        else:
            title = (
                f'Gas kostet im Grosshandel '
                f'{title_kwh.astype(str).replace(".", ",")} Cent – '
                f'{abs(title_kwh_diff).astype(str).replace(".", ",")} '
                f'Cent weniger als vor der Krise'
            )
        """

        # create date for chart notes
        timecode = df.index[-1]  # old: df_full
        timecode_str = timecode.strftime('%-d. %-m. %Y')

        notes_chart = (
            '¹ Preise für Terminkontrakte mit Lieferung '
            'im jeweils nächsten Monat.<br>Stand: '
            + timecode_str
        )

        notes_chart_new = (
            '¹ Preise für Terminkontrakte mit Lieferung '
            'im jeweils nächsten Monat.<br>'
            '² Durchschnitt 2018-2020.<br>Stand: '
            + timecode_str
        )

        """
        # SpaceX stock chart:
        # historical daily close values from Yahoo Finance.

        # Do not force an intraday/overnight point:
        # for SPCX, Yahoo's quote and chart endpoints
        # currently expose inconsistent values or block requests.

        df_spacex = yf.download(
            spacex_ticker,
            period='1y',
            interval='1d',
            auto_adjust=False
        )

        df_spacex = df_spacex['Close'].dropna()

        if isinstance(df_spacex, pd.Series):
            df_spacex = df_spacex.to_frame(
                name=spacex_ticker
            )
        else:
            df_spacex = df_spacex.rename(
                columns={
                    df_spacex.columns[0]:
                    spacex_ticker
                }
            )

        df_spacex.index.rename(
            'Date',
            inplace=True
        )

        df_spacex = df_spacex.sort_index()

        df_spacex[spacex_ticker] = (
            df_spacex[spacex_ticker]
            .round(2)
            .astype(float)
        )

        title_spacex = (
            'So hat sich die SpaceX-Aktie '
            'seit Handelsstart entwickelt'
        )

        spacex_timecode = df_spacex.index[-1]

        spacex_timecode_str = spacex_timecode.strftime(
            '%-d. %-m. %Y'
        )

        notes_spacex = (
            'Schlusskurse.<br>Stand: '
            + spacex_timecode_str
        )

        # Q option: minimal value Y-axis.
        # Keep it below the lowest value in the data.
        spacex_min_y = int(
            np.floor(
                df_spacex[spacex_ticker].min() / 10
            ) * 10
        )
        """

        # convert DatetimeIndex
        # df_full.index = df_full.index.strftime('%Y-%m-%d')

        # run Q function
        # This Q chart displays the full multi-year rolling history.
        # Do not replace it with a 2025+ cached fragment.
        years_covered = (today - df.index.min()).days
        if years_covered >= 4 * 365:
            update_chart(
                id='4decc4d9f742ceb683fd78fa5937acfd',
                title=title_old,
                notes=notes_chart,
                data=df
            )
        else:
            print('WARNING: Skipping full-history Q chart: Yahoo history incomplete')

        update_chart(
            id='74063b3ff77f45a56472a5cc70bb2a93',
            title=title,
            notes=notes_chart_new,
            data=dfnew
        )

        """
        update_chart(
            id=spacex_chart_id,
            title=title_spacex,
            data=df_spacex,
            notes=notes_spacex,
            options={
                'lineChartOptions': {
                    'minValue': spacex_min_y
                }
            }
        )
        """

        # Rename column for Datawrapper
        dfnew = dfnew.rename(
            columns={
                'Vorkrisenniveau²':
                'Vorkrisen-Niveau²'
            }
        )

        # update Datawrapper chart
        dfnew.reset_index(inplace=True)

        dw_chart = dw.add_data(
            chart_id=dw_id,
            data=dfnew
        )

        dw.update_chart(
            chart_id=dw_id,
            title=title
        )

        date = {
            'annotate': {
                'notes': f' {notes_chart_new}'
            }
        }

        dw.update_metadata(
            chart_id=dw_id,
            metadata=date
        )

        dw.publish_chart(
            chart_id=dw_id,
            display=False
        )

    except:
        raise
