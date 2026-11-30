import http.client
import re
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote
from unittest.mock import patch

import app
import schools
from gmail_report import get_settings, save_settings


class SchoolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = (app.DATA_DIR, app.SECRET, app.TEACHER_PASSWORD, app.IS_RAILWAY, app.SCHOOL_ADMIN_PASSWORD)
        app.DATA_DIR = Path(self.tmp.name)
        app.IS_RAILWAY = True
        app.TEACHER_PASSWORD = 'legacy-password'
        app.SCHOOL_ADMIN_PASSWORD = 'separate-admin-password'
        schools.registry(app.DATA_DIR).close()
        app.init_db()
        app.SECRET = app.load_secret()
        schools.create(app.DATA_DIR, 'new-school', '新しい学校', 'school-password-123')
        marker = app.CURRENT_SCHOOL.set('new-school')
        try:
            app.init_db()
            app.load_tenant_secret()
        finally:
            app.CURRENT_SCHOOL.reset(marker)
        with app.db() as conn:
            conn.execute("INSERT INTO students(student_id,name,class_name,class_slug) VALUES('001','旧校学生','A','A')")
        marker = app.CURRENT_SCHOOL.set('new-school')
        try:
            with app.db() as conn:
                conn.execute("INSERT INTO students(student_id,name,class_name,class_slug) VALUES('001','新校学生','B','B')")
                save_settings(conn, ['08:30'], ['new@example.org'])
        finally:
            app.CURRENT_SCHOOL.reset(marker)
        self.server = ThreadingHTTPServer(('127.0.0.1', 0), app.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        app.DATA_DIR, app.SECRET, app.TEACHER_PASSWORD, app.IS_RAILWAY, app.SCHOOL_ADMIN_PASSWORD = self.old
        self.tmp.cleanup()

    def request(self, method, path, body=None, headers=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.server.server_port)
        conn.request(method, path, body=body, headers=headers or {})
        result = conn.getresponse()
        output = (result.status, dict(result.getheaders()), result.read().decode('utf-8', 'replace'))
        conn.close()
        return output

    def test_school_login_and_roster_are_isolated(self):
        status, headers, _ = self.request('POST', '/s/new-school/teacher/login',
                                          'password=school-password-123',
                                          {'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(status, 303)
        self.assertEqual(headers['Location'], '/s/new-school/teacher')
        self.assertIn('Path=/s/new-school', headers['Set-Cookie'])
        cookie = headers['Set-Cookie'].split(';')[0]
        status, _, html = self.request('GET', '/s/new-school/teacher', headers={'Cookie': cookie})
        self.assertEqual(status, 200)
        self.assertIn('新しい学校', html)
        status, _, _ = self.request('GET', '/api/daily-status', headers={'Cookie': cookie})
        self.assertEqual(status, 401)
        status, _, body = self.request('GET', '/s/new-school/api/daily-status', headers={'Cookie': cookie})
        self.assertEqual(status, 200)
        self.assertIn('新校学生', body)
        self.assertNotIn('旧校学生', body)
        status, _, body = self.request('GET', '/s/new-school/admin/reports', headers={'Cookie': cookie})
        self.assertEqual(status, 200)
        self.assertIn('new@example.org', body)
        self.assertNotIn('旧校学生', body)

    def test_qr_and_school_urls_are_distinct(self):
        legacy = app.daily_qr_token('2026-11-30')
        marker = app.CURRENT_SCHOOL.set('new-school')
        try:
            self.assertNotEqual(legacy, app.daily_qr_token('2026-11-30'))
        finally:
            app.CURRENT_SCHOOL.reset(marker)
        status, _, body = self.request('GET', '/s/new-school/teacher')
        self.assertEqual(status, 200)
        self.assertIn("action='/s/new-school/teacher/login'", body)
        status, _, _ = self.request('GET', '/s/unknown/teacher')
        self.assertEqual(status, 404)

    def test_admin_creates_school_and_restricts_other_schools(self):
        status, _, _ = self.request('POST', '/admin/schools/create', 'code=third-school')
        self.assertEqual(status, 303)
        status, headers, _ = self.request('POST', '/admin/schools/login',
                                          'password=separate-admin-password',
                                          {'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(status, 303)
        cookie = headers['Set-Cookie'].split(';')[0]
        status, _, page = self.request('GET', '/admin/schools', headers={'Cookie': cookie})
        self.assertEqual(status, 200)
        csrf = re.search(r"name='csrf' value='([^']+)'", page).group(1)
        body = 'name=' + quote('第三の学校') + '&code=third-school&password=third-password-123&csrf=' + quote(csrf)
        with patch.object(app, 'start_school_reporter'):
            status, headers, _ = self.request('POST', '/admin/schools/create', body,
                                               {'Cookie': cookie, 'Content-Type': 'application/x-www-form-urlencoded'})
        self.assertEqual(status, 303)
        self.assertEqual(headers['Location'], '/admin/schools?created=1')
        self.assertTrue((app.DATA_DIR/'schools'/'third-school'/'attendance.db').exists())
        status, _, _ = self.request('GET', '/s/new-school/admin/schools', headers={'Cookie': cookie})
        self.assertEqual(status, 404)


if __name__ == '__main__':
    unittest.main()
