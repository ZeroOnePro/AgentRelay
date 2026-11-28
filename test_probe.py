import unittest
from probe import retryable_connection_error


class ProbeTest(unittest.TestCase):
    def test_transient_nested_exception_group(self):
        kinds=(ConnectionRefusedError,TimeoutError)
        group=ExceptionGroup('transport',[ConnectionRefusedError(),ExceptionGroup('nested',[TimeoutError()])])
        self.assertTrue(retryable_connection_error(group,kinds))

    def test_mixed_or_protocol_failure_is_not_transient(self):
        kinds=(ConnectionRefusedError,TimeoutError)
        self.assertFalse(retryable_connection_error(ExceptionGroup('mixed',[ConnectionRefusedError(),AssertionError('missing tool')]),kinds))
        self.assertFalse(retryable_connection_error(ValueError('invalid response'),kinds))
        self.assertFalse(retryable_connection_error(SyntaxError('bad code'),kinds))


if __name__=='__main__':
    unittest.main()
