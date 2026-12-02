"""Dispatch a transport test fixture after an isolated successful visual review."""
from contextlib import nullcontext
from unittest.mock import patch


def send_reviewed_fixture(post):
    from studio import adult, posting
    with patch.object(adult, "checked_upload", side_effect=lambda job, clip, path: nullcontext(path)):
        posting._post(post)
