"""2.47.0: the suites of the manual bank tools switch off the closing of a request at its approval.

They approve a request after a statement has already posted its debit and then test what an accountant does with
the pair (link, match, recheck, close paid). Since 2.47.0 a sure pair is closed at the approval itself
(app/request_auto_close.py, covered by tests/test_request_auto_close.py); here it is switched off so that the manual
tools stay tested for the pairs the approval leaves to a person.
"""
from unittest import mock


def manual_tools_only(test):
    patcher = mock.patch('app.request_auto_close.auto_close_by_statement', return_value=None)
    patcher.start()
    test.addCleanup(patcher.stop)
