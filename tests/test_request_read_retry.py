from contextlib import contextmanager
import unittest
from unittest.mock import patch

from sqlalchemy.exc import OperationalError
import tests.test_site as base
from app.main import database_failure, retry_requests_read


class DriverFailure(Exception):
    def __init__(self, message, sqlstate=None):
        super().__init__(message)
        self.sqlstate = sqlstate


def error(message, state=None, invalidated=False):
    return OperationalError(None, None, DriverFailure(message, state), connection_invalidated=invalidated)


class RequestReadRetryTests(unittest.TestCase):
    def test_retry_uses_fresh_read_after_transient_failure(self):
        failure = error('server closed the connection unexpectedly', '08006', True)
        replies = iter([failure, {'items': []}])
        calls = []

        @retry_requests_read
        def read():
            calls.append('read')
            result = next(replies)
            if isinstance(result, Exception):
                raise result
            return result

        with patch('app.main.sleep') as pause:
            self.assertEqual(read(), {'items': []})
        pause.assert_called_once_with(0.25)
        self.assertEqual(calls, ['read', 'read'])

    def test_read_retries_have_a_fixed_limit(self):
        @retry_requests_read
        def read():
            raise error('connection timed out')

        with patch('app.main.sleep') as pause, self.assertRaises(OperationalError):
            read()
        self.assertEqual([call.args[0] for call in pause.call_args_list], [0.25, 0.75, 5, 15])

    def test_authentication_is_not_retried_and_raw_diagnostic_is_not_returned(self):
        failure = error('password authentication failed for user sensitive-name', '28P01')
        self.assertEqual(database_failure(failure), ('28P01', 'authentication'))

        @retry_requests_read
        def read():
            raise failure

        with patch('app.main.sleep') as pause, self.assertRaises(OperationalError):
            read()
        pause.assert_not_called()



class RequestReadRouteTests(base.SiteTests):
    def test_requests_route_recovers_without_repeating_a_write(self):
        from app.main import unit
        attempts = []

        @contextmanager
        def intermittent_unit(write=False):
            attempts.append(write)
            if len(attempts) == 1:
                raise error('connection timed out')
            with unit(write) as session:
                yield session

        with patch('app.main.unit', intermittent_unit), patch('app.main.sleep'):
            response = self.client.get('/api/requests', params={'paginated': True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['items'], [])
        self.assertEqual(attempts, [False, False])


def load_tests(loader, tests, pattern):
    return unittest.TestSuite([
        loader.loadTestsFromTestCase(RequestReadRetryTests),
        RequestReadRouteTests('test_requests_route_recovers_without_repeating_a_write'),
    ])

def tearDownModule():
    base.tearDownModule()
