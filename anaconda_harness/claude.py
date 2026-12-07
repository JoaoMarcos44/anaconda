"""Compatibility notice for callers of the retired direct Messages transport."""
from .review import ProviderError


def complete(*args, **kwargs):
    raise ProviderError("unsupported_protocol", "A integração HTTP foi retirada. Selecione explicitamente claude-code.")


review = complete
