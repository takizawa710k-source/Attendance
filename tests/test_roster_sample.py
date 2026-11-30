import unittest

from app import SAMPLE_XLSX_PATH, read_xlsx_rows, rows_to_students


class RosterSampleTest(unittest.TestCase):
    def test_downloadable_sample_is_accepted_by_importer(self):
        rows = read_xlsx_rows(SAMPLE_XLSX_PATH.read_bytes())
        students = rows_to_students(rows)
        self.assertEqual(len(students), 2)
        self.assertEqual(students[0]['student_id'], '000001')
        self.assertEqual(students[0]['name'], 'サンプル 太郎')
        self.assertEqual(students[1]['photo'], '000002.jpg')
