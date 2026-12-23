import unittest

from core.feishu_client import FeishuError, parse_feishu_folder_url
from core.settings import export_feishu_team_config, parse_feishu_team_config
from core.updates import newer_feishu_release, newer_release, version_tuple


class UpdateTests(unittest.TestCase):
    def release(self, version, **extra):
        return dict(tag_name=version, html_url=f'https://github.com/example/app/releases/tag/{version}', **extra)

    def test_numeric_comparison(self):
        self.assertGreater(version_tuple('v1.10.0'), version_tuple('1.9.9'))
        self.assertIsNotNone(newer_release(self.release('v1.11.0'), '1.10.1', 'example/app'))

    def test_same_older_and_preview_are_not_updates(self):
        for version in ('v1.10.1', 'v1.9.9'):
            self.assertIsNone(newer_release(self.release(version), '1.10.1', 'example/app'))
        for flag in ('draft', 'prerelease'):
            self.assertIsNone(newer_release(self.release('v2.0.0', **{flag: True}), '1.10.1', 'example/app'))

    def test_untrusted_url_and_malformed_data_rejected(self):
        for url in ('https://example.com/app', 'http://github.com/example/app/releases/tag/v2.0.0',
                    'https://github.com/other/app/releases/tag/v2.0.0'):
            payload = self.release('v2.0.0')
            payload['html_url'] = url
            with self.assertRaises(ValueError):
                newer_release(payload, '1.10.1', 'example/app')
        for payload in ([], {}, {'tag_name': None}, self.release('v2.0.0-rc1')):
            with self.assertRaises(ValueError):
                newer_release(payload, '1.10.1', 'example/app')

    def test_feishu_folder_release_matches_arch_and_highest_version(self):
        files = [
            {'name': '报销助手 V1.14.3.dmg', 'url': 'https://example.feishu.cn/file/f1', 'token': 'f1'},
            {'name': '报销助手 V1.15.0.dmg', 'url': 'https://example.feishu.cn/file/f2', 'token': 'f2'},
            {'name': '报销助手 V1.15.0 Intel.dmg', 'url': 'https://example.feishu.cn/file/f3', 'token': 'f3'},
            {'name': '报销助手 V1.14.3 Intel.dmg', 'url': 'https://example.feishu.cn/file/f4', 'token': 'f4'},
            {'name': '使用说明.pdf', 'url': 'https://example.feishu.cn/file/f5', 'token': 'f5'},
        ]
        arm = newer_feishu_release(files, '1.14.4', arch='arm64', folder_url='https://example.feishu.cn/drive/folder/fld123')
        self.assertEqual(arm['version'], '1.15.0')
        self.assertEqual(arm['name'], '报销助手 V1.15.0.dmg')
        self.assertEqual(arm['url'], 'https://example.feishu.cn/file/f2')

        intel = newer_feishu_release(files, '1.14.4', arch='x86_64', folder_url='https://example.feishu.cn/drive/folder/fld123')
        self.assertEqual(intel['version'], '1.15.0')
        self.assertEqual(intel['name'], '报销助手 V1.15.0 Intel.dmg')
        self.assertEqual(intel['url'], 'https://example.feishu.cn/file/f3')

        self.assertIsNone(newer_feishu_release(files, '1.15.0', arch='arm64'))

    def test_feishu_folder_url_and_team_config_roundtrip(self):
        self.assertEqual(
            parse_feishu_folder_url('https://example.feishu.cn/drive/folder/FldDummyToken123456?from=space'),
            'FldDummyToken123456',
        )
        with self.assertRaises(FeishuError):
            parse_feishu_folder_url('https://example.feishu.cn/wiki/NotAFolder')

        code = export_feishu_team_config({
            'feishu_app_id': 'cli_test123',
            'feishu_update_folder_url': 'https://example.feishu.cn/drive/folder/FldDummyToken123456',
        })
        parsed = parse_feishu_team_config(code)
        self.assertEqual(
            parsed['feishu_update_folder_url'],
            'https://example.feishu.cn/drive/folder/FldDummyToken123456',
        )
