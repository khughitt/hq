"""Request-linked Tasks parks: the link token a strong-hold park carries (plan ruling 4).
HQ only reads Tasks."""

__all__ = ['CLOSEOUT_CLAIM_AGE_MS', 'HANDOFF_MIN_BYTES', 'PARK_EVIDENCE_AGE_MS', 'TASKS_TIMEOUT_S',
           'link_token']

PARK_EVIDENCE_AGE_MS = 20_000
CLOSEOUT_CLAIM_AGE_MS = 120_000
TASKS_TIMEOUT_S = 15
HANDOFF_MIN_BYTES = 16


def link_token(request_id: str) -> str:
    """The text a park's next step carries to link it to a strong hold."""
    return f'hold:{request_id}'
