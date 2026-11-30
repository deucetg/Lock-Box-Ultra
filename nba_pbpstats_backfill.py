"""LOCKBOX ULTRA V1.1 - Resumable PBP Stats historical backfill."""

import argparse
import gzip
import json
import time
import urllib.parse
import urllib.request
import urllib.error
import zipfile

from collections import Counter
from datetime import date, datetime, timezone
from pathlib import Path


BASE = 'https://api.pbpstats.com'

COMMON = {
    'Season': '2026-27',
    'SeasonType': 'Regular Season'
}

KINDS = ('Player', 'Team', 'Opponent')

START = '2026-10-20'
DEFAULT_END = '2026-11-29'

REQUEST_TIMEOUT = 90
MAX_ATTEMPTS = 3
RETRYABLE_HTTP = (500, 502, 503, 504)


def require(ok, message):
    if not ok:
        raise ValueError(message)


def fetch(endpoint, params, delay):

    url = BASE + endpoint + '?' + urllib.parse.urlencode(params)

    req = urllib.request.Request(
        url,
        headers={
            'Accept': 'application/json',
            'User-Agent': 'NBA-LOCKBOX-Personal-Research/1.1'
        }
    )

    for attempt in range(MAX_ATTEMPTS):

        wait = max(delay, 5)

        if attempt > 0:
            wait = max(wait, 30 * attempt)

        time.sleep(wait)

        print(
            f'{endpoint}: '
            f'{params.get("FromDate", "schedule")} '
            f'{params.get("Type", "")} '
            f'attempt {attempt + 1}/{MAX_ATTEMPTS}',
            flush=True
        )

        try:

            with urllib.request.urlopen(
                req,
                timeout=REQUEST_TIMEOUT
            ) as response:

                raw = response.read(16000001)

            require(
                len(raw) <= 16000000,
                'Response too large'
            )

            return json.loads(raw)

        except urllib.error.HTTPError as e:

            retry_after = e.headers.get('Retry-After')

            if (
                e.code not in RETRYABLE_HTTP
                or attempt == MAX_ATTEMPTS - 1
                or retry_after
            ):

                raise RuntimeError(
                    f'HTTP {e.code}; collection stopped. '
                    f'Retry-After: '
                    f'{retry_after or "not supplied"}'
                ) from e

            print(
                f'HTTP {e.code}: temporary server error. '
                f'Waiting before retry.',
                flush=True
            )

        except (TimeoutError, urllib.error.URLError) as e:

            if attempt == MAX_ATTEMPTS - 1:
                raise

            print(
                f'Temporary connection failure: {e}',
                flush=True
            )

    raise RuntimeError('Request attempts exhausted')


def group_schedule(payload, start, end):

    days = {}
    seen = set()

    rows = payload['results']

    require(
        isinstance(rows, list) and rows,
        'Empty schedule'
    )

    for g in rows:

        day = str(g['Date'])[:10]

        date.fromisoformat(day)

        if not start <= day <= end:
            continue

        gid = str(g['GameId'])

        require(
            gid not in seen,
            'Duplicate schedule game'
        )

        seen.add(gid)

        if not all(
            isinstance(g.get(s + k), (int, float))
            and g[s + k] > 0
            for s in ('Home', 'Away')
            for k in ('Points', 'Possessions')
        ):
            continue

        days.setdefault(day, []).append(g)

    require(
        days,
        'No completed games in requested range'
    )

    return days


def validate(day, games, payloads):

    expected = {}

    for g in games:

        require(
            str(g['Date'])[:10] == day,
            'Schedule date mismatch'
        )

        for side, other in (
            ('Home', 'Away'),
            ('Away', 'Home')
        ):

            tid = str(g[side + 'TeamId'])

            require(
                tid not in expected,
                'Duplicate team on date'
            )

            expected[tid] = (
                g[side + 'Points'],
                g[other + 'Points'],
                g[side + 'Possessions'],
                g[other + 'Possessions']
            )

    counts = {}

    for kind in KINDS:

        rows = payloads[kind]['multi_row_table_data']

        require(
            isinstance(rows, list) and rows,
            f'{kind}: empty rows'
        )

        seen = set()
        teams = set()
        points = Counter()

        for r in rows:

            tid = str(r['TeamId'])
            entity = str(r['EntityId'])

            key = (tid, entity)

            require(
                key not in seen,
                f'{kind}: duplicate entity'
            )

            seen.add(key)
            teams.add(tid)

            require(
                tid in expected
                and r['GamesPlayed'] == 1,
                f'{kind}: wrong date or team'
            )

            if kind == 'Player':

                points[tid] += r.get('Points', 0)

            else:

                require(
                    entity == tid,
                    f'{kind}: unexpected entity'
                )

                p, o, op, dp = expected[tid]

                want = (
                    (p, o, op, dp)
                    if kind == 'Team'
                    else (o, p, dp, op)
                )

                got = tuple(
                    r.get(k)
                    for k in (
                        'Points',
                        'OpponentPoints',
                        'OffPoss',
                        'DefPoss'
                    )
                )

                require(
                    got == want,
                    f'{kind}: score/possession mismatch'
                )

                for suffix in ('FGA', 'FGM'):

                    zones = sum(
                        r.get(z + suffix, 0)
                        for z in (
                            'AtRim',
                            'ShortMidRange',
                            'LongMidRange',
                            'Corner3',
                            'Arc3'
                        )
                    )

                    total = (
                        r.get('FG2' + suffix[-1], 0)
                        + r.get('FG3' + suffix[-1], 0)
                    )

                    require(
                        zones == total,
                        f'{kind}: shot zone mismatch'
                    )

        require(
            teams == set(expected),
            f'{kind}: missing teams'
        )

        if kind == 'Player':

            require(
                all(
                    points[t] == e[0]
                    for t, e in expected.items()
                ),
                'Player points do not reconcile'
            )

        counts[kind] = len(rows)

    return counts


def save_day(root, day, games, payloads):

    counts = validate(
        day,
        games,
        payloads
    )

    dest = root / 'days' / (day + '.json.gz')

    dest.parent.mkdir(
        parents=True,
        exist_ok=True
    )

    tmp = dest.with_suffix('.tmp')

    record = {
        'date': day,
        'source': 'PBP Stats',
        'season': COMMON['Season'],

        'collected_utc': datetime.now(
            timezone.utc
        ).isoformat(),

        'games': games,
        'counts': counts,
        'payloads': payloads
    }

    with gzip.open(
        tmp,
        'wt',
        encoding='utf-8'
    ) as f:

        json.dump(
            record,
            f,
            separators=(',', ':'),
            allow_nan=False
        )

    tmp.replace(dest)

    return counts


def cached(root, day, games):

    p = root / 'days' / (day + '.json.gz')

    if not p.exists():
        return False

    try:

        with gzip.open(
            p,
            'rt',
            encoding='utf-8'
        ) as f:

            r = json.load(f)

        return (
            r['date'] == day

            and r['season'] == COMMON['Season']

            and {
                str(g['GameId'])
                for g in r['games']
            } == {
                str(g['GameId'])
                for g in games
            }

            and validate(
                day,
                games,
                r['payloads']
            ) == r['counts']
        )

    except (
        ValueError,
        OSError,
        EOFError,
        KeyError,
        TypeError
    ):

        return False


def manifest(root, days):

    done = [
        d for d in sorted(days)
        if cached(root, d, days[d])
    ]

    result = {
        'target_dates': len(days),

        'verified_dates': len(done),

        'target_games': sum(
            map(len, days.values())
        ),

        'verified_games': sum(
            len(days[d]) for d in done
        ),

        'verified_days': done,

        'pending_days': sorted(
            set(days) - set(done)
        ),

        'scope': (
            'Daily advanced totals; '
            'PBP Stats internal reconciliation; '
            'ESPN join pending'
        )
    }

    p = root / 'manifest.json'

    tmp = p.with_suffix('.tmp')

    tmp.write_text(
        json.dumps(result, indent=2) + '\n'
    )

    tmp.replace(p)

    print(
        'Progress:',
        result['verified_dates'],
        '/',
        result['target_dates'],
        'dates;',
        result['verified_games'],
        '/',
        result['target_games'],
        'games',
        flush=True
    )

    return result


def run(
    root,
    start,
    end,
    batch,
    delay,
    seed=None
):

    require(
        date.fromisoformat(start)
        <= date.fromisoformat(end),
        'Invalid date range'
    )

    require(
        1 <= batch <= 7 and delay >= 5,
        'Batch 1-7 days; delay at least 5 seconds'
    )

    root.mkdir(
        parents=True,
        exist_ok=True
    )

    print(
        'LOCKBOX ULTRA Historical Backfill V1.1',
        flush=True
    )

    if seed:

        with zipfile.ZipFile(seed) as z:

            load = lambda name: json.loads(
                z.read(name + '.json')
            )

            days = group_schedule(
                load('schedule'),
                start,
                end
            )

            day = load('report')[
                'validation'
            ]['target_date']

            require(
                day in days,
                'Audit date outside scope'
            )

            save_day(
                root,
                day,
                days[day],
                {
                    k: load('daily_' + k)
                    for k in KINDS
                }
            )

        return manifest(root, days)

    days = group_schedule(
        fetch(
            '/get-games/nba',
            COMMON,
            delay
        ),
        start,
        end
    )

    pending = [
        d for d in sorted(
            days,
            reverse=True
        )
        if not cached(
            root,
            d,
            days[d]
        )
    ]

    print(
        f'{len(days) - len(pending)} dates already validated.',
        flush=True
    )

    print(
        f'{len(pending)} dates remaining.',
        flush=True
    )

    print(
        f'Collecting up to {batch} new dates.',
        flush=True
    )

    try:

        for day in pending[:batch]:

            print(
                f'Collecting {day}',
                flush=True
            )

            payloads = {
                k: fetch(
                    '/get-totals/nba',
                    dict(
                        COMMON,
                        FromDate=day,
                        ToDate=day,
                        Type=k
                    ),
                    delay
                )
                for k in KINDS
            }

            counts = save_day(
                root,
                day,
                days[day],
                payloads
            )

            print(
                day,
                'validated and saved:',
                counts,
                flush=True
            )

    finally:

        manifest(root, days)


if __name__ == '__main__':

    p = argparse.ArgumentParser(
        description=__doc__
    )

    p.add_argument(
        '--out',
        type=Path,
        default=Path('private_pbpstats')
    )

    p.add_argument(
        '--start',
        default=START
    )

    p.add_argument(
        '--end',
        default=DEFAULT_END
    )

    p.add_argument(
        '--batch',
        type=int,
        default=5
    )

    p.add_argument(
        '--delay',
        type=float,
        default=5
    )

    p.add_argument(
        '--seed-audit',
        type=Path
    )

    a = p.parse_args()

    run(
        a.out,
        a.start,
        a.end,
        a.batch,
        a.delay,
        a.seed_audit
    )
