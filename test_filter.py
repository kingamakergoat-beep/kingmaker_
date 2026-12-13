import asyncio
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace
from toss_forwarder import Dedup, Forwarder, is_toss_message, parse_toss


class FilterTests(unittest.TestCase):
    def test_original_accepted_formats(self):
        for text in [
            '🇵🇹 PORTUGAL 🇵🇹 WON THE TOSS AND DECIDED TO BAT ✔✔',
            '🏴 KOLKATA { KKR } 🏴 WON THE TOSS AND DECIDED TO BOWL ✔✔',
            'INDIA WON THE TOSS AND DECIDED TO BAT ✅',
            'TEAM A WON THE TOSS AND DECIDED TO\nBAT ✔✔',
            'TEAM B WON THE TOSS AND DECIDED TO BOWL ✅✅✅',
            'INDIA WON THE TOSS AND DECIDED TO BAT',
            'INDIA WON THE TOSS AND DECIDED TO BAT ✔✔ — join us',
            'TEAM WON THE TOSS AND CHOSE TO COURT ✅',
            'TEAM WON THE TOSS AND ELECTED TO BOWL FIRST ✅✅',
        ]:
            with self.subTest(text=text):
                self.assertTrue(is_toss_message(text))

    def test_reject(self):
        for text in ['', '✔✔', 'INDIA WON THE MATCH BY 6 WICKETS ✔✔',
                     'BEST TIPS CHANNEL — JOIN NOW @xyz ✔✔',
                     'INDIA WON THE TOSS AND DECIDED TO FIELD ✔✔',
                     'BAT TEAM WON THE TOSS AND DECIDED TO FIELD ✔✔',
                     'A WON THE TOSS DECIDED TO BAT B WON THE TOSS DECIDED TO BOWL',
                     'A'*101+' WON THE TOSS DECIDED TO BAT']:
            with self.subTest(text=text):
                self.assertFalse(is_toss_message(text))

    def test_format(self):
        result = parse_toss('🇮🇳 J&K U23 🇮🇳 WON THE TOSS AND DECIDED TO BAT ✔️✔️')
        self.assertEqual(result, ('jku23|bat', '<b>🇮🇳 J&amp;K U23 🇮🇳 WON THE TOSS AND DECIDED TO BAT ✔️✔️</b>'))
        self.assertEqual(parse_toss('BAT TEAM WON THE TOSS AND DECIDED TO BOWL')[0], 'batteam|bowl')

    def test_strict_optional(self):
        self.assertIsNone(parse_toss('INDIA WON THE TOSS AND DECIDED TO BAT', True))
        self.assertIsNone(parse_toss('INDIA WON THE TOSS AND DECIDED TO BAT ✔✔ — join us', True))
        self.assertIsNotNone(parse_toss('INDIA WON THE TOSS AND DECIDED TO BAT ✔️✔️', True))

    def test_subdivision_flag(self):
        flag = '\U0001f3f4\U000e0067\U000e0062\U000e0065\U000e006e\U000e0067\U000e007f'
        self.assertTrue(is_toss_message(f'{flag} LONDON GIANTS {flag} WON THE TOSS AND DECIDED TO BAT ✔️✔️'))

    def test_dedup_lifetime(self):
        now = [0]
        dedup = Dedup(clock=lambda: now[0])
        self.assertTrue(dedup.reserve('a'))
        self.assertFalse(dedup.reserve('a'))
        dedup.finish('a', False)
        self.assertTrue(dedup.reserve('a'))
        dedup.finish('a', True)
        self.assertFalse(dedup.reserve('a'))
        now[0] = 301
        self.assertTrue(dedup.reserve('a'))
        self.assertEqual(len(dedup.recent), 0)


class FakeClient:
    def __init__(self):
        self.calls = []
        self.fail = False
    async def send_message(self, target, text, **kwargs):
        self.calls.append((target, text, kwargs))
        await asyncio.sleep(0)
        if self.fail:
            raise RuntimeError('mock failed send')


def event(text):
    return SimpleNamespace(message=SimpleNamespace(raw_text=text, date=datetime.now(timezone.utc)))


class HandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_concurrent_duplicate(self):
        client = FakeClient()
        forwarder = Forwarder(client, 'target', Dedup())
        msg = event('INDIA WON THE TOSS AND DECIDED TO BAT ✔️✔️')
        await asyncio.gather(forwarder.handle(msg), forwarder.handle(msg))
        self.assertEqual(len(client.calls), 1)
        self.assertEqual(client.calls[0][0], 'target')

    async def test_failed_send_releases_key(self):
        client = FakeClient()
        forwarder = Forwarder(client, 'target', Dedup())
        msg = event('INDIA WON THE TOSS AND DECIDED TO BAT ✔️✔️')
        client.fail = True
        await forwarder.handle(msg)
        client.fail = False
        await forwarder.handle(msg)
        self.assertEqual(len(client.calls), 2)

    async def test_distinct_tosses_not_serialized(self):
        client = FakeClient()
        forwarder = Forwarder(client, 'target', Dedup())
        await asyncio.gather(forwarder.handle(event('INDIA WON THE TOSS DECIDED TO BAT')), forwarder.handle(event('AUSTRALIA WON THE TOSS DECIDED TO BOWL')))
        self.assertEqual(len(client.calls), 2)


if __name__ == '__main__':
    unittest.main()
