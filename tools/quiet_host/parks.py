"""Request-linked Tasks parks: the link token a strong-hold park carries (plan ruling 4).
HQ only reads Tasks."""

__all__ = ['link_token']


def link_token(request_id: str) -> str:
    """The text a park's next step carries to link it to a strong hold."""
    return f'hold:{request_id}'
