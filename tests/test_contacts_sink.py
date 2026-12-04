from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from hotglue_singer_sdk.exceptions import FatalAPIError

from target_squarespace.sinks import ContactsSink


def _response(body):
    return SimpleNamespace(ok=True, status_code=200, json=Mock(return_value=body))


def _sink(query_pages, duplicate=True):
    sink = ContactsSink.__new__(ContactsSink)
    sink.logger = Mock()
    calls = []

    def request_api(method, endpoint=None, request_data=None, headers=None):
        calls.append((method, endpoint, request_data))
        if method == "POST" and endpoint is None:
            if duplicate:
                raise FatalAPIError("DUPLICATE_USER_CONFLICT")
            return _response({"contact": {"id": "created"}})
        if method == "PATCH" and endpoint == "/contacts/deleted":
            raise FatalAPIError("Contact not found")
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


def test_duplicate_patch_omits_create_defaults_that_post_sends():
    sink, calls = _sink([{"contacts": [_contact("match", "ada@example.com")],
                          "pagination": {"hasNextPage": False}}])
    sink._config = {"unified_schema": True}
    record = sink.preprocess_record({"email": "ada@example.com", "unsubscribed": True}, {})
    sink.upsert_record(record, {})
    assert calls[0][2] == {"firstName": "", "lastName": "", "locale": "en-US",
                           "primaryEmail": {"email": "ada@example.com", "acceptsMarketing": False}}
    assert calls[-1] == ("PATCH", "/contacts/match",
                         {"primaryEmail": {"email": "ada@example.com", "acceptsMarketing": False}})


def test_recreating_a_deleted_contact_is_not_reported_as_an_update():
    sink, calls = _sink([], duplicate=False)
    result = sink.upsert_record({"_squarespace_id": "deleted", "primaryEmail": {"email": "ada@example.com"}}, {})
    assert result == ("created", True, {})


def test_explicit_empty_name_is_sent_on_update():
    sink, calls = _sink([{"contacts": [_contact("match", "ada@example.com")],
                          "pagination": {"hasNextPage": False}}])
    sink._config = {"unified_schema": True}
    record = sink.preprocess_record({"email": "ada@example.com", "first_name": ""}, {})
    sink.upsert_record(record, {})
    assert calls[-1] == ("PATCH", "/contacts/match",
                         {"firstName": "", "primaryEmail": {"email": "ada@example.com"}})


def test_duplicate_identified_only_by_subtype_is_updated():
    sink, calls = _sink([{"contacts": [_contact("match", "ada@example.com")],
                          "pagination": {"hasNextPage": False}}])
    sink.endpoint = "/contacts"
    conflict = SimpleNamespace(
        status_code=409, reason="Conflict", text="{}",
        json=Mock(return_value={"type": "INVALID_REQUEST_ERROR",
                                "subtype": "DUPLICATE_USER_CONFLICT", "message": "Conflict"}),
    )
    patch = sink.request_api

    def request_api(method, endpoint=None, request_data=None, headers=None):
        if method == "POST" and endpoint is None:
            calls.append((method, endpoint, request_data))
            sink.validate_response(conflict)
        return patch(method, endpoint=endpoint, request_data=request_data, headers=headers)

    sink.request_api = request_api
    record = {"primaryEmail": {"email": "ada@example.com"}}
    assert sink.upsert_record(dict(record), {}) == ("match", True, {"is_updated": True})
    assert calls[-1] == ("PATCH", "/contacts/match", record)
