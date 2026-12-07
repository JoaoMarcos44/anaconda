"""The retired direct API transport cannot access credentials or the network."""
from unittest.mock import patch

import pytest

from anaconda_harness import claude
from anaconda_harness.review import ProviderError


@pytest.mark.parametrize("entry", [claude.complete, claude.review])
def test_retired_transport_fails_before_discovery_or_submission(entry):
    with (patch("socket.socket", side_effect=AssertionError("unexpected network")),
          patch("os.environ.get", side_effect=AssertionError("unexpected credential read")),
          pytest.raises(ProviderError, match="retirada") as error):
        entry({}, "fixture")
    assert error.value.kind == "unsupported_protocol"
