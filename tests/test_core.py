import io
import json
import os
import tempfile
import unittest

import chat_bot
import config_store as cs
import server
import timer


class TestTimerHelpers(unittest.TestCase):
    def test_format_time(self):
        self.assertEqual(timer.format_time(0), '00:00')
        self.assertEqual(timer.format_time(65), '01:05')
        self.assertEqual(timer.format_time(3661), '01:01:01')

    def test_load_config_valid_and_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_path = os.path.join(tmp, 'settings.json')
            with open(cfg_path, 'w') as f:
                json.dump({
                    'study_duration_minutes': 25,
                    'break_duration_minutes': 5,
                    'stream_duration_hours': 2,
                    'stream_duration_minutes': 30,
                    'infinite_mode': True,
                }, f)

            loaded = timer.load_config(cfg_path)
            self.assertEqual(loaded['study'], 25 * 60)
            self.assertEqual(loaded['break'], 5 * 60)
            self.assertEqual(loaded['total'], 2 * 3600 + 30 * 60)
            self.assertTrue(loaded['infinite'])

            fallback = timer.load_config(os.path.join(tmp, 'missing.json'))
            self.assertEqual(fallback['study'], timer.DEFAULT_STUDY_MINUTES * 60)
            self.assertFalse(fallback['infinite'])

    def test_atomic_write(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = os.path.join(tmp, 'status.txt')
            tmp_file = os.path.join(tmp, 'status.tmp')
            timer.atomic_write(target, tmp_file, 'STUDY: 49:59')
            with open(target, 'r') as f:
                self.assertEqual(f.read(), 'STUDY: 49:59')
            self.assertFalse(os.path.exists(tmp_file))


class TestChatBotHelpers(unittest.TestCase):
    def test_get_base_mode(self):
        self.assertEqual(chat_bot.get_base_mode('STUDY'), 'STUDY')
        self.assertEqual(chat_bot.get_base_mode('ALERT_STUDY'), 'STUDY')
        self.assertEqual(chat_bot.get_base_mode('BREAK'), 'BREAK')
        self.assertEqual(chat_bot.get_base_mode('ALERT_BREAK'), 'BREAK')
        self.assertEqual(chat_bot.get_base_mode('COMPLETE'), 'COMPLETE')


class TestConfigStore(unittest.TestCase):
    def test_load_and_update_with_isolated_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            orig_dir, orig_file = cs.CONFIG_DIR, cs.CONFIG_FILE
            try:
                cs.CONFIG_DIR = tmp
                cs.CONFIG_FILE = os.path.join(tmp, 'settings.json')
                store = cs.ConfigStore()

                initial = store.load()
                self.assertEqual(initial['study_duration_minutes'], 50)
                self.assertEqual(initial['break_duration_minutes'], 10)

                updated = store.update({'study_duration_minutes': 45, 'infinite_mode': True})
                self.assertEqual(updated['study_duration_minutes'], 45)
                self.assertTrue(updated['infinite_mode'])

                reloaded = store.load()
                self.assertEqual(reloaded['study_duration_minutes'], 45)
            finally:
                cs.CONFIG_DIR, cs.CONFIG_FILE = orig_dir, orig_file


class TestServerAPI(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_cfg_dir = cs.CONFIG_DIR
        self._orig_cfg_file = cs.CONFIG_FILE
        self._orig_media_dir = server.MEDIA_DIR
        self._orig_base_dir = server.BASE_DIR
        self._orig_pw = server.DASHBOARD_PASSWORD
        self._orig_email = server.ADMIN_EMAIL
        self._orig_kofi = server.KOFI_VERIFICATION_TOKEN

        cs.CONFIG_DIR = os.path.join(self._tmp.name, 'config')
        cs.CONFIG_FILE = os.path.join(cs.CONFIG_DIR, 'settings.json')
        server.MEDIA_DIR = os.path.join(self._tmp.name, 'media')
        server.BASE_DIR = self._tmp.name
        os.makedirs(server.MEDIA_DIR, exist_ok=True)
        server.config_store = cs.ConfigStore()
        server.DASHBOARD_PASSWORD = 'test-secret-password'
        server.ADMIN_EMAIL = 'admin@example.com'
        server.KOFI_VERIFICATION_TOKEN = 'kofi-secret-token'
        server.app.config['TESTING'] = True
        self.client = server.app.test_client()

    def tearDown(self):
        cs.CONFIG_DIR = self._orig_cfg_dir
        cs.CONFIG_FILE = self._orig_cfg_file
        server.MEDIA_DIR = self._orig_media_dir
        server.BASE_DIR = self._orig_base_dir
        server.DASHBOARD_PASSWORD = self._orig_pw
        server.ADMIN_EMAIL = self._orig_email
        server.KOFI_VERIFICATION_TOKEN = self._orig_kofi
        self._tmp.cleanup()

    def _login(self):
        return self.client.post('/api/auth/login', json={
            'email': 'admin@example.com',
            'password': 'test-secret-password',
        })

    def test_auth_and_protected_routes(self):
        self.assertEqual(self.client.get('/api/config').status_code, 401)
        bad = self.client.post('/api/auth/login', json={'email': 'admin@example.com', 'password': 'wrong'})
        self.assertEqual(bad.status_code, 401)

        ok = self._login()
        self.assertEqual(ok.status_code, 200)
        self.assertTrue(self.client.get('/api/auth/check').get_json()['authenticated'])

        cfg = self.client.get('/api/config')
        self.assertEqual(cfg.status_code, 200)
        self.assertEqual(cfg.get_json()['study_duration_minutes'], 50)

        put_res = self.client.put('/api/config', json={'study_duration_minutes': 30})
        self.assertEqual(put_res.status_code, 200)
        self.assertEqual(put_res.get_json()['config']['study_duration_minutes'], 30)

        self.client.post('/api/auth/logout')
        self.assertEqual(self.client.get('/api/config').status_code, 401)

    def test_media_upload_categorize_and_delete(self):
        self._login()
        # Rejected extension
        bad = self.client.post(
            '/api/media/upload',
            data={'file': (io.BytesIO(b'evil'), 'script.sh')},
            content_type='multipart/form-data',
        )
        self.assertEqual(bad.status_code, 400)

        # Allowed extension
        good = self.client.post(
            '/api/media/upload',
            data={'file': (io.BytesIO(b'fake-mp3-bytes'), 'rain.mp3')},
            content_type='multipart/form-data',
        )
        self.assertEqual(good.status_code, 200)
        self.assertEqual(good.get_json()['filename'], 'rain.mp3')

        cat = self.client.get('/api/media/categorized').get_json()
        self.assertEqual(len(cat['audio']), 1)
        self.assertEqual(cat['audio'][0]['name'], 'rain.mp3')

        delete_res = self.client.delete('/api/media/rain.mp3')
        self.assertEqual(delete_res.status_code, 200)
        self.assertEqual(len(self.client.get('/api/media').get_json()['files']), 0)

    def test_kofi_webhook_verification(self):
        # Wrong token rejected
        res_bad = self.client.post('/api/webhook/kofi', data={
            'data': json.dumps({'verification_token': 'wrong', 'from_name': 'Alice', 'amount': '5'}),
        })
        self.assertEqual(res_bad.status_code, 403)

        # Valid token writes tip_overlay.txt
        res_ok = self.client.post('/api/webhook/kofi', data={
            'data': json.dumps({
                'verification_token': 'kofi-secret-token',
                'from_name': 'Alice',
                'amount': '5',
                'currency': '$',
            }),
        })
        self.assertEqual(res_ok.status_code, 200)
        tip_path = os.path.join(self._tmp.name, 'tip_overlay.txt')
        self.assertTrue(os.path.exists(tip_path))
        with open(tip_path, 'r', encoding='utf-8') as f:
            self.assertIn('Alice', f.read())

    def test_helpers(self):
        self.assertEqual(server._human_size(512), '512.0 B')
        self.assertEqual(server._human_size(2048), '2.0 KB')
        self.assertEqual(server._overlay_xy('top-right'), ('w-text_w-20', '20'))
        vf = server._build_preview_vf(cs.DEFAULTS, 'media/font.ttf', 'status.txt', 'session.txt')
        self.assertIn('drawtext=textfile=status.txt', vf)
        self.assertIn('drawtext=textfile=session.txt', vf)


if __name__ == '__main__':
    unittest.main()
