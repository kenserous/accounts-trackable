import unittest
from unittest.mock import Mock, patch

from google.auth.exceptions import RefreshError
from requests import Timeout

from trackable.errors import ExpiredHistory, InvalidPageToken, ServiceError
from trackable.gmail import Gmail


def response(status, data=None):
    result = Mock(status_code=status)
    result.json.return_value = data
    return result


class GmailTests(unittest.TestCase):
    def setUp(self):
        # No authenticated session, network access or real retry delays in these tests.
        self.session = Mock(spec=["get"])
        self.gmail = Gmail(self.session)
        self.sleep = self.enterContext(patch("trackable.gmail.time.sleep"))

    def test_metadata_only_requests_with_minimal_fields(self):
        self.session.get.side_effect = [
            response(200, {"emailAddress": "demo@example.org", "historyId": "42"}),
            response(200, {"messages": [{"id": "a"}], "nextPageToken": "next"}),
            response(200, {"id": "a", "internalDate": "1"}),
        ]
        self.assertEqual(self.gmail.profile(), ("demo@example.org", "42"))
        self.assertEqual(self.gmail.list_page("start", 10), (["a"], "next"))
        self.assertEqual(self.gmail.get_message("a"), {"id": "a", "internalDate": "1"})
        profile, listing, message = self.session.get.call_args_list
        self.assertEqual(profile.kwargs["params"], {"fields": "emailAddress,historyId"})
        self.assertEqual(listing.kwargs["params"], {
            "fields": "messages(id),nextPageToken", "maxResults": 10, "pageToken": "start",
        })
        self.assertEqual(message.kwargs["params"], {
            "format": "metadata", "metadataHeaders": "From",
            "fields": "id,internalDate,payload(headers)",
        })
        for request in (profile, listing, message):
            self.assertFalse(request.kwargs["allow_redirects"])
            self.assertGreater(request.kwargs["timeout"], 0)

    def test_transient_failures_retry_then_succeed(self):
        self.session.get.side_effect = [
            Timeout("private details"), response(429), response(503), response(200, {}),
        ]
        self.assertEqual(self.gmail.list_page(None, 10), ([], None))
        self.assertEqual(self.sleep.call_count, 3)

    def test_history_requests_only_new_ids_and_deduplicates_each_page(self):
        self.session.get.return_value = response(200, {
            "history": [
                {"messagesAdded": [{"message": {"id": "a"}}]},
                {"messagesAdded": [{"message": {"id": "a"}}, {"message": {"id": "b"}}]},
            ],
            "historyId": "900", "nextPageToken": "next",
        })
        self.assertEqual(self.gmail.history_page("101", "page", 5), (["a", "b"], "next", "900"))
        self.assertEqual(self.session.get.call_args.kwargs["params"], {
            "historyTypes": "messageAdded", "startHistoryId": "101", "pageToken": "page",
            "maxResults": 5, "fields": "history(messagesAdded(message(id))),nextPageToken,historyId",
        })

    def test_history_requires_cursor_and_distinguishes_empty_from_expired(self):
        self.session.get.side_effect = [response(200, {"historyId": "200"}), response(200, {}), response(404)]
        self.assertEqual(self.gmail.history_page("101", None, 5), ([], None, "200"))
        with self.assertRaises(ServiceError):
            self.gmail.history_page("101", None, 5)
        with self.assertRaises(ExpiredHistory):
            self.gmail.history_page("101", None, 5)

    def test_outage_exhausts_retries_without_leaking_exception(self):
        self.session.get.side_effect = Timeout("private details")
        with self.assertRaises(ServiceError) as error:
            self.gmail.profile()
        self.assertNotIn("private details", str(error.exception))
        self.assertEqual(self.session.get.call_count, 4)
        self.assertEqual(self.sleep.call_count, 3)

    def test_expired_access_requests_reconnection_immediately(self):
        self.session.get.side_effect = [RefreshError("private details"), response(401)]
        for _ in range(2):
            with self.assertRaisesRegex(ServiceError, "trackable connect") as error:
                self.gmail.profile()
            self.assertNotIn("private details", str(error.exception))
        self.sleep.assert_not_called()

    def test_deleted_message_and_invalid_saved_token_are_distinct(self):
        self.session.get.side_effect = [response(404), response(400), response(400)]
        self.assertIsNone(self.gmail.get_message("gone"))
        with self.assertRaises(InvalidPageToken):
            self.gmail.list_page("stale", 5)
        # A bad initial request has no checkpoint to recover.
        with self.assertRaises(ServiceError) as error:
            self.gmail.list_page(None, 5)
        self.assertNotIsInstance(error.exception, InvalidPageToken)
        self.sleep.assert_not_called()

    def test_bad_responses_cannot_supply_untrusted_metadata(self):
        invalid_json = response(200)
        invalid_json.json.side_effect = ValueError("private details")
        for operation, args, reply in (
            (self.gmail.profile, (), invalid_json),
            (self.gmail.profile, (), response(200, {"historyId": "1"})),
            (self.gmail.list_page, (None, 1), response(200, {"messages": [{}]})),
            (self.gmail.get_message, ("a",), response(200, {"id": "b"})),
            (self.gmail.profile, (), response(403, {"error": "private details"})),
        ):
            with self.subTest(operation=operation.__name__, status=reply.status_code):
                self.session.get.return_value = reply
                with self.assertRaises(ServiceError) as error:
                    operation(*args)
                self.assertNotIn("private details", str(error.exception))
        self.sleep.assert_not_called()
