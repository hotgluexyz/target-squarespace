from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from hotglue_singer_sdk.exceptions import FatalAPIError

from target_squarespace.sinks import ContactsSink


def _response(body):
    return SimpleNamespace(ok=True, status_code=200, json=Mock(return_value=body))


def _sink(query_pages):
    sink = ContactsSink.__new__(ContactsSink)
    sink.logger = Mock()
    calls = []

    def request_api(method, endpoint=None, request_data=None, headers=None):
        calls.append((method, endpoint, request_data))
        if method == "POST" and endpoint is None:
            raise FatalAPIError("DUPLICATE_USER_CONFLICT")
        if endpoint == "/contacts/query":
            return _response(query_pages.pop(0))
        return _response({"contact": {"id": endpoint.rsplit("/", 1)[-1]}})

    sink.request_api = request_api
    return sink, calls


def _contact(contact_id, email):
    return {"id": contact_id, "primaryEmail": {"email": email}}


def test_duplicate_contact_is_matched_by_email_across_pages_and_updated():
    sink, calls = _sink([
        {"contacts": [_contact("other", "ada.l@example.com")],
         "pagination": {"hasNextPage": True, "nextPageCursor": "c1"}},
        {"contacts": [_contact("match", "Ada@Example.com")], "pagination": {"hasNextPage": False}},
    ])
    record = {"firstName": "Ada", "primaryEmail": {"email": "ada@example.com", "acceptsMarketing": False}}
    assert sink.upsert_record(dict(record), {}) == ("match", True, {"is_updated": True})
    assert calls[2] == ("POST", "/contacts/query", {"searchString": "ada@example.com", "pageSize": 1000, "cursor": "c1"})
    assert calls[-1] == ("PATCH", "/contacts/match", record)


@pytest.mark.parametrize("contacts", [[], [_contact("a", "ada@example.com"), _contact("b", "ADA@example.com")]])
def test_duplicate_contact_without_a_unique_email_match_fails(contacts):
    sink, calls = _sink([{"contacts": contacts, "pagination": {"hasNextPage": False}}])
    with pytest.raises(FatalAPIError, match="matched uniquely"):
        sink.upsert_record({"primaryEmail": {"email": "ada@example.com"}}, {})
    assert not any(method == "PATCH" for method, *_ in calls)
