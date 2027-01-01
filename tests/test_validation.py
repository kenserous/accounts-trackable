import unittest

from trackable.pipelines.validation import validate_message


class ValidationTests(unittest.TestCase):
    def test_only_id_normalised_domain_and_timestamp_survive(self):
        message = {
            "id": "abc123",
            "internalDate": "1767225600000",
            "snippet": "private text",
            "payload": {"headers": [
                {"name": "Subject", "value": "private code"},
                {"name": "fRoM", "value": "Alerts <private@Login.Example.org>"},
            ]},
        }
        self.assertEqual(
            validate_message(message), ("abc123", "login.example.org", 1767225600000)
        )

    def test_missing_or_invalid_sender_keeps_message(self):
        for payload in ({}, {"headers": []}, {"headers": [
            {"name": "From", "value": "no-address"}
        ]}):
            with self.subTest(payload=payload):
                message = {"id": "a", "internalDate": "0", "payload": payload}
                self.assertEqual(validate_message(message), ("a", None, 0))

    def test_invalid_required_fields_are_rejected(self):
        for record in (
            {"id": "a"}, {"internalDate": "1"},
            {"id": " ", "internalDate": "1"},
            {"id": None, "internalDate": "1"},
            {"id": "a", "internalDate": "-1"},
            {"id": "a", "internalDate": "1.5"},
            {"id": "a", "internalDate": str(2**63)},
        ):
            with self.subTest(record=record):
                self.assertIsNone(validate_message(record))
