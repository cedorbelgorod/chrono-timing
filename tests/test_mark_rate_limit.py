# -*- coding: utf-8 -*-
"""Ограничение частоты судейских отметок."""
import unittest

from tests import support  # noqa: F401 — тестовое окружение до импорта приложения
from chrono.views.manual import MARK_RATE_LIMIT, _allow_marks, reset_mark_limits


class MarkRateLimitTest(unittest.TestCase):
    def setUp(self):
        reset_mark_limits()

    def tearDown(self):
        reset_mark_limits()

    def test_limit_is_ten_per_second(self):
        self.assertEqual(MARK_RATE_LIMIT, 10)
        for _ in range(MARK_RATE_LIMIT):
            self.assertTrue(_allow_marks(('judge', 1), 1))
        self.assertFalse(_allow_marks(('judge', 1), 1))

    def test_mass_input_counts_each_number(self):
        self.assertTrue(_allow_marks(('judge', 2), 10))
        self.assertFalse(_allow_marks(('judge', 2), 1))

    def test_other_judge_has_own_limit(self):
        self.assertTrue(_allow_marks(('judge', 3), 10))
        self.assertTrue(_allow_marks(('judge', 4), 10))


if __name__ == '__main__':
    unittest.main()
