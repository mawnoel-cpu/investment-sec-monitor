"""Explicit synthetic approval for public tests, never the user's approval."""
import copy
from decision_policy import RULES


def fixture_rules(starter_policy_id,effective_at,account_id='PAPER-001'):
    return dict(schema_version='0.20',account_id=account_id,version=1,previous_rules_id=None,
                starter_policy_id=starter_policy_id,effective_at=effective_at,
                approval=dict(authority='SYNTHETIC_TEST',scope='PAPER_TEST_RULES_ONLY',
                              basis='Synthetic automated test; not investor approval'),rules=copy.deepcopy(RULES))
