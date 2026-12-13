# -*- coding: utf-8 -*-
"""T1: изоляция прогонов — каждый процесс pytest получает свой каталог данных.

Проверяются атрибуты tests.support, без запуска приложения на реальных данных:
    * TMPROOT — уникальный подкаталог, а не общий .tests-data;
    * каталог лежит внутри проекта (или в CHRONO_TEST_TMP), существует и writable;
    * CHRONO_DB и остальные пути указывают внутрь TMPROOT;
    * atexit-очистка зарегистрирована и удаляет только свой каталог.
"""
import atexit
import os
import shutil
import unittest
import uuid

from tests import support


class SupportIsolationTest(unittest.TestCase):

    def _probe_dir(self, name):
        path = os.path.join(support._TMP_PARENT, name)
        os.makedirs(path)
        self.addCleanup(shutil.rmtree, path, True)
        return path

    def test_tmp_root_is_unique_per_process(self):
        fixed = os.path.join(support.BASE, '.tests-data')
        self.assertNotEqual(os.path.normcase(os.path.abspath(support.TMPROOT)),
                            os.path.normcase(os.path.abspath(fixed)))
        name = os.path.basename(support.TMPROOT)
        self.assertTrue(name.startswith(support.TMP_PREFIX), name)
        self.assertIn(str(os.getpid()), name)
        self.assertIn(support.TMP_ID, name)
        self.assertGreater(len(support.TMP_ID), 8)

    def test_tmp_root_inside_project(self):
        expected_parent = os.path.abspath(
            os.environ.get('CHRONO_TEST_TMP') or os.path.join(support.BASE, '.tests-data'))
        self.assertEqual(os.path.normcase(os.path.dirname(support.TMPROOT)),
                         os.path.normcase(expected_parent))
        if not os.environ.get('CHRONO_TEST_TMP'):
            common = os.path.commonpath([support.BASE, support.TMPROOT])
            self.assertEqual(os.path.normcase(common), os.path.normcase(support.BASE))

    def test_tmp_root_exists_and_writable(self):
        self.assertTrue(os.path.isdir(support.TMPROOT))
        probe = os.path.join(support.TMPROOT, '.write-probe-' + uuid.uuid4().hex)
        with open(probe, 'w', encoding='utf-8') as fh:
            fh.write('ok')
        self.assertTrue(os.path.isfile(probe))
        os.remove(probe)

    def test_env_paths_point_inside_tmp_root(self):
        for var in ('CHRONO_DB', 'CHRONO_LOG_DIR', 'CHRONO_CERT_DIR', 'CHRONO_REGISTRY'):
            value = os.environ.get(var)
            self.assertTrue(value, var)
            common = os.path.commonpath([support.TMPROOT, os.path.abspath(value)])
            self.assertEqual(os.path.normcase(common),
                             os.path.normcase(os.path.abspath(support.TMPROOT)), var)

    def test_cleanup_is_registered_for_own_dir(self):
        self.assertTrue(callable(support._cleanup_tmp_root))
        self.assertTrue(support._is_own_tmp_root(support.TMPROOT))
        # atexit в CPython >= 3.9 умеет сообщать число колбэков
        if hasattr(atexit, '_ncallbacks'):
            self.assertGreaterEqual(atexit._ncallbacks(), 1)

    def test_cleanup_removes_only_its_own_run_dir(self):
        own = self._probe_dir('%s%s-%s' % (support.TMP_PREFIX, os.getpid(), uuid.uuid4().hex[:12]))
        sibling = self._probe_dir('%s%s-%s' % (support.TMP_PREFIX, os.getpid() + 1, uuid.uuid4().hex[:12]))
        self.assertTrue(support._cleanup_tmp_root(own))
        self.assertFalse(os.path.exists(own))
        # каталог «другого прогона» не тронут
        self.assertTrue(os.path.isdir(sibling))

    def test_cleanup_refuses_foreign_dir(self):
        foreign = self._probe_dir('foreign-' + uuid.uuid4().hex[:12])
        self.assertFalse(support._is_own_tmp_root(foreign))
        self.assertFalse(support._cleanup_tmp_root(foreign))
        self.assertTrue(os.path.isdir(foreign))
        # корень .tests-data целиком тоже не подлежит удалению
        self.assertFalse(support._cleanup_tmp_root(support._TMP_PARENT))


if __name__ == '__main__':
    unittest.main()
