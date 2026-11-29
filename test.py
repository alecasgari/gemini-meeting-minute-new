import datetime as dt
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
os.chdir(ROOT)
os.environ['SECRET_KEY'] = 'test-secret-key'
os.environ['ALLOW_REGISTRATION'] = 'true'
os.environ['SESSION_COOKIE_SECURE'] = 'false'
_db = tempfile.NamedTemporaryFile(prefix='minutes-test-', suffix='.db', delete=False)
_db.close()
os.environ['MEETING_DB_PATH'] = _db.name

from PIL import Image

import app as app_module
from app import Meeting, User, app, db, ensure_action_item_ids


def csrf_from(html):
    match = re.search(r'name="csrf_token"[^>]*value="([^"]+)"', html)
    if not match:
        match = re.search(r'name="csrf-token" content="([^"]+)"', html)
    if not match:
        raise AssertionError('csrf token missing')
    return match.group(1)


def png_bytes():
    buf = io.BytesIO()
    Image.new('RGB', (8, 8), 'red').save(buf, format='PNG')
    buf.seek(0)
    return buf


class SmokeTests(unittest.TestCase):
    def setUp(self):
        app.config['TESTING'] = True
        app_module._LOGIN_ATTEMPTS.clear()
        self.client = app.test_client()
        with app.app_context():
            db.drop_all()
            db.create_all()

    def _register_and_login(self, username='owner', password='correct-horse'):
        page = self.client.get('/register')
        self.assertEqual(page.status_code, 200)
        token = csrf_from(page.get_data(as_text=True))
        created = self.client.post('/register', data={
            'csrf_token': token,
            'username': username,
            'password': password,
            'confirm_password': password,
        }, follow_redirects=True)
        self.assertIn(b'name="password"', created.data)
        page = self.client.get('/login')
        token = csrf_from(page.get_data(as_text=True))
        logged = self.client.post('/login', data={
            'csrf_token': token,
            'username': username,
            'password': password,
        }, follow_redirects=True)
        self.assertEqual(logged.status_code, 200)
        self.assertIn(b'owner', logged.data)
        return logged

    def _meeting_form(self, path, **extra):
        page = self.client.get(path)
        self.assertEqual(page.status_code, 200)
        html = page.get_data(as_text=True)
        data = {
            'csrf_token': csrf_from(html),
            'title': extra.get('title', 'جلسه هیئت'),
            'meeting_date': '2026-11-01',
            'company': extra.get('company', 'Tina ERP'),
            'attendees-0': 'علی',
            'agenda_items-0': 'بودجه',
            'minutes': extra.get('minutes', 'متن جلسه'),
            'action_items-0-id': extra.get('action_id', ''),
            'action_items-0-description': 'پیگیری قرارداد',
            'action_items-0-assigned_to': 'علی',
            'action_items-0-deadline': '2026-10-01',
        }
        if extra.get('company') == 'Other':
            data['company_other_name'] = extra.get('company_other_name', 'شرکت نمونه')
        if 'logo' in extra:
            data['company_logo'] = (extra['logo'], 'logo.png')
        return self.client.post(path, data=data, follow_redirects=True)

    def test_registration_closed_and_existing_user_can_login(self):
        self._register_and_login()
        os.environ['ALLOW_REGISTRATION'] = 'false'
        try:
            closed = self.client.get('/register', follow_redirects=False)
            self.assertEqual(closed.status_code, 302)
            self.assertIn('/login', closed.headers['Location'])
            home = self.client.get('/')
            token = csrf_from(home.get_data(as_text=True))
            self.client.post('/logout', data={'csrf_token': token})
            page = self.client.get('/login')
            token = csrf_from(page.get_data(as_text=True))
            logged = self.client.post('/login?next=https://evil.example/phish', data={
                'csrf_token': token,
                'username': 'owner',
                'password': 'correct-horse',
            }, follow_redirects=False)
            self.assertEqual(logged.status_code, 302)
            self.assertNotIn('evil.example', logged.headers['Location'])
            self.assertTrue(logged.headers['Location'].endswith('/') or '/index' not in logged.headers['Location'])
        finally:
            os.environ['ALLOW_REGISTRATION'] = 'true'

    def test_create_edit_preserves_done_and_print_and_font(self):
        self._register_and_login()
        created = self._meeting_form('/meeting/new', minutes='<script>alert(1)</script>')
        self.assertEqual(created.status_code, 200)
        with app.app_context():
            meeting = Meeting.query.one()
            meeting_id = meeting.id
            items = json.loads(meeting.action_items)
            action_id = items[0]['id']
            self.assertTrue(action_id)
            self.assertFalse(items[0]['is_done'])
            self.assertEqual(meeting.company, 'Tina ERP')
        detail = self.client.get(f'/meeting/{meeting_id}')
        body = detail.get_data(as_text=True)
        self.assertNotIn('<script>alert(1)</script>', body)
        self.assertIn('&lt;script&gt;', body)
        token = csrf_from(body)
        toggled = self.client.post(
            f'/meeting/{meeting_id}/action/0/toggle_done',
            data='{}',
            headers={'Content-Type': 'application/json', 'X-CSRFToken': token},
        )
        self.assertEqual(toggled.status_code, 200)
        self.assertTrue(toggled.get_json()['is_done'])
        edited = self._meeting_form(
            f'/meeting/{meeting_id}/edit',
            title='جلسه ویرایش‌شده',
            action_id=action_id,
        )
        self.assertIn('جلسه ویرایش‌شده', edited.get_data(as_text=True))
        with app.app_context():
            meeting = db.session.get(Meeting, meeting_id)
            items = json.loads(meeting.action_items)
            self.assertEqual(items[0]['id'], action_id)
            self.assertTrue(items[0]['is_done'])
            self.assertTrue(items[0]['done_at'])
        printed = self.client.get(f'/meeting/{meeting_id}/print')
        self.assertEqual(printed.status_code, 200)
        self.assertIn('انجام‌شده', printed.get_data(as_text=True))
        settings = self.client.get('/settings')
        token = csrf_from(settings.get_data(as_text=True))
        saved = self.client.post('/settings', data={
            'csrf_token': token,
            'section': 'fonts',
            'ui_font_fa': 'Pelak',
        }, follow_redirects=True)
        self.assertEqual(saved.status_code, 200)
        with app.app_context():
            self.assertEqual(User.query.filter_by(username='owner').one().ui_font_fa, 'Pelak')
        home = self.client.get('/')
        self.assertIn('Pelak', home.get_data(as_text=True))

    def test_logo_upload_and_other_name_cleared(self):
        self._register_and_login()
        uploaded = self._meeting_form('/meeting/new', company='Other', logo=png_bytes())
        self.assertEqual(uploaded.status_code, 200)
        with app.app_context():
            meeting = Meeting.query.one()
            meeting_id = meeting.id
            self.assertTrue((meeting.company_logo or '').startswith('custom/'))
            self.assertTrue(os.path.isfile(os.path.join(app.root_path, 'static', 'images', meeting.company_logo)))
            self.assertEqual(meeting.company_other_name, 'شرکت نمونه')
        switched = self._meeting_form(f'/meeting/{meeting_id}/edit', company='Tina ERP', title='بعد از تغییر شرکت')
        self.assertEqual(switched.status_code, 200)
        with app.app_context():
            meeting = db.session.get(Meeting, meeting_id)
            self.assertEqual(meeting.company, 'Tina ERP')
            self.assertIsNone(meeting.company_other_name)
        rejected = self._meeting_form('/meeting/new', company='Other', logo=io.BytesIO(b'not-an-image'))
        self.assertEqual(rejected.status_code, 200)
        with app.app_context():
            self.assertEqual(Meeting.query.count(), 1)

    def test_migrate_existing_action_json(self):
        with app.app_context():
            user = User(username='legacy', password_hash='x', language='fa')
            db.session.add(user)
            db.session.flush()
            meeting = Meeting(
                title='قدیمی',
                meeting_date=dt.datetime(2024, 1, 2),
                attendees='[]',
                agenda='[]',
                minutes='',
                action_items=json.dumps([{'description': 'کار', 'is_done': True, 'done_at': '2024-01-01T00:00:00'}]),
                company='Tina ERP',
                author=user,
            )
            db.session.add(meeting)
            db.session.commit()
            ensure_action_item_ids()
            db.session.refresh(meeting)
            item = json.loads(meeting.action_items)[0]
            self.assertTrue(item['id'])
            self.assertTrue(item['is_done'])
            self.assertEqual(item['done_at'], '2024-01-01T00:00:00')

    def test_login_rate_limit(self):
        self._register_and_login()
        home = self.client.get('/')
        token = csrf_from(home.get_data(as_text=True))
        self.client.post('/logout', data={'csrf_token': token})
        for _ in range(8):
            page = self.client.get('/login')
            token = csrf_from(page.get_data(as_text=True))
            self.client.post('/login', data={'csrf_token': token, 'username': 'owner', 'password': 'wrong-password'})
        page = self.client.get('/login')
        token = csrf_from(page.get_data(as_text=True))
        blocked = self.client.post('/login', data={
            'csrf_token': token,
            'username': 'owner',
            'password': 'correct-horse',
        }, follow_redirects=True)
        self.assertIn('بیش از حد', blocked.get_data(as_text=True))


class StartupTests(unittest.TestCase):
    def test_refuses_to_start_without_secret(self):
        env = os.environ.copy()
        env.pop('SECRET_KEY', None)
        env['ALLOW_REGISTRATION'] = 'false'
        proc = subprocess.run(
            [sys.executable, '-c', 'import app'],
            cwd=ROOT,
            env=env,
            capture_output=True,
            text=True,
        )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn('SECRET_KEY', proc.stderr + proc.stdout)


if __name__ == '__main__':
    unittest.main()
