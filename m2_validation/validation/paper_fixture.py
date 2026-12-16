"""Explicitly synthetic practice setup for unit/browser tests only."""

def fixture_config(effective_at='2026-12-16T10:00:00+00:00'):
    return dict(schema_version='0.18',account_id='PAPER-001',mode='FIXTURE',version=1,
                previous_policy_id=None,effective_at=effective_at,
                approval=dict(authority='SYNTHETIC_TEST',scope='STARTER_CONFIGURATION_ONLY',basis='Synthetic automated test; no investor approval inferred'),
                settings=dict(initial_cash='100000.00',currency='USD',horizon_days=90,
                              max_position_percent='10',max_sector_percent='25',min_cash_percent='10',
                              instrument_scope='US_COMMON_STOCKS',borrowing_allowed=False))
