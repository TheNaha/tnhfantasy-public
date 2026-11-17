"""Characterization tests for the shared worker auth and download-request code.

`remote_agent/provider_core/auth.py` is the fleet's only credential comparison
(`remote_agent/server.py` and every Beam/Modal app call it), and
`build_authenticated_download_request` decides which secret may be attached to
which host. Neither had an executable test: the only file that mentioned them
was an AST parity check that asserts no behaviour at all.

These pin the documented contract, including the two production incidents the
module docstrings describe (a non-ASCII header raising inside
`hmac.compare_digest`, and a token sent to the wrong host).
"""

import sys

import pytest

from tests.repo_paths import require_repo_root

# `provider_core` lives in `remote_agent/`, not in the backend package. Use the
# repo-root helper rather than a relative `parents[...]`, which is `/` inside the
# documented container runner.
REMOTE_AGENT_DIR = require_repo_root("remote_agent/provider_core/auth.py") / "remote_agent"
if str(REMOTE_AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(REMOTE_AGENT_DIR))

from provider_core.auth import bearer_from_header, token_matches
from provider_core.downloads import build_authenticated_download_request


class TestTokenMatches:
    def test_matching_token_is_true(self):
        assert token_matches("s3cret", "s3cret") is True
        assert token_matches(b"s3cret", "s3cret") is True
        assert token_matches("s3cret", b"s3cret") is True

    def test_wrong_token_is_false(self):
        assert token_matches("wrong", "s3cret") is False

    def test_unconfigured_secret_never_matches(self):
        """An empty expected value must not authenticate the empty string."""
        assert token_matches("", "") is False
        assert token_matches("anything", "") is False
        assert token_matches(None, "") is False

    def test_missing_or_non_string_token_is_false(self):
        assert token_matches(None, "s3cret") is False
        assert token_matches(123, "s3cret") is False
        assert token_matches({"token": "s3cret"}, "s3cret") is False
        assert token_matches([], "s3cret") is False

    def test_non_ascii_token_does_not_raise(self):
        """Starlette decodes headers as latin-1, so this reaches the comparison.

        `hmac.compare_digest` raises TypeError on a `str` holding a byte >= 0x80;
        that used to escape as a 500 which the backend read as "this provider is
        unhealthy, retry elsewhere" — a paid failover on a wrong credential.
        """
        assert token_matches("tökén", "s3cret") is False
        assert token_matches("tökén", "tökén") is True

    def test_lone_surrogate_token_does_not_raise(self):
        assert token_matches("bad\udcff", "s3cret") is False


class TestBearerFromHeader:
    def test_extracts_the_token(self):
        assert bearer_from_header("Bearer s3cret") == "s3cret"
        assert bearer_from_header("bearer s3cret") == "s3cret", "scheme is case-insensitive"

    def test_any_other_shape_is_empty(self):
        assert bearer_from_header(None) == ""
        assert bearer_from_header("") == ""
        assert bearer_from_header("s3cret") == ""
        assert bearer_from_header("Basic s3cret") == ""
        assert bearer_from_header("Bearer" ) == ""


class TestDownloadRequestAuth:
    HF_URL = "https://huggingface.co/org/model/resolve/main/model.safetensors"
    CIVITAI_URL = "https://civitai.com/api/download/models/12345"

    def test_hf_token_is_a_bearer_header_and_stays_out_of_the_url(self):
        url, headers, info = build_authenticated_download_request(
            self.HF_URL, hf_token="hf_abc"
        )
        assert headers == {"Authorization": "Bearer hf_abc"}
        assert "hf_abc" not in url
        assert info == {"used_hf_token": True, "used_civitai_token": False}

    def test_civitai_token_is_a_query_param(self):
        url, headers, info = build_authenticated_download_request(
            self.CIVITAI_URL, civitai_token="civ_abc"
        )
        assert "token=civ_abc" in url
        assert headers == {}
        assert info == {"used_hf_token": False, "used_civitai_token": True}

    def test_an_hf_token_is_never_sent_to_civitai(self):
        url, headers, info = build_authenticated_download_request(
            self.CIVITAI_URL, token="hf_leaked"
        )
        assert "hf_leaked" not in url
        assert "hf_leaked" not in str(headers)
        assert info["used_civitai_token"] is False

    def test_a_civitai_token_is_never_sent_to_huggingface(self):
        url, headers, info = build_authenticated_download_request(
            self.HF_URL, token="civ_leaked"
        )
        assert "civ_leaked" not in str(headers)
        assert info["used_hf_token"] is False

    def test_an_explicit_token_wins_over_the_stored_one(self):
        _, headers, _ = build_authenticated_download_request(
            self.HF_URL, token="hf_explicit", hf_token="hf_stored"
        )
        assert headers["Authorization"] == "Bearer hf_explicit"

    def test_an_unknown_host_gets_no_credentials(self):
        url, headers, info = build_authenticated_download_request(
            "https://example.com/model.bin",
            hf_token="hf_abc",
            civitai_token="civ_abc",
        )
        assert headers == {}
        assert "token=" not in url
        assert info == {"used_hf_token": False, "used_civitai_token": False}

    def test_an_empty_url_is_a_named_error(self):
        with pytest.raises(ValueError):
            build_authenticated_download_request("")
