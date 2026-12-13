"""Read-only, exact-join evidence retrieval. No access to worked answers."""
import sqlite3
from pathlib import Path

TABLES = ('case_scopes', 'ads', 'delivery_report', 'outcome_reports',
          'secondary_reports', 'ad_limits', 'ab_tests', 'video_segment_metrics')
IDS = ('report_id', 'limit_id', 'segment_report_id', 'delivery_id', 'scope_id', 'ad_id', 'comparison_id')


def latest(rows, keys):
    grouped = {}
    for row in rows:
        key = tuple(row[k] for k in keys)
        rank = (row.get('reported_on', ''), row.get('effective_on', ''))
        if key not in grouped or rank > grouped[key][0]:
            grouped[key] = (rank, row)
        elif rank == grouped[key][0] and row != grouped[key][1]:
            raise ValueError('Ambiguous snapshot for ' + str(key))
    return [v[1] for k, v in sorted(grouped.items())]


class EvidenceStore:
    def __init__(self, dataset):
        self.root = Path(dataset).resolve()
        self.db = sqlite3.connect(':memory:', uri=True)
        self.db.row_factory = sqlite3.Row
        for table in TABLES:
            path = self.root / (table + '.sqlite')
            if not path.is_file():
                raise FileNotFoundError(path)
            self.db.execute(f'ATTACH DATABASE ? AS {table}_db', (path.as_uri() + '?mode=ro',))
        self.db.execute('PRAGMA query_only=ON')

    def rows(self, sql, params=()):
        return [dict(r) for r in self.db.execute(sql, params)]

    def schema(self):
        return {t: self.rows(f'SELECT sql FROM {t}_db.sqlite_master WHERE type="table"') for t in TABLES}

    def case(self, request):
        cutoff = request['as_of']
        scopes = self.rows('SELECT * FROM case_scopes WHERE case_id=? ORDER BY scope_id', (request['case_id'],))
        ads = self.rows('SELECT * FROM ads WHERE campaign_id=? ORDER BY ad_id', (request['campaign_id'],))
        deliveries = self.rows('''SELECT d.* FROM delivery_report d JOIN case_scopes s USING(scope_id)
          JOIN ads a USING(ad_id) WHERE s.case_id=? AND a.campaign_id=? AND d.delivery_date<=?
          ORDER BY d.delivery_id''', (request['case_id'], request['campaign_id'], cutoff))
        # Peer evidence remains distinct and can never become a rollout candidate.
        peers = self.rows('''SELECT d.* FROM delivery_report d JOIN ads a USING(ad_id)
          JOIN case_scopes s USING(scope_id) WHERE a.campaign_id=? AND a.ad_source='peer'
          AND s.case_id IS NULL AND d.delivery_date<=? ORDER BY d.delivery_id''', (request['campaign_id'], cutoff))
        all_deliveries = deliveries + peers
        dids = [d['delivery_id'] for d in all_deliveries]
        bundle = {'request': dict(request), 'scopes': scopes, 'ads': ads,
                  'deliveries': deliveries, 'peer_deliveries': peers}
        for table in ('outcome_reports', 'secondary_reports', 'ab_tests', 'video_segment_metrics'):
            bundle[table] = self.rows(f'SELECT * FROM {table} WHERE delivery_id IN ({",".join("?" for _ in dids)}) AND reported_on<=?', (*dids, cutoff)) if dids else []
        sids = [s['scope_id'] for s in scopes]
        limits = self.rows(f'SELECT * FROM ad_limits WHERE scope_id IN ({",".join("?" for _ in sids)}) AND reported_on<=? AND effective_on<=?', (*sids, cutoff, cutoff)) if sids else []
        bundle['ad_limits'] = latest(limits, ('scope_id', 'ad_id'))
        bundle['outcome_reports'] = latest(bundle['outcome_reports'], ('delivery_id', 'event'))
        bundle['secondary_reports'] = latest(bundle['secondary_reports'], ('delivery_id', 'metric'))
        bundle['video_segment_metrics'] = latest(bundle['video_segment_metrics'], ('delivery_id', 'segment_start_ms', 'segment_end_ms'))
        bundle['peer_scopes'] = self.rows(f'SELECT * FROM case_scopes WHERE scope_id IN ({",".join("?" for _ in peers)})', tuple(d['scope_id'] for d in peers)) if peers else []
        brief = [(p.name, p.read_text()) for p in sorted((self.root/'campaign_briefs').glob('*.md')) if '`'+request['campaign_id']+'`' in p.read_text()]
        if len(brief) != 1:
            raise ValueError('Campaign brief must be unique')
        bundle['brief'] = {'source_id': request['campaign_id'], 'filename': brief[0][0], 'text': brief[0][1]}
        return bundle


def ledger(bundle):
    result = {bundle['request']['case_id']: bundle['request'], bundle['brief']['source_id']: bundle['brief']}
    for collection, rows in bundle.items():
        if not isinstance(rows, list):
            continue
        for row in rows:
            # A/B comparison IDs intentionally refer to all arms.
            key = row.get('comparison_id') if collection == 'ab_tests' else next((row[k] for k in IDS if k in row), None)
            if key:
                if collection == 'ab_tests':
                    result.setdefault(key, []).append(row)
                else:
                    result[key] = row
    return result
