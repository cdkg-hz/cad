import os
from pathlib import Path
import runpy
import tempfile
import time
import unittest
from unittest.mock import patch

from app import create_app
from werkzeug.test import Client


class FixedAccountTest(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.account = ('operator', 'test-account-password')
        self.app = create_app(self.data, synchronous=True, login_credentials=self.account)
        self.client = self.app.test_client()

    def login(self, password=None):
        username, correct_password = self.account
        return self.client.post('/login', data={
            'username': username,
            'password': correct_password if password is None else password,
        })

    def test_health_and_login_form_are_available_without_an_account_session(self):
        health = self.client.get('/api/health')
        self.assertEqual(health.status_code, 200)
        self.assertEqual(health.json['app'], 'fold-desk')
        self.assertTrue(health.json['login_required'])
        with self.client.get('/login') as page:
            self.assertEqual(page.status_code, 200)
            self.assertIn(b'autocomplete="current-password"', page.data)
            self.assertTrue(page.cache_control.no_store)

    def test_order_apis_downloads_and_internal_assets_require_login(self):
        for path in ('/api/jobs', '/api/rules', '/api/jobs/example/handoff'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 401)
                self.assertEqual(response.json['error'], '请先登录。')
        self.assertEqual(self.client.post('/api/jobs').status_code, 401)
        for path in ('/', '/static/index.html', '/static/experience-data.js'):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 302)
                self.assertEqual(response.location, '/login')

    def test_login_failure_session_and_logout(self):
        wrong = self.login(password='incorrect')
        self.assertEqual(wrong.status_code, 401)
        self.assertIn('账号或密码错误'.encode(), wrong.data)
        self.assertEqual(self.client.get('/api/jobs').status_code, 401)

        signed_in = self.login()
        self.assertEqual(signed_in.status_code, 303)
        self.assertEqual(signed_in.location, '/')
        self.assertIn('HttpOnly', signed_in.headers['Set-Cookie'])
        self.assertIn('SameSite=Lax', signed_in.headers['Set-Cookie'])
        with self.client.get('/') as home:
            self.assertEqual(home.status_code, 200)
            self.assertTrue(home.cache_control.no_store)
        self.assertEqual(self.client.get('/api/jobs').status_code, 200)
        self.assertEqual(self.client.get('/logout').status_code, 405)

        signed_out = self.client.post('/logout')
        self.assertEqual(signed_out.status_code, 303)
        self.assertEqual(signed_out.location, '/login')
        self.assertEqual(self.client.get('/api/jobs').status_code, 401)

    def test_browser_download_without_session_redirects_to_login(self):
        response = self.client.get('/api/jobs/example/handoff', headers={'Sec-Fetch-Mode': 'navigate'})
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response.location, '/login')

    def test_browser_can_stay_signed_in_to_two_ports_on_the_same_host(self):
        second = create_app(self.data / 'second', synchronous=True, login_credentials=self.account)
        instances = {'127.0.0.1:8765': self.app, '127.0.0.1:8876': second}
        first_url, second_url = (f'http://{host}' for host in instances)

        def by_port(environ, start_response):
            return instances[environ['HTTP_HOST']](environ, start_response)

        browser = Client(by_port)
        credentials = dict(zip(('username', 'password'), self.account))
        for url in (first_url, second_url):
            self.assertEqual(browser.post('/login', data=credentials, base_url=url).status_code, 303)
        self.assertEqual(browser.get('/api/jobs', base_url=first_url).status_code, 200)
        self.assertEqual(browser.get('/api/jobs', base_url=second_url).status_code, 200)
        browser.post('/logout', base_url=second_url)
        self.assertEqual(browser.get('/api/jobs', base_url=second_url).status_code, 401)
        self.assertEqual(browser.get('/api/jobs', base_url=first_url).status_code, 200)

    def test_session_expires_without_refresh_and_does_not_survive_restart(self):
        started = int(time.time())
        clock = 'itsdangerous.timed.TimestampSigner.get_timestamp'
        with patch(clock, return_value=started):
            self.assertEqual(self.login().status_code, 303)
        with self.app.test_request_context():
            cookie_name = self.app.session_interface.get_cookie_name(self.app)
        cookie = self.client.get_cookie(cookie_name)
        with patch(clock, return_value=started + 11 * 60 * 60):
            response = self.client.get('/api/jobs')
            self.assertEqual(response.status_code, 200)
            self.assertNotIn('Set-Cookie', response.headers)
        with patch(clock, return_value=started + 12 * 60 * 60 + 1):
            self.assertEqual(self.client.get('/api/jobs').status_code, 401)

        reloaded = create_app(self.data, synchronous=True, login_credentials=self.account)
        restarted_client = reloaded.test_client()
        restarted_client.set_cookie(cookie.key, cookie.value)
        self.assertEqual(restarted_client.get('/api/jobs').status_code, 401)

    def test_existing_origin_check_applies_to_login(self):
        response = self.client.post('/login', data={
            'username': self.account[0],
            'password': self.account[1],
        }, headers={'Origin': 'https://example.test'})
        self.assertEqual(response.status_code, 403)
        self.assertEqual(self.client.get('/api/jobs').status_code, 401)


class WorkbenchLoginStartupTest(unittest.TestCase):
    def test_missing_password_stops_startup_before_opening_workbench_data(self):
        with tempfile.TemporaryDirectory() as folder:
            data = Path(folder) / 'data'
            with (
                patch.dict(os.environ, {'FOLD_DESK_PASSWORD': '', 'FOLD_DESK_DATA': str(data)}),
                patch('waitress.serve') as serve,
            ):
                with self.assertRaisesRegex(SystemExit, 'FOLD_DESK_PASSWORD'):
                    runpy.run_path(str(Path(__file__).with_name('app.py')), run_name='__main__')
            serve.assert_not_called()
            self.assertFalse(data.exists())
